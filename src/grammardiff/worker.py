"""Subprocess entry point: one engine, line-delimited JSON on stdin/stdout.

stderr (including native warnings, Rust panics and C++ aborts) goes to a file the parent reads, so
diagnostics survive even when this process does not.
"""

from __future__ import annotations

import ctypes
import json
import os
import statistics
import sys
import time
from typing import Any

from .engines import ADAPTERS, CompileError, Engine, Tokenizer
from .witness import Undecided, reachable


def _timed_compile(
    engine: Engine, schema: str, options: dict[str, Any], repeats: int
) -> tuple[Any, float]:
    times: list[float] = []
    compiled: Any = None
    for _ in range(repeats):
        start = time.perf_counter()
        compiled = engine.compile(schema, options)
        times.append((time.perf_counter() - start) * 1000)
        if times[0] > 100:
            break
    return compiled, statistics.median(times)


def _reach(engine: Engine, tok: Tokenizer, compiled: Any, value: Any, any_order: bool) -> str | None:
    """An accepted text for `value`, "undecided", or None when no key order works."""

    def advance(state: Any, text: str) -> Any | None:
        return engine.advance(state, tok.single_bytes(text))

    try:
        return reachable(value, engine.start(compiled), advance, engine.at_end, any_order)
    except Undecided:
        return "undecided"


def _no_core_dump() -> None:
    """On Linux a crash took up to 2.4 s to write its core dump, long enough to look like a timeout."""
    if sys.platform == "linux":
        ctypes.CDLL(None).prctl(4, 0, 0, 0, 0)  # PR_SET_DUMPABLE


def main() -> None:
    _no_core_dump()
    name, errpath, vocab = sys.argv[1:4]
    out = os.fdopen(os.dup(1), "w", encoding="utf-8")
    err = os.open(errpath, os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
    os.dup2(err, 1)
    os.dup2(err, 2)

    def send(msg: dict[str, Any]) -> None:
        out.write(json.dumps(msg) + "\n")
        out.flush()

    tok = Tokenizer(vocab)
    engine = ADAPTERS[name](tok)
    send({"phase": "ready"})
    for line in sys.stdin:
        req = json.loads(line)
        os.ftruncate(err, 0)
        start = time.perf_counter()
        try:
            compiled, ms = _timed_compile(engine, req["schema"], req["options"], req["repeats"])
        except CompileError as e:
            ms = (time.perf_counter() - start) * 1000
            kind = "panic" if "panic" in str(e).lower() else "error"
            send({"phase": "compiled", "ok": False, "kind": kind, "error": str(e)[:2000], "ms": ms})
            continue
        except BaseException as e:  # noqa: BLE001  pyo3 raises Rust panics as BaseException
            ms = (time.perf_counter() - start) * 1000
            kind = "panic" if "Panic" in type(e).__name__ else "error"
            text = f"{type(e).__name__}: {e}"[:2000]
            send({"phase": "compiled", "ok": False, "kind": kind, "error": text, "ms": ms})
            continue
        sys.stderr.flush()
        warnings = os.pread(err, 20000, 0).decode(errors="replace")
        send({"phase": "compiled", "ok": True, "ms": ms, "warnings": warnings})
        for text in req["reach"]:
            send({"phase": "reach", "text": _reach(engine, tok, compiled, json.loads(text), req["orders"])})
        for text in req["witnesses"]:
            row: dict[str, Any] = {"phase": "witness"}
            try:
                row["bpe"] = vars(engine.run(compiled, tok.bpe(text), masked=True))
                row["bytes"] = vars(engine.run(compiled, tok.single_bytes(text), masked=False))
            except BaseException as e:  # noqa: BLE001  same reason
                row = {"phase": "witness", "error": f"{type(e).__name__}: {e}"[:2000]}
            send(row)


if __name__ == "__main__":
    main()
