"""Ground truth from `jsonschema`, wrapped so that it abstains wherever the answer is debatable.

See "Oracle rules" in SPEC.md. A verdict of "ambiguous" can never become a finding.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import jsonschema
from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator
from jsonschema.validators import extend, validator_for
from jsonschema_specifications import REGISTRY
from referencing import exceptions as ref_errors
from referencing.jsonschema import DRAFT202012

from .classify import rewrite

# Only these exact strings count as certainly well-formed; every other formatted string abstains.
FORMAT_SAMPLES = {
    "date-time": "2024-01-15T10:30:00Z",
    "date": "2024-01-15",
    "time": "10:30:00Z",
    "duration": "P1D",
    "email": "user@example.com",
    "hostname": "example.com",
    "ipv4": "192.168.0.1",
    "ipv6": "2001:db8:0:0:0:0:0:1",
    "uri": "https://example.com/a",
    "uuid": "123e4567-e89b-12d3-a456-426614174000",
}


class Ambiguous(Exception):
    """The specification, or our reading of it, does not settle this case."""


@dataclass(frozen=True)
class Verdict:
    status: str  # valid | invalid | ambiguous
    keywords: tuple[str, ...] = ()  # leaf keywords violated, when invalid


def search(pattern: str, text: str) -> bool:
    """`re.search`, abstaining where Python and ECMA-262 may disagree."""
    if text.endswith("\n"):
        raise Ambiguous("$ before a trailing newline")
    try:
        ascii_hit = re.search(pattern, text, re.ASCII) is not None
        unicode_hit = re.search(pattern, text) is not None
    except (re.error, RecursionError, OverflowError) as e:
        raise Ambiguous(f"regex {pattern!r}: {e}") from e
    if ascii_hit != unicode_hit:
        raise Ambiguous(f"character classes in {pattern!r}")
    return ascii_hit


def is_number(x: object) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _multiple_of(_v: Any, divisor: Any, instance: Any, _s: Any) -> Iterator[jsonschema.ValidationError]:
    if is_number(instance) and Decimal(repr(instance)) % Decimal(repr(divisor)) != 0:
        yield jsonschema.ValidationError(f"{instance!r} is not a multiple of {divisor!r}")


def _pattern(_v: Any, pattern: str, instance: Any, _s: Any) -> Iterator[jsonschema.ValidationError]:
    if isinstance(instance, str) and not search(pattern, instance):
        yield jsonschema.ValidationError(f"{instance!r} does not match {pattern!r}")


def _pattern_properties(
    v: Any, patterns: dict[str, Any], instance: Any, _s: Any
) -> Iterator[jsonschema.ValidationError]:
    if isinstance(instance, dict):
        for pattern, sub in patterns.items():
            for key, value in instance.items():
                if search(pattern, key):
                    yield from v.descend(value, sub, path=key, schema_path=pattern)


def _format(_v: Any, fmt: Any, instance: Any, _s: Any) -> Iterator[jsonschema.ValidationError]:
    if isinstance(instance, str) and FORMAT_SAMPLES.get(fmt) != instance:
        raise Ambiguous(f"format {fmt!r} on {instance!r}")
    yield from ()


def _ignore(_v: Any, _x: Any, _i: Any, _s: Any) -> Iterator[jsonschema.ValidationError]:
    yield from ()


_COMMON = {"multipleOf": _multiple_of, "pattern": _pattern, "patternProperties": _pattern_properties}


def _leaves(error: jsonschema.ValidationError) -> Iterator[str]:
    if error.context:
        for sub in error.context:
            yield from _leaves(sub)
    yield str(error.validator)


def _spell_out_empty_pattern(schema: dict[str, Any]) -> dict[str, Any]:
    """jsonschema skips an empty patternProperties key when it looks for additional properties."""
    patterns = schema.get("patternProperties")
    if not isinstance(patterns, dict) or "" not in patterns:
        return schema
    return {**schema, "patternProperties": {k or "(?:)": v for k, v in patterns.items()}}


def unresolved_refs(schema: Any) -> set[str]:
    """`$ref`s that do not lead to a schema from the root."""
    refs: set[str] = set()

    def collect(s: dict[str, Any]) -> dict[str, Any]:
        if isinstance(s.get("$ref"), str):
            refs.add(s["$ref"])
        return s

    rewrite(schema, collect)
    draft: Any = validator_for(schema, default=Draft202012Validator)
    root = draft.ID_OF(schema)
    resolver = REGISTRY.with_resource(root or "", DRAFT202012.create_resource(schema)).resolver(root or "")
    missing = set()
    for ref in refs:
        try:
            if not isinstance(resolver.lookup(ref).contents, dict | bool):
                missing.add(ref)
        except (ref_errors.Unresolvable, ValueError, LookupError, TypeError, AttributeError):
            missing.add(ref)
    return missing


class Oracle:
    """Judges JSON values against one schema."""

    def __init__(self, schema: Any) -> None:
        declared: Any = validator_for(schema, default=Draft202012Validator)
        try:
            declared.check_schema(schema)
        except (jsonschema.SchemaError, re.error) as e:
            raise ValueError(f"not a valid JSON Schema: {str(e)[:200]}") from e
        self.draft: str = declared.META_SCHEMA.get("$schema") or declared.META_SCHEMA["$id"]
        drafts = [declared]
        if declared is not Draft202012Validator:
            try:
                Draft202012Validator.check_schema(schema)
                drafts.append(Draft202012Validator)
            except (jsonschema.SchemaError, re.error):
                pass  # written in an older dialect that 2020-12 cannot read
        schema = rewrite(schema, _spell_out_empty_pattern)
        self._core = [self._make(d, schema, _ignore) for d in drafts]
        self._strict = [self._make(d, schema, _format) for d in drafts]

    @staticmethod
    def _make(draft: Any, schema: Any, fmt: Any) -> Validator:
        make: Any = extend
        cls: Any = make(draft, {**_COMMON, "format": fmt})
        made: Validator = cls(schema, registry=REGISTRY)  # this registry never fetches
        return made

    def judge(self, instance: Any) -> Verdict:
        try:
            # Collect every error: stopping at the first could skip a keyword that must abstain.
            errors = [list(v.iter_errors(instance)) for v in self._core]
            if all(errors):
                return Verdict("invalid", tuple(sorted({k for e in errors[0] for k in _leaves(e)})))
            if not any(errors) and not any(list(v.iter_errors(instance)) for v in self._strict):
                return Verdict("valid")
        except (Ambiguous, RecursionError):
            pass
        except Exception as e:  # noqa: BLE001  unresolvable $ref, malformed keyword values, ...
            return Verdict("ambiguous", (type(e).__name__,))
        return Verdict("ambiguous")
