"""Command line: check, diff, fuzz, minimize."""

from __future__ import annotations

import argparse
import contextlib
import importlib
import json
import sys
import traceback
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from . import __version__, sarif
from . import classify as c
from .check import Report, check, witnesses_for
from .engines import BYTES, ENGINE_NAMES, dumps, engine_version, installed_engines
from .fuzz import SchemaFuzzer
from .minimize import minimize
from .oracle import Oracle
from .pool import Limits, Worker
from .witness import Witness

SEED = 20261225
UNSETTLED = ("undecided", "spelling_only", "tokenization_dependent")


class UsageError(Exception):
    """Bad input: exit code 2."""


def show(text: str) -> str:
    """One printable line. File names and schemas may come from a stranger's pull request, and a CI
    runner obeys output lines such as `::error::`."""
    return "".join(ch if ch.isprintable() else ch.encode("unicode_escape").decode() for ch in text)


def load_schemas(targets: list[str]) -> Iterator[tuple[str, Any]]:
    """Files, directories, or `module:Model` for a Pydantic model (which imports that module)."""
    for target in targets:
        path = Path(target)
        if path.is_dir():
            found = sorted(path.rglob("*.json"))
            if not found:
                raise UsageError(f"no .json files in {target}")
            for p in found:
                yield p.as_posix(), _read(p)
        elif path.exists():
            yield path.as_posix(), _read(path)
        elif ":" in target:
            module, _, name = target.partition(":")
            sys.path.insert(0, ".")
            try:
                model = getattr(importlib.import_module(module), name)
                yield module.replace(".", "/") + ".py", model.model_json_schema()
            except (ImportError, AttributeError) as e:
                raise UsageError(f"cannot load Pydantic model {target}: {e}") from e
        else:
            raise UsageError(f"no such file: {target}")


def _read(path: Path) -> Any:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError) as e:
        raise UsageError(f"{path}: {e}") from e


def engines_from(spec: str) -> list[str]:
    have = installed_engines()
    want = have if spec == "all" else [e.strip() for e in spec.split(",") if e.strip()]
    for e in want:
        if e not in ENGINE_NAMES:
            raise UsageError(f"unknown engine {e!r}; choose from {', '.join(ENGINE_NAMES)}")
        if e not in have:
            raise UsageError(f"{e} is not installed; try: pip install 'grammardiff[engines]'")
    if not want:
        raise UsageError("no engines installed; try: pip install 'grammardiff[engines]'")
    return want


def run_check(args: argparse.Namespace, witnesses: list[Witness] | None = None) -> list[dict[str, Any]]:
    engines = engines_from(args.target)
    schemas = []
    for uri, schema in load_schemas(args.schemas):
        try:
            found = witnesses or witnesses_for(schema, args.seed, args.witnesses, args.witnesses)
        except ValueError as e:
            raise UsageError(f"{uri}: {str(e).splitlines()[0]}") from e
        schemas.append((uri, schema, found))
    limits = Limits(compile_s=args.timeout, memory_mb=args.memory)

    def column(engine: str) -> list[Report]:
        with Worker(engine, limits) as worker:
            return [check(worker, schema, found) for _, schema, found in schemas]

    with ThreadPoolExecutor(len(engines)) as pool:
        columns = list(pool.map(column, engines))
    return [
        {"uri": uri, "engines": [col[i].to_dict() for col in columns]} for i, (uri, _, _) in enumerate(schemas)
    ]


def is_strict_failure(report: dict[str, Any]) -> bool:
    """Documented narrowing keeps output valid, so it never fails a build."""
    if report["verdict"] in ("REJECTED", "CRASH", "TIMEOUT", "UNTESTED"):
        return True
    return any(f["classification"] != c.DOCUMENTED_NARROWING for f in report["findings"])


def print_text(files: list[dict[str, Any]]) -> None:
    for entry in files:
        print(show(entry["uri"]))
        for r in entry["engines"]:
            tested = f"{r['valid_tested']} valid, {r['invalid_tested']} invalid tried"
            detail = r["error"].strip().splitlines()[0][:100] if r["error"].strip() else tested
            print(f"  {r['engine']:14} {r['verdict']:12} {show(detail)}")
            if r["tokenization_dependent"]:
                n = len(r["tokenization_dependent"])
                print(f"      {n} valid documents refused in their usual tokens, though the grammar allows them")
            shown: set[tuple[str, str]] = set()
            for f in r["findings"]:
                if (f["kind"], f["reason"]) in shown:
                    continue
                shown.add((f["kind"], f["reason"]))
                verb = "accepts invalid" if f["kind"] == "false_accept" else "refuses valid"
                print(f"      {verb}: {show(f['witness'][:120])}")
                print(f"      {c.CATEGORY[f['classification']]}, {f['classification']}: {f['reason']}")


def emit(args: argparse.Namespace, files: list[dict[str, Any]]) -> int:
    if args.sarif:
        Path(args.sarif).write_text(json.dumps(sarif.to_sarif(files), indent=2) + "\n")
    if args.json:
        versions = {e: engine_version(e) for e in installed_engines()}
        for entry in files:  # latency varies between runs, so it would break determinism
            for r in entry["engines"]:
                r.pop("compile_ms")
                for f in r["findings"]:
                    f["category"] = c.CATEGORY[f["classification"]]
        print(json.dumps({"version": __version__, "engines": versions, "files": files}, indent=2, sort_keys=True))
    else:
        print_text(files)
    failed = any(is_strict_failure(r) for entry in files for r in entry["engines"])
    return int(args.strict and failed)


