import json
from pathlib import Path
from typing import Any

import pytest

from grammardiff.engines import ADAPTERS, BYTES, ENGINE_NAMES, Tokenizer
from grammardiff.oracle import Oracle, unresolved_refs
from grammardiff.witness import Undecided, generate, reachable

MATRIX: list[dict[str, Any]] = json.loads((Path(__file__).parent / "spec_matrix.json").read_text())


@pytest.mark.parametrize("case", MATRIX, ids=lambda c: c["id"])
def test_oracle_matches_hand_written_expectations(case: dict[str, Any]) -> None:
    oracle = Oracle(case["schema"])
    satisfiable = not case["id"].startswith("unsatisfiable")
    assert bool(case["valid"]) == satisfiable and case["invalid"]
    for w in case["valid"]:
        assert oracle.judge(w).status == "valid", w
    for w in case["invalid"]:
        assert oracle.judge(w).status == "invalid", w


@pytest.mark.parametrize("case", MATRIX, ids=lambda c: c["id"])
def test_generator_covers_and_is_deterministic(case: dict[str, Any]) -> None:
    oracle = Oracle(case["schema"])
    witnesses = generate(case["schema"], oracle, seed=1)
    assert witnesses == generate(case["schema"], oracle, seed=1)
    assert any(w.valid for w in witnesses) == bool(case["valid"]) and any(not w.valid for w in witnesses)
    for w in witnesses:
        assert oracle.judge(json.loads(w.text)).status == ("valid" if w.valid else "invalid")


def test_oracle_abstains() -> None:
    d = {"$schema": "http://json-schema.org/draft-07/schema#"}
    # Draft 7 ignores siblings of $ref, 2020-12 does not.
    ref = {**d, "definitions": {"I": {"type": "integer"}}, "properties": {"a": {"$ref": "#/definitions/I", "minimum": 5}}}
    assert Oracle(ref).judge({"a": 1}).status == "ambiguous"
    assert Oracle(ref).judge({"a": 9}).status == "valid"
    assert Oracle({"type": "string", "pattern": r"^\d$"}).judge("\u0663").status == "ambiguous"
    assert Oracle({"type": "string", "pattern": "^a$"}).judge("a\n").status == "ambiguous"
    assert Oracle({"type": "string", "format": "date"}).judge("nonsense").status == "ambiguous"
    assert Oracle({"type": "string", "format": "date"}).judge("2024-01-15").status == "valid"


def test_oracle_never_fetches(monkeypatch: pytest.MonkeyPatch) -> None:
    import socket

    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("network access")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    assert Oracle({"$ref": "https://example.com/s.json"}).judge(1).status == "ambiguous"


def test_oracle_rejects_bad_schema() -> None:
    with pytest.raises(ValueError, match="not a valid JSON Schema"):
        Oracle({"type": "nope"})


def language(*texts: str) -> tuple[str, Any, Any]:
    """A toy engine accepting exactly `texts`; its state is the text consumed so far."""
    return (
        "",
        lambda at, t: at + t if any(x.startswith(at + t) for x in texts) else None,
        lambda at: at in texts,
    )


def test_reachable_is_exhaustive_over_key_orders() -> None:
    value = {k: i for i, k in enumerate("abcdefg")}  # 5040 orders
    target = json.dumps(dict(reversed(value.items())), separators=(",", ":"))
    assert reachable(value, *language(target)) == target
    assert reachable(value, *language(target[:-1] + ',"x":1}')) is None


def test_reachable_prefers_the_original_order_and_abstains_on_budget() -> None:
    value = {"b": 1.0, "a": ["\u00e9", {"d": 1, "c": 2}]}
    anything: tuple[Any, Any, Any] = ("", lambda at, t: at + t, lambda at: True)
    assert reachable(value, *anything) == '{"b":1.0,"a":["\u00e9",{"d":1,"c":2}]}'
    with pytest.raises(Undecided):
        reachable({str(i): i for i in range(9)}, "", lambda at, t: at + t, lambda at: False)


@pytest.mark.parametrize("engine", ENGINE_NAMES)
def test_cursor_agrees_with_the_byte_path(engine: str) -> None:
    """The incremental cursor must describe the same language as `run`."""
    tok = Tokenizer(BYTES)
    drv = ADAPTERS[engine](tok)
    schema = '{"type":"object","properties":{"a":{"type":"integer"},"b":{"enum":["x","xy"]}},"required":["a"]}'
    compiled = drv.compile(schema, {})
    for text in ('{"a":1}', '{"a":1,"b":"xy"}', '{"b":"x","a":1}', '{"a":1', '{"a":"1"}', "{}", '{"a":12,"b":"x"}'):
        state = drv.start(compiled)
        for ch in text:  # one step at a time, so forking is exercised
            state = state if state is None else drv.advance(state, tok.single_bytes(ch))
        got = state is not None and drv.at_end(state)
        assert got == drv.run(compiled, tok.single_bytes(text), masked=False).accepted, text


def test_empty_pattern_matches_every_key() -> None:
    """jsonschema 4.26 forgets an empty pattern when it applies additionalProperties."""
    schema = {"patternProperties": {"": {}}, "additionalProperties": False}
    assert Oracle(schema).judge({"a": 1}).status == "valid"


def test_unresolved_refs() -> None:
    ok = {"$defs": {"a": {"$ref": "#/$defs/b"}, "b": {}}, "properties": {"$ref": {"$ref": "#/$defs/a"}}}
    assert unresolved_refs(ok) == set()
    assert unresolved_refs({**ok, "$defs": {"a": {}}}) == set()
    assert unresolved_refs({"$defs": {"a": {"$ref": "#/$defs/b"}}}) == {"#/$defs/b"}
    assert unresolved_refs({"$defs": {"a": True}, "$ref": "#/$defs/a/items"}) == {"#/$defs/a/items"}
    assert unresolved_refs({"title": "x", "$ref": "#/title"}) == {"#/title"}
    through_text = {"$defs": {"a": {"properties": {"b": "x"}}}, "$ref": "#/$defs/a/properties/b/c"}
    assert unresolved_refs(through_text) == {"#/$defs/a/properties/b/c"}
    named = {"$id": "https://x.test/s.json", "$ref": "s.json#/$defs/a", "$defs": {"a": {}}}
    assert unresolved_refs(named) == set()
    assert unresolved_refs({k: v for k, v in named.items() if k != "$id"}) == {"s.json#/$defs/a"}


@pytest.mark.parametrize(
    ("schema", "text", "valid"),
    [
        ({"type": "string", "maxLength": 3}, '\\"', True),
        ({"type": "integer", "maximum": 9.5}, "10", False),
        ({"type": "integer", "minimum": 0.5}, "0", False),
        ({"type": "string", "pattern": "b"}, "zbz", True),
        ({"type": "object", "properties": {"a": {"type": "integer"}}}, '"zz":1', True),
        ({"properties": {"a": {"type": "integer"}}}, "7", True),
        ({"type": "array", "prefixItems": [{"type": "integer"}, {"type": "integer"}]}, "[]", True),
    ],
)
def test_generator_reaches_known_trouble_spots(schema: object, text: str, valid: bool) -> None:
    for seed in range(5):
        assert any(text in w.text and w.valid == valid for w in generate(schema, Oracle(schema), seed)), seed
