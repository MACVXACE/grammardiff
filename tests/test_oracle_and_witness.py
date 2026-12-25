import json
from pathlib import Path
from typing import Any

import pytest

from grammardiff.oracle import Oracle
from grammardiff.witness import Undecided, generate, reachable

MATRIX: list[dict[str, Any]] = json.loads((Path(__file__).parent / "spec_matrix.json").read_text())


@pytest.mark.parametrize("case", MATRIX, ids=lambda c: c["id"])
def test_oracle_matches_hand_written_expectations(case: dict[str, Any]) -> None:
    oracle = Oracle(case["schema"])
    assert case["valid"] and case["invalid"]
    for w in case["valid"]:
        assert oracle.judge(w).status == "valid", w
    for w in case["invalid"]:
        assert oracle.judge(w).status == "invalid", w


@pytest.mark.parametrize("case", MATRIX, ids=lambda c: c["id"])
def test_generator_covers_and_is_deterministic(case: dict[str, Any]) -> None:
    oracle = Oracle(case["schema"])
    witnesses = generate(case["schema"], oracle, seed=1)
    assert witnesses == generate(case["schema"], oracle, seed=1)
    assert any(w.valid for w in witnesses) and any(not w.valid for w in witnesses)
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


def test_reachable_is_exhaustive_over_key_orders() -> None:
    value = {k: i for i, k in enumerate("abcdefg")}  # 5040 orders
    target = json.dumps(dict(reversed(value.items())), separators=(",", ":"))
    assert reachable(value, target.startswith, target.__eq__) == target
    assert reachable(value, '{"g":6,"x"'.startswith, lambda t: False) is None


def test_reachable_prefers_the_original_order_and_abstains_on_budget() -> None:
    value = {"b": 1.0, "a": ["\u00e9", {"d": 1, "c": 2}]}
    assert reachable(value, lambda t: True, lambda t: True) == '{"b":1.0,"a":["\u00e9",{"d":1,"c":2}]}'
    with pytest.raises(Undecided):
        reachable({str(i): i for i in range(9)}, lambda t: True, lambda t: False)
