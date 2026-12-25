"""Turn raw engine runs into confirmed, classified findings."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any

from . import classify as c
from .engines import dumps
from .oracle import Oracle
from .pool import Run, Worker
from .witness import Witness, generate, same_order_spellings, spellings

# Documented knobs that relax a documented restriction. If turning one on lets a refused witness
# through, the refusal is documented narrowing and not a bug.
RELAXED: dict[str, tuple[dict[str, Any], str]] = {
    "xgrammar": ({"strict_mode": False}, "strict_mode=True forbids undeclared properties and items"),
    "outlines-core": ({"max_recursion_depth": 5}, "recursion is documented as capped at depth 3"),
}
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
    findings: list[Finding] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def accepted(row: dict[str, Any]) -> bool:
    return "error" not in row and bool(row["bpe"]["accepted"])


def refused(row: dict[str, Any]) -> bool:
    return "error" not in row and not row["bpe"]["accepted"] and not row["bytes"]["accepted"]


def explain_reject(worker: Worker, schema_text: str, witness: str) -> tuple[str, str] | None:
    """Classify a refused valid witness, or None if the value is reachable in another spelling."""
    value = json.loads(witness)
    texts = spellings(value)
    again = worker.run(schema_text, texts)
    if again.status == "ok" and not all(map(refused, again.witnesses)):
        same = set(same_order_spellings(value))
        if any(not refused(r) for t, r in zip(texts, again.witnesses, strict=True) if t in same):
            return None  # only this spelling is refused; the value itself is reachable
        extra = ORDER_UNDOCUMENTED if worker.engine == "outlines-core" else ""
        return c.DOCUMENTED_NARROWING, ORDER_NOTE + extra
    options, why = RELAXED.get(worker.engine, ({}, ""))
    if options and (worker.engine != "outlines-core" or '"$ref"' in schema_text):
        loose = worker.run(schema_text, texts, options)
        if loose.status == "ok" and not all(map(refused, loose.witnesses)):
            return c.DOCUMENTED_NARROWING, why
    return c.SILENT_BUG_UNEXPECTED, "valid JSON refused in every spelling and tokenization tried"


def explain_accept(engine: str, schema: Any, witness: str, warnings: str) -> tuple[str, str]:
    weak, dropped = c.weaken(engine, schema, warnings)
    if weak != schema:
        try:
            if Oracle(weak).judge(json.loads(witness)).status == "valid":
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
            found = explain_reject(worker, schema_text, w.text)
            if found:
                report.findings.append(Finding(worker.engine, "false_reject", *found, w.text))
            else:
                report.spelling_only.append(w.text)
    if report.verdict == "SAFE":
        if report.findings:
            report.verdict = "SILENT_LOSS"
        elif not (report.valid_tested and report.invalid_tested):
            report.verdict = "UNTESTED"
    return report


def check(worker: Worker, schema: Any, witnesses: list[Witness]) -> Report:
    run = worker.run(dumps(schema), [w.text for w in witnesses])
    return judge_run(worker, schema, witnesses, run)


def witnesses_for(schema: Any, seed: int, n_valid: int = 8, n_invalid: int = 12) -> list[Witness]:
    return generate(schema, Oracle(schema), seed, n_valid, n_invalid)
