"""In-process adapters that drive each engine's real token-mask API.

These run native code that can abort or hang, so callers go through `pool`, never here directly.
"compile() did not raise" is never treated as evidence of anything. Each text is driven two ways:

* masked, over its canonical BPE tokens: every token must be set in the engine's mask *and* be
  consumed, which is exactly what an inference server does;
* unmasked, one token per byte: consume only. This asks what language the grammar describes,
  independent of token boundaries. The mask is not consulted because llguidance documents that,
  where bytes are forced, its mask offers only the canonical token (docs/fast_forward.md).
"""

from __future__ import annotations

import importlib.metadata
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

ENCODING = "cl100k_base"
BYTES = "bytes"  # 256 single-byte tokens: compiles far faster, used only while shrinking
ENGINE_NAMES = ("llguidance", "xgrammar", "outlines-core")


@dataclass(frozen=True)
class Step:
    """Outcome of driving one token sequence plus EOS through an engine."""

    accepted: bool
    tokens: int
    rejected_at: int | None  # index of the refused token; == tokens means EOS was refused
    mask_leak: bool = False  # the mask offered a token that consume then refused


class Engine(Protocol):
    name: str

    def compile(self, schema_text: str, options: dict[str, Any]) -> Any: ...
    def run(self, compiled: Any, ids: list[int], masked: bool) -> Step: ...

    # Immutable cursor over the grammar's language, for searches that branch from a shared prefix.
    def start(self, compiled: Any) -> Any: ...
    def advance(self, state: Any, ids: list[int]) -> Any | None: ...
    def at_end(self, state: Any) -> bool: ...


class CompileError(Exception):
    """The engine reported an error instead of producing a grammar."""


class Tokenizer:
    """A real BPE vocabulary, with two tokenizations of any text."""

    def __init__(self, name: str = ENCODING) -> None:
        import tiktoken

        if name == BYTES:
            ranks = {bytes([b]): b for b in range(256)}
            self.enc = tiktoken.Encoding(
                BYTES, pat_str=r"[\s\S]", mergeable_ranks=ranks, special_tokens={"<|endoftext|>": 256}
            )
        else:
            self.enc = tiktoken.get_encoding(name)
        self.ranks: dict[bytes, int] = self.enc._mergeable_ranks
        self.eos: int = self.enc.eot_token
        self.n_vocab: int = self.enc.n_vocab

    def bpe(self, text: str) -> list[int]:
        return list(self.enc.encode_ordinary(text))

    def single_bytes(self, text: str) -> list[int]:
        return [self.ranks[bytes([b])] for b in text.encode()]


class LLGuidance:
    name = "llguidance"

    def __init__(self, tok: Tokenizer) -> None:
        import llguidance
        import llguidance.tiktoken

        self.lib = llguidance
        self.eos = tok.eos
        self.tok = llguidance.tiktoken.lltokenizer_from_encoding(tok.enc)

    def compile(self, schema_text: str, options: dict[str, Any]) -> Any:
        try:
            grammar = self.lib.LLMatcher.grammar_from_json_schema(schema_text, overrides=options or None)
        except ValueError as e:
            raise CompileError(str(e)) from e
        matcher = self.lib.LLMatcher(self.tok, grammar, log_level=0)
        if matcher.is_error():
            raise CompileError(matcher.get_error())
        return matcher

    def run(self, compiled: Any, ids: list[int], masked: bool) -> Step:
        m = compiled.deep_copy()
        for i, t in enumerate([*ids, self.eos]):
            allowed = True
            if masked:
                mask = m.compute_bitmask()
                allowed = bool(mask[t >> 3] >> (t & 7) & 1)
            consumed = bool(m.consume_token(t))
            if not (allowed and consumed):
                return Step(False, len(ids), i, masked and allowed and not consumed)
        return Step(True, len(ids), None)

    def start(self, compiled: Any) -> Any:
        return compiled.deep_copy()

    def advance(self, state: Any, ids: list[int]) -> Any | None:
        m = state.deep_copy()
        return m if m.consume_tokens(ids) else None

    def at_end(self, state: Any) -> bool:
        return bool(state.deep_copy().consume_token(self.eos))


