"""Send every bug-class finding, minimized or not, through standalone_check.py.

Usage: reverify.py <engine>. Writes results/raw/reverify.<engine>.jsonl and prints what was not confirmed.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from run_census import CORPUS, RAW, SEED, WITNESSES, load

from grammardiff.classify import SILENT_BUG_UNEXPECTED
from grammardiff.fuzz import SchemaFuzzer


def claims(engine: str) -> list[dict[str, Any]]:
    out = []
    for n, r in enumerate(load(RAW / f"minimal.{engine}.jsonl")):
        if r["reproduced"]:
            out.append({"id": f"minimal/{n}", **{k: r[k] for k in ("schema", "witness", "kind")}})
    for r in load(RAW / f"fuzz.{engine}.jsonl"):
        for f in r["findings"]:
            if f["classification"] == SILENT_BUG_UNEXPECTED:
                schema = SchemaFuzzer(SEED + r["i"]).schema()
                out.append({"id": f"fuzz/{r['i']}", "schema": schema, "witness": f["witness"], "kind": f["kind"]})
    schemas = {r["id"]: r["schema"] for r in load(CORPUS)}
    texts = {
        (r["id"], hashlib.sha256(t.encode()).hexdigest()[:16]): t
        for r in load(WITNESSES)
        for t, _, _ in r["witnesses"]
    }
    for r in load(RAW / f"census.{engine}.jsonl"):
        for f in r["findings"]:
            if f["classification"] == SILENT_BUG_UNEXPECTED:
                text = texts[(r["id"], f["witness_sha256"])]
                out.append({"id": r["id"], "schema": schemas[r["id"]], "witness": text, "kind": f["kind"]})
    return out


def main() -> None:
    engine = sys.argv[1]
    rows = claims(engine)
    script = Path(__file__).with_name("standalone_check.py")
    done = subprocess.run(
        [sys.executable, script, engine], input="".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    if done.returncode:
        sys.exit(f"{engine}: standalone check stopped early: {done.stderr[-1500:]}")
    verdicts = [json.loads(x) for x in done.stdout.splitlines()]
    (RAW / f"reverify.{engine}.jsonl").write_text(done.stdout)
    bad = [(r, v) for r, v in zip(rows, verdicts, strict=True) if not v["confirmed"]]
    print(engine, len(rows), "claims,", len(verdicts), "checked,", len(bad), "not confirmed", done.stderr[-500:])
    for r, v in bad[:12]:
        print("  ", v, json.dumps(r["schema"], ensure_ascii=False)[:160], "<-", r["witness"][:90])


if __name__ == "__main__":
    main()
