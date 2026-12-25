"""Run the hand-written spec matrix against every engine: results/matrix.json."""

from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from grammardiff.check import check
from grammardiff.engines import BYTES, ENGINE_NAMES, dumps, engine_version
from grammardiff.minimize import minimize
from grammardiff.oracle import Oracle
from grammardiff.pool import Worker
from grammardiff.witness import Witness

ROOT = Path(__file__).resolve().parent.parent
SHARDS = 2


def cell(worker: Worker, fast: Worker, case: dict[str, Any]) -> dict[str, Any]:
    oracle = Oracle(case["schema"])
    witnesses = [Witness(dumps(w), True) for w in case["valid"]]
    witnesses += [Witness(dumps(w), False, oracle.judge(w).keywords) for w in case["invalid"]]
    report = check(worker, case["schema"], witnesses)
    out = report.to_dict()
    # One minimized reproducer per (kind, classification) is enough to inspect a cell.
    seen: set[tuple[str, str]] = set()
    out["minimal"] = []
    for f in report.findings:
        if (f.kind, f.classification) in seen or f.classification == "DOCUMENTED_NARROWING":
            continue
        seen.add((f.kind, f.classification))
        m = minimize(worker, case["schema"], f, budget_s=20, fast=fast)
        if m:
            row = {"kind": f.kind, "classification": m.finding.classification, "reason": m.finding.reason}
            out["minimal"].append({**row, "schema": m.schema, "witness": m.witness, "cause": m.cause})
    return out


def shard(job: tuple[str, int]) -> dict[int, dict[str, Any]]:
    engine, k = job
    cases = json.loads((ROOT / "tests/spec_matrix.json").read_text())
    with Worker(engine) as worker, Worker(engine, vocab=BYTES) as fast:
        return {i: cell(worker, fast, c) for i, c in enumerate(cases) if i % SHARDS == k}


def main() -> None:
    cases = json.loads((ROOT / "tests/spec_matrix.json").read_text())
    jobs = [(e, k) for e in ENGINE_NAMES for k in range(SHARDS)]
    columns: dict[str, dict[int, dict[str, Any]]] = {e: {} for e in ENGINE_NAMES}
    with ThreadPoolExecutor(len(jobs)) as pool:
        for (engine, _), done in zip(jobs, pool.map(shard, jobs), strict=True):
            columns[engine].update(done)
    rows = [
        {**{k: c[k] for k in ("id", "keyword", "schema")}, "note": c.get("note", ""),
         "engines": {e: columns[e][i] for e in ENGINE_NAMES}}
        for i, c in enumerate(cases)
    ]
    out = {"versions": {e: engine_version(e) for e in ENGINE_NAMES}, "cases": rows}
    (ROOT / "results/matrix.json").write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n")
    if "-v" in sys.argv:
        for r in rows:
            print(r["id"])
            for e, c in r["engines"].items():
                kinds = sorted({f"{f['kind']}/{f['classification']}" for f in c["findings"]})
                print(f"   {e:14}{c['verdict']:12}", "; ".join(kinds) or c["error"][:90])
                for m in c["minimal"]:
                    print("        ", dumps(m["schema"]), "<-", m["witness"], "| cause", m["cause"], "|", m["reason"][:60])


if __name__ == "__main__":
    main()
