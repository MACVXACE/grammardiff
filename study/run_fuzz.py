"""Seeded differential fuzzing campaign: results/raw/fuzz.<engine>.jsonl.

Usage: run_fuzz.py <engine> <count>
"""

from __future__ import annotations

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from run_census import RAW, SEED

from grammardiff.check import check
from grammardiff.fuzz import SchemaFuzzer
from grammardiff.oracle import Oracle
from grammardiff.pool import Limits, Worker
from grammardiff.witness import generate

SHARDS = 2


def campaign(engine: str, count: int, seed: int, name: str) -> None:
    start = time.time()

    def shard(k: int) -> list[dict[str, Any]]:
        rows = []
        with Worker(engine, Limits(compile_s=5)) as worker:
            for i in range(k, count, SHARDS):
                schema = SchemaFuzzer(seed + i).schema()
                report = check(worker, schema, generate(schema, Oracle(schema), SEED, 8, 8)).to_dict()
                keep = ("verdict", "status", "classification", "valid_tested", "invalid_tested")
                row: dict[str, Any] = {"i": i, **{x: report[x] for x in keep}}
                row["error"] = report["error"][:160]
                row["tokenization_dependent"] = report["tokenization_dependent"]
                for key in ("mask_leaks", "spelling_only", "undecided"):
                    row[key] = report[key]
                row["findings"] = [
                    {x: f[x] for x in ("kind", "classification", "keywords", "witness")}
                    for f in report["findings"]
                ]
                rows.append(row)
        return rows

    with ThreadPoolExecutor(SHARDS) as pool:
        rows = sorted((r for part in pool.map(shard, range(SHARDS)) for r in part), key=lambda r: r["i"])
    with (RAW / name).open("w") as f:
        f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    print(engine, len(rows), "schemas in", round(time.time() - start), "s")


if __name__ == "__main__":
    campaign(sys.argv[1], int(sys.argv[2]), SEED, f"fuzz.{sys.argv[1]}.jsonl")
