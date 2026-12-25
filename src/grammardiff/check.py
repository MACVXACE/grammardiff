"""Turn raw engine runs into confirmed, classified findings."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any

from . import classify as c
from .engines import dumps
from .oracle import Oracle
from .pool import Run, Worker
from .witness import Witness, generate, plain

# Documented knobs that relax a documented restriction. If turning one on lets a refused witness
# through, the refusal is documented narrowing and not a bug.
RELAXED: dict[str, tuple[dict[str, Any], str]] = {
    "xgrammar": (
        {"strict_mode": False, "any_order": True},
        "strict_mode=True and any_order=False forbid undeclared members and other orders",
    ),
    "outlines-core": ({"max_recursion_depth": 5}, "recursion is documented as capped at depth 3"),
}
SPELLING_ONLY, UNDECIDED = "SPELLING_ONLY", "UNDECIDED"  # never reported as findings
SPELLING_NOTE = "same value and order accepted in another spelling"
ORDER_NOTE = "only the schema's own property order is generated"
ORDER_UNDOCUMENTED = " (inherent to its regex output, but not stated in outlines-core's docs)"


@dataclass(frozen=True)
class Finding:
    engine: str
    kind: str  # false_accept | false_reject
    classification: str
    reason: str
    witness: str
    keywords: tuple[str, ...] = ()


@dataclass
class Report:
    engine: str
    verdict: str  # SAFE | SILENT_LOSS | REJECTED | CRASH | TIMEOUT | UNTESTED
    status: str
    compile_ms: float | None = None
    error: str = ""
    classification: str = ""
    valid_tested: int = 0
    invalid_tested: int = 0
    tokenization_dependent: list[str] = field(default_factory=list)
    mask_leaks: list[str] = field(default_factory=list)
    spelling_only: list[str] = field(default_factory=list)
    undecided: list[str] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def accepted(row: dict[str, Any]) -> bool:
    return "error" not in row and bool(row["bpe"]["accepted"])


def refused(row: dict[str, Any]) -> bool:
    return "error" not in row and not row["bpe"]["accepted"] and not row["bytes"]["accepted"]


def explain_rejects(worker: Worker, schema_text: str, witnesses: list[str]) -> list[tuple[str, str]]:
    """Classify refused valid witnesses, with at most three extra compiles however many there are."""
    settled: dict[str, tuple[str, str]] = {}
    unknown: set[str] = set()  # the documented options might explain these, but that search did not finish
    options, why = RELAXED.get(worker.engine, ({}, ""))

    def search(use: dict[str, Any], orders: bool) -> list[tuple[str, str | None]]:
        texts = [w for w in witnesses if w not in settled]
        got = worker.run(schema_text, [], use, reach=texts, orders=orders).reached if texts else []
        return list(zip(texts, got + ["undecided"] * (len(texts) - len(got)), strict=True))  # it may have died

    if worker.engine == "xgrammar":
        # Its options lift both documented limits at once, which spares most key-order searches.
        for w, hit in search({}, orders=False):
            if hit and hit != "undecided":
                settled[w] = (SPELLING_ONLY, SPELLING_NOTE)
        for w, hit in search(options, orders=False):
            if hit == "undecided":
                unknown.add(w)
            elif hit:
                settled[w] = (c.DOCUMENTED_NARROWING, why)
    for w, hit in search({}, orders=True):
        if hit == "undecided":
            settled[w] = (UNDECIDED, "key-order search budget exhausted")
        elif hit and dumps(plain(json.loads(hit))) == dumps(plain(json.loads(w))):
            settled[w] = (SPELLING_ONLY, SPELLING_NOTE)
        elif hit:
            extra = ORDER_UNDOCUMENTED if worker.engine == "outlines-core" else ""
            settled[w] = (c.DOCUMENTED_NARROWING, ORDER_NOTE + extra)
    if worker.engine == "outlines-core" and '"$ref"' in schema_text:
        for w, hit in search(options, orders=True):
            if hit == "undecided":
                settled[w] = (UNDECIDED, "key-order search budget exhausted")
            elif hit:
                settled[w] = (c.DOCUMENTED_NARROWING, why)
    for w in unknown:
        settled.setdefault(w, (UNDECIDED, "the search with the documented options did not finish"))
    bug = (c.SILENT_BUG_UNEXPECTED, "valid JSON refused in every key order")
    return [settled.get(w, bug) for w in witnesses]


def explain_accept(engine: str, schema: Any, witness: str, warnings: str) -> tuple[str, str]:
    weak, dropped = c.weaken(engine, schema, warnings)
    if weak != schema:
        try:
            # "Ambiguous" also counts: the violation is no longer certain, so do not call it a bug.
            if Oracle(weak).judge(json.loads(witness)).status != "invalid":
                return c.SILENT_DROP_DOCUMENTED, "ignored by the engine: " + ", ".join(dropped)
        except ValueError:
            pass
    return c.SILENT_BUG_UNEXPECTED, "invalid JSON accepted, and no documented drop explains it"


def judge_run(worker: Worker, schema: Any, witnesses: list[Witness], run: Run) -> Report:
    report = Report(worker.engine, "SAFE", run.status, run.compile_ms, run.error)
    match run.status:
        case "rejected":
            report.verdict, report.classification = "REJECTED", c.EXPLICIT_UNSUPPORTED
            return report
        case "panic" | "crash":
            report.verdict, report.classification = "CRASH", c.SILENT_BUG_UNEXPECTED
        case "timeout" | "oom":
            report.verdict, report.classification = "TIMEOUT", c.COMPILE_TIMEOUT_OR_BLOWUP
    schema_text = dumps(schema)
    refusals: list[str] = []
    for w, row in zip(witnesses, run.witnesses, strict=False):
        if "error" in row:
            report.verdict, report.classification = "CRASH", c.SILENT_BUG_UNEXPECTED
            report.error = report.error or row["error"]
            continue
        report.valid_tested += w.valid
        report.invalid_tested += not w.valid
        if row["bpe"]["accepted"] != row["bytes"]["accepted"]:
            report.tokenization_dependent.append(w.text)
        if row["bpe"]["mask_leak"]:
            report.mask_leaks.append(w.text)
        if not w.valid and accepted(row):
            cls, why = explain_accept(worker.engine, schema, w.text, run.warnings)
            report.findings.append(Finding(worker.engine, "false_accept", cls, why, w.text, w.keywords))
        elif w.valid and refused(row):
            refusals.append(w.text)
    for text, (cls, why) in zip(refusals, explain_rejects(worker, schema_text, refusals), strict=True):
        if cls == SPELLING_ONLY:
            report.spelling_only.append(text)
        elif cls == UNDECIDED:
            report.undecided.append(text)
        else:
            report.findings.append(Finding(worker.engine, "false_reject", cls, why, text))
    if report.verdict == "SAFE":
        if report.findings:
            report.verdict = "SILENT_LOSS"
        elif not (report.valid_tested and report.invalid_tested):
            report.verdict = "UNTESTED"
    return report


def check(worker: Worker, schema: Any, witnesses: list[Witness]) -> Report:
    run = worker.run(dumps(schema), [w.text for w in witnesses])
    return judge_run(worker, schema, witnesses, run)


def witnesses_for(schema: Any, seed: int, n_valid: int = 12, n_invalid: int = 12) -> list[Witness]:
    return generate(schema, Oracle(schema), seed, n_valid, n_invalid)
