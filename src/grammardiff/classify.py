"""Separate documented behaviour from bugs, using a test instead of an opinion.

`weaken` rewrites a schema by deleting exactly what an engine says it ignores. If a falsely accepted
witness is valid under the weakened schema, the documented drop fully explains it. If not, something
else is wrong. The statements relied on, all at the pinned versions:

* xgrammar 0.2.9, cpp/json_schema_converter.cc: `WarnUnsupportedKeywords` lists the keywords in
  XGRAMMAR_IGNORED, but is always called with verbose=false, so users never see a message. Other
  drops do log a warning at compile time, matched by XGRAMMAR_WARNED.
* outlines-core 0.2.14, src/json_schema/mod.rs: "only some of the features of JSON schema are
  supported", followed by the list in OUTLINES_SUPPORTED.
* llguidance 1.11.0, docs/json_schema.md: "either produce a grammar conformant to the JSON schema
  semantics (Draft 2020-12), or give an error", so nothing is excused.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

EXPLICIT_UNSUPPORTED = "EXPLICIT_UNSUPPORTED"
DOCUMENTED_NARROWING = "DOCUMENTED_NARROWING"
SILENT_DROP_DOCUMENTED = "SILENT_DROP_DOCUMENTED"
SILENT_BUG_UNEXPECTED = "SILENT_BUG_UNEXPECTED"
COMPILE_TIMEOUT_OR_BLOWUP = "COMPILE_TIMEOUT_OR_BLOWUP"

# What a reader should do about each class: work around it, report it, or know about it.
CATEGORY = {
    EXPLICIT_UNSUPPORTED: "production hazard",
    SILENT_DROP_DOCUMENTED: "production hazard",
    COMPILE_TIMEOUT_OR_BLOWUP: "production hazard",
    SILENT_BUG_UNEXPECTED: "engine bug",
    DOCUMENTED_NARROWING: "safe narrowing",
}

XGRAMMAR_IGNORED = frozenset(
    ["not", "if", "then", "else", "dependentRequired", "dependentSchemas", "uniqueItems", "contains", "minContains", "maxContains"]
)
OUTLINES_SUPPORTED = frozenset(
    ["type", "enum", "const", "properties", "required", "additionalProperties", "minProperties", "maxProperties", "items", "prefixItems", "minItems", "maxItems", "minLength", "maxLength", "pattern", "format", "allOf", "anyOf", "oneOf", "$ref"]
)
STRUCTURAL = frozenset(["$defs", "definitions", "$schema", "$id", "id", "$anchor", "title", "description", "default", "examples"])

# Where subschemas live, needed so that property *names* are never mistaken for keywords.
MAPS = ("properties", "patternProperties", "$defs", "definitions", "dependentSchemas", "dependencies")
LISTS = ("allOf", "anyOf", "oneOf", "prefixItems")
SINGLES = ["items", "additionalItems", "additionalProperties", "unevaluatedProperties", "unevaluatedItems", "propertyNames", "contains", "not", "if", "then", "else"]


def rewrite(schema: Any, edit: Callable[[dict[str, Any]], dict[str, Any]]) -> Any:
    """Apply `edit` to every subschema, children first."""
    if not isinstance(schema, dict):
        return schema
    out = dict(schema)
    for k in MAPS:
        if isinstance(out.get(k), dict):
            out[k] = {name: rewrite(sub, edit) for name, sub in out[k].items()}
    for k in LISTS:
        if isinstance(out.get(k), list):
            out[k] = [rewrite(sub, edit) for sub in out[k]]
    for k in SINGLES:
        if isinstance(out.get(k), list):  # draft-7 tuple form of items
            out[k] = [rewrite(sub, edit) for sub in out[k]]
        elif k in out:
            out[k] = rewrite(out[k], edit)
    return edit(out)


def keywords_used(schema: Any) -> set[str]:
    found: set[str] = set()

    def note(s: dict[str, Any]) -> dict[str, Any]:
        found.update(s)
        return s

    rewrite(schema, note)
    return found - STRUCTURAL


def _loosen_one_of(original: Any, weakened: Any) -> Any:
    """Weakening branches can make them overlap; that is an artefact, so read oneOf as anyOf."""
    if original == weakened or not isinstance(weakened, dict):
        return weakened

    def edit(s: dict[str, Any]) -> dict[str, Any]:
        if "oneOf" not in s:
            return s
        rest = {k: v for k, v in s.items() if k != "oneOf"}
        return {**rest, "allOf": [*rest.get("allOf", []), {"anyOf": s["oneOf"]}]}

    return rewrite(weakened, edit)


def weaken(engine: str, schema: Any, warnings: str) -> tuple[Any, list[str]]:
    """`schema` minus everything `engine` documents or warns that it ignores, and what was removed."""
    dropped: set[str] = set()

    def drop(s: dict[str, Any], keys: Iterable[str]) -> dict[str, Any]:
        gone = set(keys) & set(s)
        dropped.update(gone)
        return {k: v for k, v in s.items() if k not in gone}

    def outlines(s: dict[str, Any]) -> dict[str, Any]:
        return drop(s, set(s) - OUTLINES_SUPPORTED - STRUCTURAL)

    def xgrammar(s: dict[str, Any]) -> dict[str, Any]:
        s = drop(s, XGRAMMAR_IGNORED)
        if "ignoring multipleOf" in warnings:
            s = drop(s, ["multipleOf"])
        if "combined with minLength/maxLength is not supported" in warnings and {"pattern", "format"} & set(s):
            s = drop(s, ["minLength", "maxLength"])
        if "allOf with multiple options is still ongoing" in warnings and len(s.get("allOf", [])) > 1:
            s = drop(s, ["allOf"])
        if "URI should either be" in warnings and str(s.get("$ref", "#"))[:2] not in ("#", "#/"):
            s = drop(s, ["$ref"])
        return s

    if engine == "outlines-core":
        return _loosen_one_of(schema, rewrite(schema, outlines)), sorted(dropped)
    if engine != "xgrammar":
        return schema, []
    weak = rewrite(schema, xgrammar)
    if "falling back to anyOf semantics" in warnings:
        return _loosen_one_of(None, weak), sorted(dropped | {"oneOf"})
    return _loosen_one_of(schema, weak), sorted(dropped)


def remove_keyword(schema: Any, keyword: str) -> Any:
    return rewrite(schema, lambda s: {k: v for k, v in s.items() if k != keyword})
