"""Re-check findings with no grammardiff code: only public engine APIs and two JSON Schema validators.

Usage: standalone_check.py <engine> < findings.jsonl > verdicts.jsonl
Input rows need `schema`, `witness` and `kind`. A row is confirmed when both validators agree with
the claim and the engine gives the wrong answer. For xgrammar false rejects the schema is also
compiled with any_order=True and strict_mode=False, so key order cannot be the explanation.
"""

import json
import sys
from decimal import Decimal
from typing import Any

import jsonschema
import jsonschema_rs
import tiktoken

ENGINE = sys.argv[1]
enc = tiktoken.get_encoding("cl100k_base")
pieces = enc._mergeable_ranks

if ENGINE == "llguidance":
    import llguidance
    import llguidance.tiktoken

    ll_tokenizer = llguidance.tiktoken.lltokenizer_from_encoding(enc)
elif ENGINE == "xgrammar":
    import xgrammar

    vocab = [b""] * enc.n_vocab
    for piece, i in pieces.items():
        vocab[i] = piece
    info = xgrammar.TokenizerInfo(vocab, xgrammar.VocabType.RAW, vocab_size=enc.n_vocab, stop_token_ids=[enc.eot_token])
    compiler = xgrammar.GrammarCompiler(info, cache_enabled=False)
    bitmask = xgrammar.allocate_token_bitmask(1, enc.n_vocab)
else:
    import outlines_core
    from outlines_core.json_schema import build_regex_from_schema

    ol_vocab = outlines_core.Vocabulary(enc.eot_token, {p: [i] for p, i in pieces.items()})


def compile_schema(schema_text: str, **options: Any) -> Any:
    if ENGINE == "llguidance":
        return llguidance.LLMatcher.grammar_from_json_schema(schema_text)
    if ENGINE == "xgrammar":
        return compiler.compile_json_schema(schema_text, **options)
    return outlines_core.Index(build_regex_from_schema(schema_text), ol_vocab)


def accepts(grammar: Any, tokens: list[int], use_mask: bool) -> bool:
    if ENGINE == "outlines-core":
        state = grammar.get_initial_state()
        for t in tokens:
            if use_mask and t not in grammar.get_allowed_tokens(state):
                return False
            state = grammar.get_next_state(state, t)
            if state is None:
                return False
        return bool(grammar.is_final_state(state))
    if ENGINE == "llguidance":
        matcher = llguidance.LLMatcher(ll_tokenizer, grammar)
        for t in [*tokens, enc.eot_token]:
            if use_mask:
                mask = matcher.compute_bitmask()
                if not mask[t >> 3] >> (t & 7) & 1:
                    return False
            if not matcher.consume_token(t):
                return False
        return True
    matcher = xgrammar.GrammarMatcher(grammar)
    for t in [*tokens, enc.eot_token]:
        if use_mask and matcher.fill_next_token_bitmask(bitmask) and not int(bitmask[0, t >> 5]) >> (t & 31) & 1:
            return False
        if not matcher.accept_token(t):
            return False
    return True


def exact(text: str) -> Any:
    """Parse JSON with decimals kept exact: in binary floats, 0.3 is not a multiple of 0.1."""
    return json.loads(text, parse_float=lambda s: int(Decimal(s)) if Decimal(s) % 1 == 0 else Decimal(s))


def refuse(uri: str) -> Any:
    raise ValueError(f"no network: {uri}")


def main() -> None:
    cache: dict[str, Any] = {}
    for line in sys.stdin:
        row = json.loads(line)
        text, key = row["witness"], json.dumps(row["schema"], ensure_ascii=False)
        if key not in cache:
            cache.clear()
            cache[key] = compile_schema(key)
        cls: Any = jsonschema.validators.validator_for(row["schema"], jsonschema.Draft202012Validator)
        python_says = cls(exact(key)).is_valid(exact(text))
        rust = jsonschema_rs.validator_for(row["schema"], validate_formats=False, retriever=refuse)
        rust_says = rust.is_valid(json.loads(text))
        by_bpe = accepts(cache[key], enc.encode_ordinary(text), True)
        by_bytes = accepts(cache[key], [pieces[bytes([b])] for b in text.encode()], False)
        if row["kind"] == "false_accept":
            confirmed = by_bpe and not python_says and not rust_says
        else:
            confirmed = not by_bpe and not by_bytes and python_says and rust_says
            if ENGINE == "xgrammar" and confirmed:
                loose = compile_schema(key, any_order=True, strict_mode=False)
                confirmed = not accepts(loose, enc.encode_ordinary(text), True)
        out = {"id": row.get("id"), "kind": row["kind"], "confirmed": confirmed, "jsonschema": python_says}
        out |= {"jsonschema_rs": rust_says, "bpe": by_bpe, "bytes": by_bytes}
        print(json.dumps(out), flush=True)


if __name__ == "__main__":
    main()
