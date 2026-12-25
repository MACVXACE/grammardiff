import json
from pathlib import Path
from typing import Any

import pytest

from grammardiff.oracle import Oracle
from grammardiff.witness import generate, spellings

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


def test_spellings() -> None:
    got = spellings({"a": 1, "b": {"c": 2, "d": 3}})
    assert len(got) == 2 * 2 * 2
    assert all(json.loads(t) == {"a": 1, "b": {"c": 2, "d": 3}} for t in got)
