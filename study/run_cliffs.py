"""Where does compile time blow up? results/raw/cliffs.<engine>.jsonl.

Usage: run_cliffs.py <engine>. Run on an otherwise idle machine.
Each family doubles one size until the engine errors, hits the 10 s or 1.5 GB limit, or the cap.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from typing import Any

from run_census import LIMITS, RAW

from grammardiff.engines import dumps
from grammardiff.pool import Worker


def closed(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


def nested(n: int) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "integer"}
    for _ in range(n):
        schema = closed({"a": schema}, ["a"])
    return schema


FAMILIES: dict[str, tuple[Callable[[int], Any], int, int]] = {  # build, first size, largest size
    "string maxLength": (lambda n: {"type": "string", "maxLength": n}, 64, 65536),
    "array maxItems": (lambda n: {"type": "array", "items": {"type": "integer"}, "maxItems": n}, 16, 16384),
    "required properties": (
        lambda n: closed({f"p{i}": {"type": "string"} for i in range(n)}, [f"p{i}" for i in range(n)]), 4, 1024),
    "optional properties": (lambda n: closed({f"p{i}": {"type": "string"} for i in range(n)}, []), 4, 1024),
    "enum values": (lambda n: {"enum": [f"value-{i}" for i in range(n)]}, 16, 16384),
    "anyOf branches": (
        lambda n: {"anyOf": [closed({f"k{i}": {"type": "integer"}}, [f"k{i}"]) for i in range(n)]}, 4, 1024),
    "nesting depth": (nested, 4, 256),
}  # fmt: skip


def main() -> None:
    engine = sys.argv[1]
    rows = []
    with Worker(engine, LIMITS) as worker:
        worker.run('{"type":"integer"}', [])  # start-up is not compile time
        for family, (build, size, cap) in FAMILIES.items():
            while size <= cap:
                r = worker.run(dumps(build(size)), [])
                rows.append({"family": family, "size": size, "status": r.status, "ms": r.compile_ms, "error": r.error[:120]})
                if r.status != "ok":
                    break
                size *= 2
            print(engine, family, rows[-1]["size"], rows[-1]["status"], rows[-1]["ms"], flush=True)
    with (RAW / f"cliffs.{engine}.jsonl").open("w") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)


if __name__ == "__main__":
    main()
