"""SARIF 2.1.0 output for code-scanning UIs."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import quote

from . import __version__
from . import classify as c

RULES = {
    "false-accept": "The engine compiles the schema but can emit JSON that violates it",
    "false-reject": "The engine compiles the schema but cannot emit some JSON that it allows",
    "rejected": "The engine refuses to compile the schema",
    "crash": "The engine crashed or panicked on the schema",
    "limit": "Compilation exceeded the time or memory limit",
}
LEVELS = {c.DOCUMENTED_NARROWING: "note", c.EXPLICIT_UNSUPPORTED: "warning"}


def _uri(path: str) -> str:
    """Relative to the working directory when possible, as code-scanning UIs expect."""
    p = Path(path)
    if not p.is_absolute():
        return quote(p.as_posix())
    return quote(p.relative_to(Path.cwd()).as_posix()) if p.is_relative_to(Path.cwd()) else p.as_uri()


def _result(rule: str, level: str, text: str, uri: str, props: dict[str, Any]) -> dict[str, Any]:
    props = {**props, "category": c.CATEGORY.get(props["classification"], "")}
    location = {"physicalLocation": {"artifactLocation": {"uri": _uri(uri)}, "region": {"startLine": 1}}}
    return {
        "ruleId": rule,
        "ruleIndex": list(RULES).index(rule),
        "level": level,
        "message": {"text": text},
        "locations": [location],
        "properties": props,
    }


def to_sarif(files: list[dict[str, Any]]) -> dict[str, Any]:
    results = []
    for entry in files:
        for r in entry["engines"]:
            engine, base = r["engine"], {"engine": r["engine"], "classification": r["classification"]}
            if r["verdict"] in ("REJECTED", "CRASH", "TIMEOUT"):
                rule = {"REJECTED": "rejected", "CRASH": "crash", "TIMEOUT": "limit"}[r["verdict"]]
                level = LEVELS.get(r["classification"], "error")
                results.append(_result(rule, level, f"{engine}: {r['error'] or rule}", entry["uri"], base))
            for f in r["findings"]:
                verb = "accepts invalid" if f["kind"] == "false_accept" else "refuses valid"
                text = f"{engine} {verb} JSON: {f['witness']} ({f['reason']})"
                props = {**base, "classification": f["classification"], "witness": f["witness"]}
                level = LEVELS.get(f["classification"], "error")
                results.append(_result(f["kind"].replace("_", "-"), level, text, entry["uri"], props))
    driver = {
        "name": "grammardiff",
        "version": __version__,
        "rules": [{"id": k, "shortDescription": {"text": v}} for k, v in RULES.items()],
    }
    return {
        "$schema": "https://docs.oasis-open.org/sarif/sarif/v2.1.0/errata01/os/schemas/sarif-schema-2.1.0.json",
        "version": "2.1.0",
        "runs": [{"tool": {"driver": driver}, "results": results}],
    }
