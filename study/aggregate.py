"""Build results/{census,reverify,benchmarks,findings}.json from results/raw/*.jsonl."""

from __future__ import annotations

import json
import platform
from collections import Counter
from math import ceil
from pathlib import Path
from typing import Any

from root_causes import root_cause

from grammardiff.engines import ENCODING, ENGINE_NAMES, dumps, engine_version

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "results/raw"
KINDS = ("false_accept", "false_reject")
Row = dict[str, Any]


def load(name: str) -> list[Row]:
    path = RAW / name
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


def pct(part: int, whole: int) -> float:
    return round(100 * part / whole, 2) if whole else 0.0


def rank(values: list[float], q: float) -> float:
    """Nearest-rank percentile: always an observed value."""
    return sorted(values)[ceil(q * len(values)) - 1]


def source(schema_id: str) -> str:
    parts = schema_id.split("/")
    return "/".join(parts[:2]) if parts[0] == "bench" else parts[0]


def summarize(rows: list[Row]) -> Row:
    out: Row = {"schemas": len(rows), "verdicts": dict(sorted(Counter(r["verdict"] for r in rows).items()))}
    out["compiled"] = sum(r["status"] == "ok" for r in rows)
    out["compiled_pct"] = pct(out["compiled"], len(rows))
    out["witnesses"] = sum(r["valid_tested"] + r["invalid_tested"] for r in rows)
    for kind, tested in zip(KINDS, ("invalid_tested", "valid_tested"), strict=True):
        base = [r for r in rows if r[tested]]
        hit = [r for r in base if any(f["kind"] == kind for f in r["findings"])]
        classes = sorted({f["classification"] for r in rows for f in r["findings"] if f["kind"] == kind})
        per_class = {
            c: sum(any(f["kind"] == kind and f["classification"] == c for f in r["findings"]) for r in base)
            for c in classes
        }
        out[kind] = {
            "schemas_tested": len(base),
            "schemas_affected": len(hit),
            "schemas_affected_pct": pct(len(hit), len(base)),
            "by_class": per_class,
            "by_class_pct": {c: pct(n, len(base)) for c, n in per_class.items()},
            "witnesses_tested": sum(r[tested] for r in rows),
            "witnesses_wrong": sum(f["kind"] == kind for r in rows for f in r["findings"]),
        }
    for key in ("tokenization_dependent", "mask_leaks", "spelling_only", "undecided"):
        out[key] = sum(r[key] for r in rows)
    return out


def keyword_table(rows: list[Row]) -> Row:
    """Schemas with a false accept that violates exactly this one keyword, by classification."""
    table: dict[str, Counter[str]] = {}
    for r in rows:
        pairs = {(f["keywords"][0], f["classification"]) for f in r["findings"] if len(f["keywords"]) == 1}
        for keyword, cls in pairs:
            table.setdefault(keyword, Counter())[cls] += 1
    return {k: dict(sorted(v.items())) for k, v in sorted(table.items())}


def census() -> Row:
    out: Row = {"versions": {e: engine_version(e) for e in ENGINE_NAMES}, "engines": {}}
    out["corpus"] = dict(sorted(Counter(source(r["id"]) for r in load("census.llguidance.jsonl")).items()))
    for e in ENGINE_NAMES:
        rows = load(f"census.{e}.jsonl")
        groups: dict[str, list[Row]] = {}
        for r in rows:
            groups.setdefault(source(r["id"]), []).append(r)
        summary = summarize(rows)
        summary["false_accept_keywords"] = keyword_table(rows)
        summary["by_source"] = {
            g: {"schemas": len(rs), "compiled": sum(r["status"] == "ok" for r in rs),
                "false_accept": sum(any(f["kind"] == "false_accept" for f in r["findings"]) for r in rs)}
            for g, rs in sorted(groups.items())
        }  # fmt: skip
        fuzz = load(f"fuzz.{e}.jsonl")
        out["engines"][e] = {"census": summary, "fuzz": summarize([{**r, **_fuzz(r)} for r in fuzz])}
    return out


