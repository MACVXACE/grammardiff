"""Assign each minimized finding to a root cause, by the shape of its minimal schema.

Rules are tried in order and the first match wins. A finding no rule matches is reported as
"unattributed", never guessed. `upstream` names the issue or pull request that already covers the
cause, as found on 2026-12-25.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, NamedTuple

from grammardiff.classify import STRUCTURAL, rewrite

S = dict[str, Any]
COMBINATORS = {"allOf", "anyOf", "oneOf"}
BOUNDS = {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf"}
OBJECT = {"properties", "additionalProperties", "patternProperties", "propertyNames", "required", "minProperties", "maxProperties"}
ESCAPED = ('\\"', "\\\\", "\\n", "\\t", "\\r", "\\b", "\\f", "\\u")


class Rule(NamedTuple):
    id: str
    engine: str
    kind: str
    title: str
    upstream: str
    test: Callable[[S, str], bool]  # one subschema, witness text


def keys(s: S) -> set[str]:
    return set(s) - STRUCTURAL


def beside(s: S, group: set[str]) -> bool:
    return bool(keys(s) & group) and bool(keys(s) - group)


def undeclared(s: S) -> bool:
    required = s.get("required")
    return isinstance(required, list) and any(r not in s.get("properties", {}) for r in required)


def unanchored(s: S) -> bool:
    p = s.get("pattern")
    return isinstance(p, str) and not (p.startswith("^") and p.endswith("$"))


X, O, L = "xgrammar", "outlines-core", "llguidance"
ACCEPT, REJECT = "false_accept", "false_reject"
RULES = [
    Rule("combinator-sibling", X, ACCEPT, "Keywords beside allOf, anyOf or oneOf are dropped", "#858",
         lambda s, w: beside(s, COMBINATORS)),
    Rule("ref-sibling", X, ACCEPT, "Keywords beside $ref are dropped", "#1205, #1230",
         lambda s, w: beside(s, {"$ref"})),
    Rule("enum-sibling", X, ACCEPT, "Keywords beside enum or const are dropped", "#1205",
         lambda s, w: beside(s, {"enum", "const"})),
    Rule("length-with-pattern", X, ACCEPT, "Length bounds are dropped beside pattern or format", "#966",
         lambda s, w: bool(keys(s) & {"minLength", "maxLength"}) and bool(keys(s) & {"pattern", "format"})),
    Rule("property-names-closed", X, ACCEPT, "propertyNames reopens an object closed by additionalProperties: false", "PR #970",
         lambda s, w: "propertyNames" in s and s.get("additionalProperties") is False),
    Rule("property-names-declared", X, ACCEPT, "propertyNames is not applied to declared or pattern-matched keys", "#958, #959",
         lambda s, w: "propertyNames" in s and bool(keys(s) & {"properties", "patternProperties"})),
    Rule("required-undeclared", X, ACCEPT, "Required names that are not in properties are never required", "#1162",
         lambda s, w: undeclared(s)),
    Rule("untyped-keywords", X, ACCEPT, "Constraints without a type keyword are ignored", "PR #1101",
         lambda s, w: "type" not in s and "$ref" not in s and bool(keys(s) & (BOUNDS | OBJECT | {"minLength", "maxLength", "pattern"}))),
    Rule("length-escapes", X, REJECT, "Length-bounded strings cannot contain escaped characters", "#800",
         lambda s, w: bool(keys(s) & {"minLength", "maxLength"}) and any(e in w for e in ESCAPED)),
    Rule("pattern-unanchored", X, REJECT, "pattern must match the whole string instead of any part of it", "#838",
         lambda s, w: unanchored(s)),
    Rule("pattern-properties-open", X, REJECT, "patternProperties refuses keys that additionalProperties allows", "#1164",
         lambda s, w: "patternProperties" in s and s.get("additionalProperties") is not False),
    Rule("untyped-object", X, REJECT, "Object keywords without a type refuse non-object values", "#1139",
         lambda s, w: "type" not in s and bool(keys(s) & OBJECT)),
    Rule("multiple-of-spelling", L, REJECT, "A decimal multipleOf refuses numbers without trailing zeros", "#513",
         lambda s, w: "multipleOf" in s),
    Rule("integer-bound-precision", L, REJECT, "Integer bounds above 2^53 are rounded", "#430 (closed)",
         lambda s, w: any(abs(s.get(k, 0)) > 2**53 for k in ("minimum", "maximum"))),
]  # fmt: skip


def root_cause(engine: str, kind: str, schema: Any, witness: str) -> Rule | None:
    subschemas: list[S] = []

    def collect(s: S) -> S:
        subschemas.append(s)
        return s

    rewrite(schema, collect)
    for rule in RULES:
        if (rule.engine, rule.kind) == (engine, kind) and any(rule.test(s, witness) for s in subschemas):
            return rule
    return None


if __name__ == "__main__":
    import sys
    from collections import Counter
    from pathlib import Path

    raw = Path(__file__).resolve().parent.parent / "results/raw" / f"minimal.{sys.argv[1]}.jsonl"
    seen: Counter[str] = Counter()
    for line in raw.read_text().splitlines():
        r = json.loads(line)
        if r["reproduced"]:
            rule = root_cause(sys.argv[1], r["kind"], r["schema"], r["witness"])
            seen[rule.id if rule else "unattributed"] += 1
            if not rule:
                print(r["kind"], r["cause"], json.dumps(r["schema"], ensure_ascii=False)[:300], "<-", r["witness"][:80])
    print(dict(seen))