def cmd_check(args: argparse.Namespace) -> int:
    return emit(args, run_check(args))


def cmd_diff(args: argparse.Namespace) -> int:
    """Check one JSON document against one schema on every engine."""
    [(_, schema)] = load_schemas(args.schemas)
    text = sys.stdin.read() if args.witness == "-" else args.witness
    try:
        value = json.loads(text)
        verdict = Oracle(schema).judge(value)
    except ValueError as e:
        raise UsageError(str(e).splitlines()[0]) from e
    if verdict.status == "ambiguous":
        raise UsageError("the oracle abstains on this document (see SPEC.md), so there is nothing to compare")
    if not args.json:
        print(f"oracle: {verdict.status} {' '.join(verdict.keywords)}".rstrip())
    files = run_check(args, [Witness(dumps(value), verdict.status == "valid", verdict.keywords)])
    for r in files[0]["engines"]:  # one document cannot earn SAFE, but a decided answer is not UNTESTED
        if r["verdict"] == "UNTESTED" and not any(r[k] for k in UNSETTLED):
            r["verdict"] = "AGREES"
    return emit(args, files)


def cmd_fuzz(args: argparse.Namespace) -> int:
    found = 0
    for engine in engines_from(args.target):
        with Worker(engine, Limits(compile_s=args.timeout, memory_mb=args.memory)) as worker:
            for i in range(args.count):
                schema = SchemaFuzzer(args.seed + i).schema()
                report = check(worker, schema, witnesses_for(schema, args.seed, 8, 8))
                for f in report.findings:
                    if f.classification == c.SILENT_BUG_UNEXPECTED:
                        found += 1
                        row = {"engine": engine, "kind": f.kind, "schema": schema, "witness": f.witness}
                        print(json.dumps(row, ensure_ascii=False))
                        break
    return int(args.strict and found > 0)


def cmd_minimize(args: argparse.Namespace) -> int:
    [engine] = engines_from(args.target)
    [(_, schema)] = load_schemas(args.schemas)
    try:
        value = json.loads(args.witness)
        verdict = Oracle(schema).judge(value)
    except ValueError as e:
        raise UsageError(str(e).splitlines()[0]) from e
    limits = Limits(compile_s=args.timeout, memory_mb=args.memory)
    with Worker(engine, limits) as worker, Worker(engine, limits, vocab=BYTES) as fast:
        report = check(worker, schema, [Witness(dumps(value), verdict.status == "valid", verdict.keywords)])
        if verdict.status == "ambiguous" or not report.findings:
            print(f"no finding to minimize: oracle {verdict.status}, engine {report.verdict}", file=sys.stderr)
            return 2
        m = minimize(worker, schema, report.findings[0], args.budget, fast)
    if m is None:
        print("the finding did not reproduce", file=sys.stderr)
        return 2
    out = {"schema": m.schema, "witness": m.witness, "kind": m.finding.kind, "cause": m.cause}
    out |= {"classification": m.finding.classification, "minimal": m.complete}
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="grammardiff", description=__doc__)
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command", required=True)

    def command(name: str, func: Any, help_: str, schemas: str | None) -> argparse.ArgumentParser:
        s = sub.add_parser(name, help=help_)
        s.set_defaults(func=func)
        if schemas:
            s.add_argument("schemas", nargs=schemas, help="schema file, directory, or module:PydanticModel")
        s.add_argument("--target", default="all", help="engines, comma separated (default: all installed)")
        s.add_argument("--timeout", type=float, default=10.0, help="compile limit in seconds")
        s.add_argument("--memory", type=int, default=1500, help="engine memory limit in MB")
        s.add_argument("--seed", type=int, default=SEED)
        return s

    def output(s: argparse.ArgumentParser) -> None:
        s.add_argument("--witnesses", type=int, default=12, help="valid and invalid documents per schema")
        s.add_argument("--json", action="store_true", help="deterministic JSON on stdout")
        s.add_argument("--sarif", metavar="FILE", help="also write SARIF 2.1.0")
        s.add_argument("--strict", action="store_true", help="exit 1 on any finding or refused schema")

    output(command("check", cmd_check, "test schemas with generated documents", "+"))
    d = command("diff", cmd_diff, "test one JSON document on every engine", None)
    d.add_argument("schemas", nargs=1, metavar="schema")
    d.add_argument("witness", help="JSON text, or - for stdin")
    output(d)
    f = command("fuzz", cmd_fuzz, "look for engine bugs with random schemas", None)
    f.add_argument("--count", type=int, default=200)
    f.add_argument("--strict", action="store_true")
    m = command("minimize", cmd_minimize, "shrink a failing schema and document", None)
    m.add_argument("schemas", nargs=1, metavar="schema")
    m.add_argument("witness", help="JSON text")
    m.add_argument("--budget", type=float, default=60.0, help="seconds")
    return p


def main() -> None:
    args = parser().parse_args()
    try:
        code = args.func(args)
    except (UsageError, OSError, RuntimeError) as e:  # RuntimeError: an engine worker would not start
        print(f"grammardiff: {show(str(e).strip()[-1500:])}", file=sys.stderr)
        code = 2
    except Exception:  # noqa: BLE001  exit code 1 means a finding, so a fault of ours must not use it
        traceback.print_exc()
        code = 2
    with contextlib.suppress(BrokenPipeError):
        sys.stdout.flush()
    sys.exit(code)


if __name__ == "__main__":
    main()
