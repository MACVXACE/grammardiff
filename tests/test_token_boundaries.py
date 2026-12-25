"""The verdict must depend on the text and the schema, never on how this driver cut it into tokens."""

import json
import random
from functools import cache
from typing import Any

import pytest

from grammardiff.engines import ADAPTERS, ENGINE_NAMES, Tokenizer, dumps

ANY_STRING = {"type": "array", "items": {"type": "string"}}
OBJECT = {
    "type": "object", "properties": {"é😊": {"type": "string"}, "n": {"type": "integer"}},
    "required": ["é😊", "n"], "additionalProperties": False,
}  # fmt: skip
NUMBERS = {"type": "array", "items": {"type": "number"}}
ESCAPED = '["\\u00e9\\ud83d\\ude0a"]'  # only xgrammar allows \\u escapes by default; generated witnesses never use them
# schema, text, expected verdict
CASES: list[tuple[Any, str, bool]] = [
    (ANY_STRING, '["é"]', True),
    (ANY_STRING, '["😊😊"]', True),
    (ANY_STRING, '["👩‍👩‍👧 नमस्ते 漢字"]', True),
    (ANY_STRING, '["   "," "]', True),
    (ANY_STRING, '["\\"\\\\\\n","]","}"]', True),
    (ANY_STRING, '["<|endoftext|>"]', True),
    (ANY_STRING, '["a",1]', False),
    (ANY_STRING, '["a"', False),
    (ANY_STRING, '["a"]]', False),
    (OBJECT, '{"é😊":"漢","n":10}', True),
    (OBJECT, '{"é😊":"漢","n":"10"}', False),
    (OBJECT, '{"é😊":"漢"}', False),
    (NUMBERS, "[0,-1,1000000,3.14159,-0.001]", True),
    (NUMBERS, "[1e+5,2.5E-3]", True),
    (NUMBERS, "[01]", False),
    (NUMBERS, "[1.]", False),
    (NUMBERS, "[.5]", False),
    (NUMBERS, "[+1]", False),
    (NUMBERS, "[1,]", False),
    (NUMBERS, "[--1]", False),
    (NUMBERS, "[NaN]", False),
]


@cache
def engine(name: str) -> Any:
    return ADAPTERS[name](tokenizer())


@cache
def tokenizer() -> Tokenizer:
    return Tokenizer()


@cache
def compiled(name: str, schema_text: str) -> Any:
    return engine(name).compile(schema_text, {})


def random_cut(text: str, rng: random.Random) -> list[int]:
    """Some sequence of real vocabulary tokens that spells `text`, usually not the canonical one."""
    data, ids, at = text.encode(), [], 0
    while at < len(data):
        sizes = [n for n in range(1, 17) if at + n <= len(data) and data[at : at + n] in tokenizer().ranks]
        n = rng.choice(sizes)
        ids.append(tokenizer().ranks[data[at : at + n]])
        at += n
    return ids


@pytest.mark.parametrize("name", ENGINE_NAMES)
def test_every_cut_gives_the_same_answer(name: str) -> None:
    rng, problems = random.Random(20261225), []
    for schema, text, want in CASES:
        grammar = compiled(name, dumps(schema))
        ids = tokenizer().bpe(text)
        assert tokenizer().enc.decode(ids) == text
        if engine(name).run(grammar, ids, True).accepted != want:
            problems.append((text, "canonical tokens, masked", want))
        cuts = [tokenizer().single_bytes(text)] + [random_cut(text, rng) for _ in range(40)]
        problems += [(text, cut, want) for cut in cuts if engine(name).run(grammar, cut, False).accepted != want]
    assert not problems, "\n".join(map(str, problems[:10]))


@pytest.mark.parametrize("name", ENGINE_NAMES)
def test_an_engine_specific_spelling_is_still_cut_invariant(name: str) -> None:
    rng, grammar = random.Random(7), compiled(name, dumps(ANY_STRING))
    want = name == "xgrammar"
    assert engine(name).run(grammar, tokenizer().bpe(ESCAPED), True).accepted == want
    assert all(engine(name).run(grammar, random_cut(ESCAPED, rng), False).accepted == want for _ in range(40))


@pytest.mark.parametrize("name", ENGINE_NAMES)
def test_eos_is_allowed_only_at_the_end(name: str) -> None:
    for schema, text, want in CASES:
        if want:
            grammar, ids = compiled(name, dumps(schema)), tokenizer().bpe(text)
            for k in range(len(ids)):
                step = engine(name).run(grammar, ids[:k], True)
                assert not step.accepted and step.rejected_at == k, (text, k)


@pytest.mark.parametrize("name", ENGINE_NAMES)
def test_mask_matches_consume_along_real_texts(name: str) -> None:
    """A masked refusal must point at a token the grammar itself refuses, for these simple schemas."""
    for schema, text, _ in CASES:
        grammar, ids = compiled(name, dumps(schema)), tokenizer().bpe(text)
        masked, free = (engine(name).run(grammar, ids, m) for m in (True, False))
        assert (masked.accepted, masked.rejected_at) == (free.accepted, free.rejected_at), text
        assert not masked.mask_leak


@pytest.mark.parametrize("name", ENGINE_NAMES)
def test_whitespace_inside_strings_is_not_structure(name: str) -> None:
    schema = {"type": "object", "properties": {"s": {"const": "a  b"}}, "required": ["s"], "additionalProperties": False}
    for value, want in (("a  b", True), ("a b", False), ("a   b", False), (" a  b", False)):
        text = json.dumps({"s": value}, separators=(",", ":"))
        assert engine(name).run(compiled(name, dumps(schema)), tokenizer().bpe(text), True).accepted == want, text


def test_random_cuts_really_differ_from_canonical() -> None:
    rng = random.Random(1)
    text = CASES[2][1]
    cuts = {tuple(random_cut(text, rng)) for _ in range(40)}
    assert len(cuts) > 20 and any(len(c) > len(tokenizer().bpe(text)) for c in cuts)
