"""Parent side of engine isolation: hard timeouts, a memory cap, and crash capture."""

from __future__ import annotations

import contextlib
import json
import os
import selectors
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Self

import psutil

from .engines import ENCODING


@dataclass(frozen=True)
class Limits:
    compile_s: float = 10.0
    witness_s: float = 5.0
    search_s: float = 30.0
    startup_s: float = 120.0
    memory_mb: int = 1500
    repeats: int = 1


@dataclass
class Run:
    """What one engine did with one schema and its witnesses."""

    status: str  # ok | rejected | panic | crash | timeout | oom
    compile_ms: float | None = None
    error: str = ""
    warnings: str = ""
    witnesses: list[dict[str, Any]] = field(default_factory=list)
    reached: list[str | None] = field(default_factory=list)


class _Died(Exception):
    def __init__(self, status: str, detail: str) -> None:
        super().__init__(detail)
        self.status, self.detail = status, detail


class Worker:
    """One persistent subprocess for one engine, restarted after any death."""

    def __init__(self, engine: str, limits: Limits | None = None, vocab: str = ENCODING) -> None:
        self.engine, self.vocab = engine, vocab
        self.limits = limits or Limits()
        self.proc: subprocess.Popen[bytes] | None = None
        self.buf = b""
        fd, name = tempfile.mkstemp(prefix=f"gd-{engine}-", suffix=".err")
        os.close(fd)
        self.errpath = Path(name)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._kill()
        self.errpath.unlink(missing_ok=True)

    def _kill(self) -> None:
        if self.proc is not None:
            self.proc.kill()
            self.proc.wait()
            for pipe in (self.proc.stdin, self.proc.stdout):
                if pipe:
                    with contextlib.suppress(OSError):
                        pipe.close()
        self.proc, self.buf = None, b""

    def _start(self) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "grammardiff.worker", self.engine, str(self.errpath), self.vocab],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )
        self._recv(self.limits.startup_s)

    def _recv(self, timeout: float) -> dict[str, Any]:
        assert self.proc and self.proc.stdout
        deadline = time.monotonic() + timeout
        ps = psutil.Process(self.proc.pid)
        with selectors.DefaultSelector() as sel:
            sel.register(self.proc.stdout, selectors.EVENT_READ)
            while b"\n" not in self.buf:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise _Died("timeout", f"exceeded {timeout:g}s")
                if sel.select(min(left, 0.1)):
                    chunk = os.read(self.proc.stdout.fileno(), 1 << 20)
                    if not chunk:
                        raise self._post_mortem()
                    self.buf += chunk
                    continue
                with contextlib.suppress(psutil.Error):
                    if ps.memory_info().rss > self.limits.memory_mb << 20:
                        raise _Died("oom", f"exceeded {self.limits.memory_mb} MB resident memory")
        line, self.buf = self.buf.split(b"\n", 1)
        msg: dict[str, Any] = json.loads(line)
        return msg

    def _post_mortem(self) -> _Died:
        assert self.proc
        code = self.proc.wait()
        with contextlib.suppress(ValueError):
            if code < 0:
                name = signal.Signals(-code).name
                return _Died("crash", f"killed by {name}: {self._stderr()[-1500:]}")
        return _Died("crash", f"exit code {code}: {self._stderr()[-1500:]}")

    def _stderr(self) -> str:
        return self.errpath.read_text(errors="replace")

    def run(
        self,
        schema: str,
        witnesses: list[str],
        options: dict[str, Any] | None = None,
        reach: list[str] | None = None,
        orders: bool = True,
    ) -> Run:
        """Compile `schema`, drive `witnesses`, and look for an accepted spelling of each of `reach`.

        With `orders`, that search also covers every key order.
        """
        if self.proc is None:
            try:
                self._start()
            except _Died as d:
                self._kill()
                raise RuntimeError(f"{self.engine} worker failed to start: {d.detail}") from d
        assert self.proc and self.proc.stdin
        req = {
            "schema": schema,
            "witnesses": witnesses,
            "reach": reach or [],
            "orders": orders,
            "options": options or {},
            "repeats": self.limits.repeats,
        }
        result = Run("ok")
        try:
            try:
                self.proc.stdin.write(json.dumps(req).encode() + b"\n")
                self.proc.stdin.flush()
            except BrokenPipeError:
                raise self._post_mortem() from None
            msg = self._recv(self.limits.compile_s * self.limits.repeats)
            result.compile_ms = msg["ms"]
            if not msg["ok"]:
                result.status = "panic" if msg["kind"] == "panic" else "rejected"
                result.error = msg["error"]
                return result
            result.warnings = msg["warnings"]
            for _ in reach or []:
                result.reached.append(self._recv(self.limits.search_s)["text"])
            for _ in witnesses:
                result.witnesses.append(self._recv(self.limits.witness_s))
        except _Died as d:
            self._kill()
            # Death after a successful compile is a matcher failure; keep the results so far.
            phase = "compile" if result.compile_ms is None else f"witness {len(result.witnesses)}"
            result.status, result.error = d.status, f"[{phase}] {d.detail}"
        return result
