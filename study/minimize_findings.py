"""Minimize bug-class findings from the fuzz campaign and the census: results/raw/minimal.<engine>.jsonl.

Usage: minimize_findings.py <engine>
At most PER_GROUP findings are minimized per (source, kind, violated keywords) group, smallest first.
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from run_census import CORPUS, RAW, SEED, WITNESSES, load

from grammardiff.check import Finding
from grammardiff.classify import SILENT_BUG_UNEXPECTED
from grammardiff.engines import BYTES, dumps
from grammardiff.fuzz import SchemaFuzzer
from grammardiff.minimize import minimize
from grammardiff.pool import Limits, Worker

PER_GROUP = 6
SHARDS = 3
Job = tuple[str, Any, str, str, tuple[str, ...]]  # source, schema, witness, kind, keywords


def collect(engine: str) -> list[Job]:
    jobs: list[Job] = []
    for r in load(RAW / f"fuzz.{engine}.jsonl"):
        for f in r["findings"]:
            if f["classification"] == SILENT_BUG_UNEXPECTED:
                schema = SchemaFuzzer(SEED + r["i"]).schema()
                jobs.append(("fuzz", schema, f["witness"], f["kind"], tuple(f["keywords"])))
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
                jobs.append(("census", schemas[r["id"]], text, f["kind"], tuple(f["keywords"])))
    jobs.sort(key=lambda j: len(dumps(j[1])) + len(j[2]))
    taken: dict[Any, int] = {}
    out = []
    for j in jobs:
        # A false reject has no violated keyword, so group it by where it came from in size order.
        group = (j[0], j[3], j[4] or len(dumps(j[1])) // 40)
        taken[group] = taken.get(group, 0) + 1
        if taken[group] <= PER_GROUP:
            out.append(j)
    return out


def main() -> None:
    engine, start = sys.argv[1], time.time()
    jobs = collect(engine)

    def shard(k: int) -> list[dict[str, Any]]:
        rows = []
        with Worker(engine) as worker, Worker(engine, Limits(compile_s=3), vocab=BYTES) as fast:
            for source, schema, witness, kind, keywords in jobs[k::SHARDS]:
                like = Finding(engine, kind, SILENT_BUG_UNEXPECTED, "", witness, keywords)
                m = minimize(worker, schema, like, budget_s=15, fast=fast)
                row: dict[str, Any] = {"source": source, "kind": kind, "reproduced": m is not None}
                if m:
                    row |= {"schema": m.schema, "witness": m.witness, "cause": m.cause}
                    row |= {"violated": list(m.finding.keywords), "complete": m.complete, "tests": m.tests}
                rows.append(row)
        return rows

    with ThreadPoolExecutor(SHARDS) as pool:
        rows = [r for part in pool.map(shard, range(SHARDS)) for r in part]
    with (RAW / f"minimal.{engine}.jsonl").open("w") as f:
        f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    lost = sum(not r["reproduced"] for r in rows)
    print(engine, len(rows), "minimized,", lost, "not reproduced,", round(time.time() - start), "s")


if __name__ == "__main__":
    main()