class XGrammar:
    name = "xgrammar"

    def __init__(self, tok: Tokenizer) -> None:
        import xgrammar

        self.lib = xgrammar
        self.eos = tok.eos
        vocab = [b""] * tok.n_vocab
        for piece, i in tok.ranks.items():
            vocab[i] = piece
        info = xgrammar.TokenizerInfo(
            vocab, xgrammar.VocabType.RAW, vocab_size=tok.n_vocab, stop_token_ids=[tok.eos]
        )
        self.compiler = xgrammar.GrammarCompiler(info, max_threads=1, cache_enabled=False)
        self.mask = xgrammar.allocate_token_bitmask(1, tok.n_vocab)

    def compile(self, schema_text: str, options: dict[str, Any]) -> Any:
        try:
            return self.compiler.compile_json_schema(schema_text, **options)
        except (RuntimeError, ValueError) as e:
            # Drop the clock time and build path that xgrammar prefixes, so reports are reproducible.
            raise CompileError(re.sub(r"\[\d\d:\d\d:\d\d\] \S*/cpp/", "cpp/", str(e))) from e

    def run(self, compiled: Any, ids: list[int], masked: bool) -> Step:
        m = self.lib.GrammarMatcher(compiled)
        words = self.mask.numpy()
        for i, t in enumerate([*ids, self.eos]):
            allowed = True
            # False means "every token is allowed", in which case the mask is not written.
            if masked and m.fill_next_token_bitmask(self.mask):
                allowed = bool(int(words[0, t >> 5]) >> (t & 31) & 1)
            consumed = bool(m.accept_token(t))
            if not (allowed and consumed):
                return Step(False, len(ids), i, masked and allowed and not consumed)
        return Step(bool(m.is_terminated()), len(ids), None if m.is_terminated() else len(ids))

    def start(self, compiled: Any) -> Any:
        return self.lib.GrammarMatcher(compiled)

    def advance(self, state: Any, ids: list[int]) -> Any | None:
        m = state.fork()
        return m if all(m.accept_token(t) for t in ids) else None

    def at_end(self, state: Any) -> bool:
        return bool(state.fork().accept_token(self.eos))


class OutlinesCore:
    name = "outlines-core"

    def __init__(self, tok: Tokenizer) -> None:
        import outlines_core

        self.lib = outlines_core
        self.eos = tok.eos
        self.vocab = outlines_core.Vocabulary(tok.eos, {p: [i] for p, i in tok.ranks.items()})

    def compile(self, schema_text: str, options: dict[str, Any]) -> Any:
        try:
            regex = self.lib.json_schema.build_regex_from_schema(schema_text, **options)
            return self.lib.Index(regex, self.vocab)
        except (ValueError, TypeError) as e:
            raise CompileError(str(e)) from e

    def run(self, compiled: Any, ids: list[int], masked: bool) -> Step:
        # The Index transition table *is* the mask: a token is allowed iff it has a transition.
        # EOS is offered in final states but has no transition, so it is tested, never advanced.
        state = compiled.get_initial_state()
        for i, t in enumerate(ids):
            nxt = compiled.get_next_state(state, t)
            if nxt is None:
                return Step(False, len(ids), i)
            state = nxt
        final = bool(compiled.is_final_state(state))
        return Step(final, len(ids), None if final else len(ids))

    def start(self, compiled: Any) -> Any:
        return compiled, compiled.get_initial_state()

    def advance(self, state: Any, ids: list[int]) -> Any | None:
        index, at = state
        for t in ids:
            at = index.get_next_state(at, t)
            if at is None:
                return None
        return index, at

    def at_end(self, state: Any) -> bool:
        return bool(state[0].is_final_state(state[1]))


ADAPTERS: dict[str, Callable[[Tokenizer], Engine]] = {
    "llguidance": LLGuidance,
    "xgrammar": XGrammar,
    "outlines-core": OutlinesCore,
}


def engine_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def installed_engines() -> list[str]:
    return [n for n in ENGINE_NAMES if engine_version(n)]


def dumps(value: Any) -> str:
    """Compact JSON, preserving key order and non-ASCII characters."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