def _fuzz(r: Row) -> Row:
    lists = ("tokenization_dependent", "mask_leaks", "spelling_only", "undecided")
    return {k: len(r[k]) for k in lists}


def benchmarks() -> Row:
    out: Row = {
        "cliffs": cliffs(),
        "machine": {"os": f"macOS {platform.mac_ver()[0]}", "arch": platform.machine(), "cpu": "Apple M2",
                    "memory_gb": 8, "python": platform.python_version()},
        "vocabulary": ENCODING, "timeout_ms": 10000, "engines": {},
    }  # fmt: skip
    for e in ENGINE_NAMES:
        rows = load(f"bench.{e}.jsonl")
        sample = [r for r in rows if r["set"] == "sample" and r["status"] in ("ok", "timeout", "oom")]
        # The worker allows 10 s per repeat, so a single compile can finish late. That is still over the limit.
        ms = [min(r["ms"], 10000.0) if r["status"] == "ok" else 10000.0 for r in sample]
        recheck = [r for r in rows if r["set"] == "recheck"]
        out["engines"][e] = {
            "timed": len(ms),
            "p50_ms": round(rank(ms, 0.5), 2), "p95_ms": round(rank(ms, 0.95), 2),
            "p99_ms": round(rank(ms, 0.99), 2), "max_ms": round(max(ms), 2),
            "over_1s": sum(x > 1000 for x in ms), "over_1s_pct": pct(sum(x > 1000 for x in ms), len(ms)),
            "hit_limit": sum(x >= 10000 for x in ms),
            "rechecked_alone": len(recheck),
            "hit_limit_again": sum(r["status"] in ("timeout", "oom") for r in recheck),
            "curve_ms": [round(rank(ms, q / 20), 2) for q in range(1, 21)],
        }  # fmt: skip
    return out


def cliffs() -> list[Row]:
    """Per family and engine: the largest size that compiled, its time, and what stopped the next one."""
    out: list[Row] = []
    for e in ENGINE_NAMES:
        for r in load(f"cliffs.{e}.jsonl"):
            family = next((f for f in out if f["family"] == r["family"]), None)
            if family is None:
                family = {"family": r["family"], "engines": {}}
                out.append(family)
            cell = family["engines"].setdefault(e, {"compiled_size": None, "ms": None, "stopped_by": None})
            if r["status"] == "ok":
                cell |= {"compiled_size": r["size"], "ms": round(r["ms"], 1)}
            else:
                cell["stopped_by"] = r["status"]
    return out


def findings() -> list[Row]:
    out = []
    for e in ENGINE_NAMES:
        groups: dict[str, list[Row]] = {}
        rules = {}
        for r in load(f"minimal.{e}.jsonl"):
            if r["reproduced"]:
                rule = root_cause(e, r["kind"], r["schema"], r["witness"])
                key = rule.id if rule else f"unattributed-{r['kind']}"
                rules[key] = rule
                groups.setdefault(key, []).append(r)
        for key, rs in groups.items():
            best = min(rs, key=lambda r: (len(dumps(r["schema"])) + len(r["witness"]), dumps(r["schema"])))
            rule = rules[key]
            out.append({
                "key": f"{e}/{key}", "engine": e, "kind": best["kind"],
                "title": rule.title if rule else "Not attributed to a known cause",
                "upstream": rule.upstream if rule else None,
                "count": len(rs), "sources": sorted({r["source"] for r in rs}),
                "schema": best["schema"], "witness": best["witness"], "violated": best["violated"],
            })  # fmt: skip
    return sorted(out, key=lambda f: (ENGINE_NAMES.index(f["engine"]), f["kind"], -f["count"], f["key"]))


def reverify() -> Row:
    """Bug-class claims, and how many the standalone script confirmed."""
    rows = {e: load(f"reverify.{e}.jsonl") for e in ENGINE_NAMES}
    return {e: {"claims": len(r), "confirmed": sum(x["confirmed"] for x in r)} for e, r in rows.items()}


def main() -> None:
    for name, build in (("census", census), ("reverify", reverify), ("benchmarks", benchmarks), ("findings", findings)):
        (ROOT / f"results/{name}.json").write_text(json.dumps(build(), indent=1, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
