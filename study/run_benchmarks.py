"""Compile latency, one engine at a time on an otherwise idle machine: results/raw/bench.<engine>.jsonl.

Usage: run_benchmarks.py <engine> [seconds]
A hash-ordered sample of the schemas that hit a limit in the census is re-run alone first, because
the census ran workers side by side. Then a hash-ordered sample is timed until the budget is spent.
"""

from __future__ import annotations

import json
import sys
import time

from fetch_corpus import digest
from run_census import CORPUS, LIMITS, RAW, load

from grammardiff.engines import dumps
from grammardiff.pool import Limits, Worker

RECHECK = 24


def main() -> None:
    engine = sys.argv[1]
    budget = float(sys.argv[2]) if len(sys.argv) > 2 else 60.0
    schemas = {r["id"]: r["schema"] for r in load(CORPUS)}
    census = {r["id"]: r for r in load(RAW / f"census.{engine}.jsonl")}
    slow = sorted((i for i, r in census.items() if r["status"] in ("timeout", "oom")), key=digest)[:RECHECK]
    rows = []
    with Worker(engine, LIMITS) as worker:
        for i in slow:
            r = worker.run(dumps(schemas[i]), [])
            rows.append({"id": i, "set": "recheck", "status": r.status, "ms": r.compile_ms, "error": r.error[:80]})
    limits = Limits(compile_s=LIMITS.compile_s, memory_mb=LIMITS.memory_mb, repeats=3)
    start = time.monotonic()
    with Worker(engine, limits) as worker:
        worker.run('{"type":"integer"}', [])  # start-up is not compile time
        for i in sorted(schemas, key=digest):
            if time.monotonic() - start > budget:
                break
            r = worker.run(dumps(schemas[i]), [])
            size = len(dumps(schemas[i]))
            rows.append({"id": i, "set": "sample", "status": r.status, "ms": r.compile_ms, "bytes": size})
    with (RAW / f"bench.{engine}.jsonl").open("w") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)
    print(engine, len(slow), "rechecked,", len(rows) - len(slow), "timed")


if __name__ == "__main__":
    main()
