"""Classification, minimization and isolation against the live engines."""

import json
import os
import signal
from collections.abc import Iterator
from typing import Any, cast

import pytest

from grammardiff import classify as c
from grammardiff.check import UNDECIDED, check, explain_rejects, witnesses_for
from grammardiff.engines import BYTES, dumps
from grammardiff.minimize import minimize, reproduce
from grammardiff.oracle import Oracle
from grammardiff.pool import Limits, Run, Worker
from grammardiff.witness import Witness


@pytest.fixture(scope="module")
def xg() -> Iterator[Worker]:
    with Worker("xgrammar") as w:
        yield w


UNIQUE = {"type": "array", "items": {"type": "integer"}, "uniqueItems": True}


def one(worker: Worker, schema: Any, value: Any, valid: bool) -> Any:
    kw = Oracle(schema).judge(value)
    assert kw.status == ("valid" if valid else "invalid")
    return check(worker, schema, [Witness(dumps(value), valid, kw.keywords)])


def test_documented_drop_versus_bug(xg: Worker) -> None:
    dropped = one(xg, UNIQUE, [1, 1], False).findings[0]
    assert dropped.classification == c.SILENT_DROP_DOCUMENTED
    assert dropped.reason.endswith("uniqueItems")
    bug = one(xg, {"type": "string", "enum": ["a", "abc"], "minLength": 2}, "a", False).findings[0]
    assert bug.classification == c.SILENT_BUG_UNEXPECTED


def test_drop_does_not_excuse_an_unrelated_violation(xg: Worker) -> None:
    schema = {"type": "string", "enum": ["a", "abc"], "minLength": 2, "not": {"const": "zzz"}}
    assert one(xg, schema, "a", False).findings[0].classification == c.SILENT_BUG_UNEXPECTED


def test_narrowing_is_not_a_bug(xg: Worker) -> None:
    schema: Any = {"type": "object", "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}}}
    assert one(xg, schema, {"b": 1, "a": 2}, True).findings[0].classification == c.DOCUMENTED_NARROWING
    assert one(xg, schema, {"z": 1}, True).findings[0].classification == c.DOCUMENTED_NARROWING


def test_order_narrowing_with_many_keys_is_not_a_bug() -> None:
    """Regression: capping the permutations tried once turned this into a fake bug."""
    schema = {"type": "object", "required": ["last"]}
    value = {"a": 1, "b": 2, "c": 3, "d": 4, "e": 5, "last": 6}
    with Worker("llguidance") as w:
        assert one(w, schema, value, True).findings[0].classification == c.DOCUMENTED_NARROWING


def test_unfinished_search_with_documented_options_is_not_a_bug() -> None:
    """Seen in the census: any_order=True made large schemas exceed the compile limit."""

    class Slow:
        engine = "xgrammar"

        def run(self, _s: str, _w: list[str], options: Any, reach: list[str], orders: bool) -> Run:
            return Run("timeout") if options else Run("ok", reached=[None] * len(reach))

    assert [k for k, _ in explain_rejects(cast(Worker, Slow()), "{}", ["1"])] == [UNDECIDED]


def test_respelling_is_not_a_refusal(xg: Worker) -> None:
    report = one(xg, {"type": "integer"}, 1.0, True)
    assert not report.findings and report.spelling_only == ["1.0"]


def test_explicit_error_is_fail_closed() -> None:
    with Worker("llguidance") as w:
        report = one(w, UNIQUE, [1, 1], False)
    assert (report.verdict, report.classification) == ("REJECTED", c.EXPLICIT_UNSUPPORTED)


def test_minimizer_shrinks_and_keeps_the_cause(xg: Worker) -> None:
    schema = {
        "title": "Order", "type": "object",
        "properties": {
            "id": {"type": "integer"},
            "status": {"type": "string", "enum": ["a", "open", "closed"], "minLength": 2},
            "notes": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["id", "status"], "additionalProperties": False,
    }
    value = {"id": 7, "status": "a", "notes": ["x", "y"]}
    finding = one(xg, schema, value, False).findings[0]
    with Worker("xgrammar", vocab=BYTES) as fast:
        m = minimize(xg, schema, finding, fast=fast)
    assert m and m.complete and m.cause == "enum"
    assert set(m.schema) >= {"enum", "minLength"} and len(dumps(m.schema)) < 60
    assert reproduce(xg, m.schema, json.loads(m.witness), finding, "enum")


def test_minimizer_sees_through_references(xg: Worker) -> None:
    schema = {"$defs": {"T": {"type": "string", "enum": ["a"], "minLength": 2}}, "items": {"$ref": "#/$defs/T"}}
    m = minimize(xg, {"type": "array", **schema}, one(xg, {"type": "array", **schema}, ["a"], False).findings[0])
    assert m and m.cause == "enum" and "$ref" not in dumps(m.schema)


def test_abstention_after_a_documented_drop_is_not_a_bug(xg: Worker) -> None:
    f = one(xg, {"type": "string", "maxLength": 4, "format": "email"}, "r@exa", False).findings[0]
    assert f.classification == c.SILENT_DROP_DOCUMENTED


def test_minimizer_refuses_what_does_not_reproduce(xg: Worker) -> None:
    finding = one(xg, UNIQUE, [1, 1], False).findings[0]
    assert minimize(xg, {"type": "array"}, finding) is None


def test_worker_survives_crash_hang_and_memory() -> None:
    with Worker("llguidance", Limits(compile_s=1)) as w:
        assert w.run('{"type":"integer"}', ["1"]).status == "ok"
        assert w.proc
        os.kill(w.proc.pid, signal.SIGSTOP)
        assert w.run('{"type":"integer"}', ["1"]).status == "timeout"
        assert w.run('{"type":"integer"}', ["1"]).status == "ok"
        os.kill(w.proc.pid, signal.SIGSEGV)
        dead = w.run('{"type":"integer"}', ["1"])
        assert dead.status == "crash" and "SIGSEGV" in dead.error
    with Worker("llguidance", Limits(memory_mb=10)) as w, pytest.raises(RuntimeError, match="10 MB"):
        w.run("{}", [])


def test_whole_pipeline_on_a_clean_schema(xg: Worker) -> None:
    schema = {
        "type": "object", "properties": {"n": {"type": "integer", "minimum": 0, "maximum": 9}},
        "required": ["n"], "additionalProperties": False,
    }
    report = check(xg, schema, witnesses_for(schema, seed=3))
    assert report.verdict == "SAFE" and report.valid_tested and report.invalid_tested
