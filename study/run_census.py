"""Run every engine over the public corpus: results/raw/census.<engine>.jsonl.

Usage: run_census.py witnesses | run <engine> [limit]
Resumable: schemas already present in the output are skipped.
"""

from __future__ import annotations

import hashlib
import json
import signal
import sys
import threading
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path
from typing import Any

from grammardiff.check import check
from grammardiff.oracle import Oracle
from grammardiff.pool import Limits, Worker
from grammardiff.witness import Witness, generate

ROOT = Path(__file__).resolve().parent.parent
CORPUS = ROOT / ".cache/corpus/schemas.jsonl"
WITNESSES = ROOT / ".cache/corpus/witnesses.jsonl"
RAW = ROOT / "results/raw"
SEED = 20261225
LIMITS = Limits(compile_s=10, witness_s=5, memory_mb=1500)
SHARDS = {"llguidance": 1, "xgrammar": 2, "outlines-core": 3}


class _TooSlow(BaseException):
    """Not an Exception, so the oracle's own error handling cannot swallow it."""


def load(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


def make(row: dict[str, Any]) -> dict[str, Any]:
    def stop(*_: object) -> None:
        raise _TooSlow

    signal.signal(signal.SIGALRM, stop)
    signal.alarm(20)
    try:
        found = generate(row["schema"], Oracle(row["schema"]), SEED)
    except _TooSlow:
        found = []
    finally:
        signal.alarm(0)
    return {"id": row["id"], "witnesses": [[w.text, w.valid, list(w.keywords)] for w in found]}


def witnesses() -> None:
    rows = load(CORPUS)
    with ProcessPoolExecutor(6) as pool, WITNESSES.open("w") as f:
        done = 0
        for out in pool.map(make, rows, chunksize=1):
            f.write(json.dumps(out) + "\n")
            done += bool(out["witnesses"])
    print(f"{len(rows)} schemas, {done} with witnesses")


def record(schema_id: str, report: dict[str, Any]) -> dict[str, Any]:
    keep = ("engine", "verdict", "status", "classification", "valid_tested", "invalid_tested")
    out: dict[str, Any] = {"id": schema_id, **{k: report[k] for k in keep}}
    out["compile_ms"] = None if report["compile_ms"] is None else round(report["compile_ms"], 3)
    out["error"] = report["error"][:160]
    out["tokenization_dependent"] = len(report["tokenization_dependent"])
    out["mask_leaks"] = len(report["mask_leaks"])
    out["spelling_only"] = len(report["spelling_only"])
    out["undecided"] = len(report["undecided"])
    out["findings"] = [
        {
            **{k: f[k] for k in ("kind", "classification", "reason", "keywords")},
            "witness_sha256": hashlib.sha256(f["witness"].encode()).hexdigest()[:16],
        }
        for f in report["findings"]
    ]
    return out


def run(engine: str, limit: int | None) -> None:
    RAW.mkdir(parents=True, exist_ok=True)
    path = RAW / f"census.{engine}.jsonl"
    done = {r["id"] for r in load(path)}
    texts = {r["id"]: [Witness(t, v, tuple(k)) for t, v, k in r["witnesses"]] for r in load(WITNESSES)}
    corpus = load(CORPUS)
    todo = [r for r in corpus[:: 1 if limit is None else max(1, len(corpus) // limit)] if r["id"] not in done]
    lock, start = threading.Lock(), time.time()

    def shard(k: int) -> None:
        with Worker(engine, LIMITS) as worker:
            for row in todo[k :: SHARDS[engine]]:
                out = record(row["id"], check(worker, row["schema"], texts[row["id"]]).to_dict())
                with lock, path.open("a") as f:
                    f.write(json.dumps(out, ensure_ascii=False) + "\n")

    with ThreadPoolExecutor(SHARDS[engine]) as pool:
        list(pool.map(shard, range(SHARDS[engine])))
    print(engine, len(todo), "schemas in", round(time.time() - start), "s")


if __name__ == "__main__":
    if sys.argv[1] == "witnesses":
        witnesses()
    else:
        run(sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else None)
