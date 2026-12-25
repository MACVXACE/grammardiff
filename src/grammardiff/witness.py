"""Schema-guided witness generation.

Generators only *propose* values. The oracle alone decides whether a proposal is valid, invalid or
ambiguous, so a mistake here costs coverage but can never create a false finding.
"""

from __future__ import annotations

import copy
import itertools
import json
import math
import random
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from .engines import dumps
from .oracle import FORMAT_SAMPLES, Oracle, is_number

MAX_REPEAT = 60  # do not build strings or arrays longer than this
MAX_TEXT = 1500  # skip witnesses whose JSON is longer than this
SEARCH_BUDGET = 4000  # prefix checks per key-order search, a count so results are deterministic
STRINGS = ["a", "", "ab c", 'q"q', "back\\slash", "line\nbreak", "h\u00e9", "\U0001f60a", "0"]
SCALARS: list[Any] = [None, True, False, 0, 1, -1, 2.5, "", "x", [], {}]


@dataclass(frozen=True)
class Witness:
    text: str
    valid: bool
    keywords: tuple[str, ...] = ()


def resolve(schema: Any, root: Any) -> Any:
    """Follow local JSON Pointer `$ref`s; anything else resolves to the permissive schema."""
    for _ in range(20):
        if not (isinstance(schema, dict) and isinstance(schema.get("$ref"), str)):
            return schema
        ref: str = schema["$ref"]
        node: Any = root
        if not ref.startswith("#"):
            return {}
        for part in ref[1:].split("/")[1:]:
            part = part.replace("~1", "/").replace("~0", "~")
            if isinstance(node, dict) and part in node:
                node = node[part]
            elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
                node = node[int(part)]
            else:
                return {}
        rest = {k: v for k, v in schema.items() if k != "$ref"}
        schema = {**node, **rest} if rest and isinstance(node, dict) else node
    return {}


def _sample_regex(pattern: str, rng: random.Random) -> str:
    """A string that probably matches `pattern`; the oracle checks."""
    import re._constants as c
    import re._parser as p

    def pick(items: Any) -> str:
        op, arg = rng.choice(list(items))
        if op is c.LITERAL:
            return chr(arg)
        if op is c.RANGE:
            return chr(rng.randint(arg[0], min(arg[1], arg[0] + 60)))
        if op is c.CATEGORY:
            return {c.CATEGORY_DIGIT: "7", c.CATEGORY_SPACE: " ", c.CATEGORY_WORD: "w"}.get(arg, "-")
        return "z"

    def walk(tree: Any) -> str:
        out = ""
        for op, arg in tree:
            if op is c.LITERAL:
                out += chr(arg)
            elif op is c.ANY or op is c.NOT_LITERAL:
                out += "z"
            elif op is c.IN:
                out += pick(arg)
            elif op in (c.MAX_REPEAT, c.MIN_REPEAT, c.POSSESSIVE_REPEAT):
                lo, hi, sub = arg
                out += "".join(walk(sub) for _ in range(rng.randint(lo, min(int(hi), lo + 3))))
            elif op is c.SUBPATTERN:
                out += walk(arg[-1])
            elif op is c.BRANCH:
                out += walk(rng.choice(arg[1]))
        return out

    try:
        return walk(p.parse(pattern))[:MAX_REPEAT]
    except (re.error, RecursionError, OverflowError, ValueError):
        return "a"


class Generator:
    def __init__(self, root: Any, rng: random.Random) -> None:
        self.root, self.rng = root, rng

    def value(self, schema: Any, depth: int = 0, full: bool = False) -> Any:
        """Propose an instance. `full` asks for every optional property."""
        rng = self.rng
        s = resolve(schema, self.root)
        if not isinstance(s, dict):
            return rng.choice(SCALARS)
        if "const" in s:
            return copy.deepcopy(s["const"])
        if isinstance(s.get("enum"), list) and s["enum"]:
            return copy.deepcopy(rng.choice(s["enum"]))
        for key in ("allOf", "anyOf", "oneOf"):
            subs = s.get(key)
            if isinstance(subs, list) and subs:
                rest = {k: v for k, v in s.items() if k != key}
                chosen = subs if key == "allOf" else [rng.choice(subs)]
                return self.value(self._merge([rest, *(resolve(c, self.root) for c in chosen)]), depth, full)
        kind = s.get("type")
        if isinstance(kind, list):
            kind = rng.choice(kind) if kind else None
        if kind is None:
            kind = self._infer(s)
        match kind:
            case "object":
                return self._object(s, depth, full)
            case "array":
                return self._array(s, depth, full)
            case "string":
                return self._string(s)
            case "integer" | "number":
                return self._number(s, kind)
            case "boolean":
                return rng.random() < 0.5
            case "null":
                return None
        return rng.choice(SCALARS)

    @staticmethod
    def _infer(s: dict[str, Any]) -> str | None:
        for kind, keys in (
            ("object", ("properties", "required", "additionalProperties", "patternProperties")),
            ("array", ("items", "prefixItems", "minItems", "maxItems", "uniqueItems", "contains")),
            ("string", ("pattern", "minLength", "maxLength", "format")),
            ("number", ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf")),
        ):
            if any(k in s for k in keys):
                return kind
        return None

    @staticmethod
    def _merge(parts: list[Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for p in parts:
            if not isinstance(p, dict):
                continue
            for k, v in p.items():
                if k == "properties" and isinstance(out.get(k), dict) and isinstance(v, dict):
                    out[k] = {**out[k], **v}
                elif k == "required" and isinstance(out.get(k), list) and isinstance(v, list):
                    out[k] = [*out[k], *(x for x in v if x not in out[k])]
                else:
                    out[k] = v
        return out

    def _object(self, s: dict[str, Any], depth: int, full: bool) -> dict[str, Any]:
        props = s["properties"] if isinstance(s.get("properties"), dict) else {}
        required = [r for r in s.get("required", []) if isinstance(r, str)] if isinstance(
            s.get("required"), list
        ) else []
        out: dict[str, Any] = {}
        for k, sub in props.items():
            optional = depth < 4 and sub is not False and (full or self.rng.random() < 0.3)
            if depth < 12 and (k in required or optional):
                out[k] = self.value(sub, depth + 1, full and depth < 2)
        extra = s.get("additionalProperties", True)
        for k in required:
            if k not in out and depth < 12:
                out[k] = self.value(extra, depth + 1)
        for pattern, sub in (s.get("patternProperties") or {}).items():
            if self.rng.random() < 0.5 and depth < 4:
                out.setdefault(_sample_regex(pattern, self.rng), self.value(sub, depth + 1))
        want = s.get("minProperties", 0)
        if extra is not False:
            want = max(want, len(out) + (isinstance(extra, dict) and self.rng.random() < 0.5))
            for i in itertools.count():
                if len(out) >= min(want, MAX_REPEAT) or depth >= 12:
                    break
                out.setdefault(f"k{i}", self.value(extra, depth + 1))
        return out

    def _array(self, s: dict[str, Any], depth: int, full: bool) -> list[Any]:
        items = s.get("items", True)
        prefix = s.get("prefixItems") or (items if isinstance(items, list) else [])
        rest = s.get("additionalItems", True) if isinstance(items, list) else items
        lo = s.get("minItems", 0)
        hi = s.get("maxItems", lo + 3)
        n = int(max(lo, min(hi, self.rng.choice([lo, lo + 1, len(prefix), hi]))))
        if depth >= 6 or rest is False:
            n = int(max(lo, min(n, len(prefix))))
        out = [
            self.value(prefix[i] if i < len(prefix) else rest, depth + 1, full)
            for i in range(min(n, MAX_REPEAT))
        ]
        if "contains" in s:
            out += [self.value(s["contains"], depth + 1) for _ in range(min(s.get("minContains", 1), 5))]
        return out

    def _string(self, s: dict[str, Any]) -> str:
        if s.get("format") in FORMAT_SAMPLES:
            return FORMAT_SAMPLES[s["format"]]
        if isinstance(s.get("pattern"), str):
            return _sample_regex(s["pattern"], self.rng)
        lo, hi = int(s.get("minLength", 0)), int(s.get("maxLength", MAX_REPEAT))
        text = self.rng.choice(STRINGS)
        return (text + "a" * max(0, min(lo, MAX_REPEAT) - len(text)))[: max(hi, 0)]

    def _number(self, s: dict[str, Any], kind: str) -> Any:
        lo = s.get("minimum", s.get("exclusiveMinimum"))
        hi = s.get("maximum", s.get("exclusiveMaximum"))
        lo, hi = (lo if is_number(lo) else None), (hi if is_number(hi) else None)
        m = s.get("multipleOf")
        step = m if is_number(m) and m else 1
        if kind == "integer":  # the integers nearest a fractional bound
            lo, hi = (None if lo is None else math.ceil(lo)), (None if hi is None else math.floor(hi))
        near = [x for x in (lo, hi) if x is not None]
        options: list[Any] = [n + d for n in near for d in (0, 1, -1)] or [0, 1, -1, 7, -12, 1000]
        if kind == "number" and not is_number(m):
            options += [n + 0.5 for n in near] or [0.5, -2.25, 10.75]
        if is_number(m):
            base = int(near[0] // step) if near else 0
            options = [round((base + d) * step, 10) for d in (0, 1, 2, 3, -1)]
        x = self.rng.choice(options)
        return int(x) if kind == "integer" and float(x).is_integer() else x


def mutations(schema: Any, value: Any, root: Any, depth: int = 0) -> Iterator[Any]:
    """Targeted edits of `value`, each aimed at breaking one keyword of `schema`."""
    s = resolve(schema, root)
    if not isinstance(s, dict) or depth > 6:
        return
    for key in ("allOf", "anyOf", "oneOf"):
        for sub in s.get(key) or []:
            yield from mutations(sub, value, root, depth + 1)
    for key in ("if", "then", "else"):
        if key in s:
            yield from mutations(s[key], value, root, depth + 1)
    if "not" in s:
        yield Generator(root, random.Random(0)).value(s["not"])
    if "enum" in s or "const" in s:
        listed = s["enum"] if isinstance(s.get("enum"), list) else [s.get("const")]
        coerced: list[Any] = [0, 1, False, True, None, "zz"]
        coerced += [str(x) for x in listed[:3]] + [x[:-1] for x in listed[:3] if isinstance(x, str) and x]
        yield from coerced
    if isinstance(value, str):
        n = s.get("minLength")
        if isinstance(n, int) and 0 < n <= MAX_REPEAT:
            yield value[: n - 1]
        n = s.get("maxLength")
        if isinstance(n, int) and n <= 300:
            yield value + "a" * (n + 1 - len(value))
        if "pattern" in s:
            yield from ("", value + "!", "!" + value, value[:-1])
        if "type" in s:
            yield 7
    if is_number(value):
        for key, d in (("minimum", -1), ("maximum", 1), ("exclusiveMinimum", 0), ("exclusiveMaximum", 0)):
            if is_number(s.get(key)):
                yield s[key] + d
                yield math.ceil(s[key]) if "max" in key.lower() else math.floor(s[key])
                yield s[key] + (1000 if "max" in key.lower() else -1000)
        if is_number(s.get("multipleOf")):
            yield from (value + 1, value + s["multipleOf"] / 2)
        if "type" in s:
            yield from (str(value), value + 0.5)
    if isinstance(value, list):
        if s.get("uniqueItems") is True and value:
            yield [*value, copy.deepcopy(value[0])]
        if s.get("minItems"):
            yield value[: s["minItems"] - 1]
        n = s.get("maxItems")
        if isinstance(n, int) and n <= MAX_REPEAT and value:
            yield value + [copy.deepcopy(value[-1]) for _ in range(n + 1 - len(value))]
        if "contains" in s:
            yield from ([], value[:1])
        items = s.get("items", True)
        prefix = s.get("prefixItems") or (items if isinstance(items, list) else [])
        if prefix:
            yield [*value, "zz"]
        for i, x in enumerate(value[:4]):
            sub = prefix[i] if i < len(prefix) else (True if isinstance(items, list) else items)
            for new in mutations(sub, x, root, depth + 1):
                yield [*value[:i], new, *value[i + 1 :]]
    if isinstance(value, dict):
        for k in list(value):
            yield {a: b for a, b in value.items() if a != k}
        if "maxProperties" in s:
            yield {**value, **{f"m{i}": 1 for i in range(min(s["maxProperties"] + 1, 20))}}
        if "propertyNames" in s:
            yield {**value, "zz_very_long_name!": 1}
        yield {**value, "zz": 1}
        props = s.get("properties") or {}
        for k, x in value.items():
            subs = [props[k]] if k in props else []
            subs += [p for r, p in (s.get("patternProperties") or {}).items() if _hit(r, k)]
            for sub in subs or [s.get("additionalProperties", True)]:
                for new in mutations(sub, x, root, depth + 1):
                    yield {**value, k: new}
    others: tuple[Any, ...] = (None, "zz", {})
    yield from (x for x in others if type(x) is not type(value))


def stretches(schema: Any, value: Any, root: Any, depth: int = 0) -> Iterator[tuple[str, Any]]:
    """Edits of a valid `value` that often stay valid but that engines tend to refuse, with a label."""
    s = resolve(schema, root)
    if not isinstance(s, dict) or depth > 6:
        return
    for key in ("allOf", "anyOf", "oneOf"):
        for sub in s.get(key) or []:
            yield from stretches(sub, value, root, depth + 1)
    if isinstance(value, str) and not {"enum", "const", "format"} & set(s):
        if "pattern" in s:
            yield "context", f"z{value}z"
        else:
            yield from (("escape", ch + value[1:]) for ch in ('"', "\n", "\\"))
    if is_number(value):
        for key in ("minimum", "maximum", "multipleOf"):
            if is_number(s.get(key)):
                yield "bound", s[key]
    if "type" not in s:
        others: tuple[Any, ...] = (7, "zz", [])
        yield from (("type", x) for x in others if type(x) is not type(value))
    if isinstance(value, list):
        yield from (("short", value[:n]) for n in range(min(len(value), 2)))
        items = s.get("items", True)
        prefix = s.get("prefixItems") or (items if isinstance(items, list) else [])
        for i, x in enumerate(value[:4]):
            sub = prefix[i] if i < len(prefix) else (True if isinstance(items, list) else items)
            for label, new in stretches(sub, x, root, depth + 1):
                yield label, [*value[:i], new, *value[i + 1 :]]
    if isinstance(value, dict):
        yield "extra", {**value, "zz": 1}
        yield from (("omit", {a: b for a, b in value.items() if a != k}) for k in value)
        props = s.get("properties") or {}
        for k, x in value.items():
            for label, new in stretches(props.get(k, s.get("additionalProperties", True)), x, root, depth + 1):
                yield label, {**value, k: new}


def _hit(pattern: str, key: str) -> bool:
    try:
        return re.search(pattern, key) is not None
    except re.error:
        return False


def _finite(value: Any) -> bool:
    try:
        json.dumps(value, allow_nan=False)
        return True
    except ValueError:
        return False


def generate(schema: Any, oracle: Oracle, seed: int, n_valid: int = 12, n_invalid: int = 12) -> list[Witness]:
    """Oracle-certified witnesses, deterministic for a given (schema, seed)."""
    rng = random.Random(f"{seed}:{dumps(schema)}")
    gen = Generator(schema, rng)
    valid: dict[str, Any] = {}
    invalid: dict[str, Witness] = {}

    def consider(value: Any) -> None:
        if not _finite(value):
            return
        text = dumps(value)
        if len(text) > MAX_TEXT or text in valid or text in invalid or _has_surrogate(text):
            return
        verdict = oracle.judge(value)
        if verdict.status == "valid" and len(valid) < n_valid:
            valid[text] = value
        elif verdict.status == "invalid":
            invalid[text] = Witness(text, False, verdict.keywords)

    def propose(target: int) -> None:
        for i in range(n_valid * 5):
            if len(valid) >= target:
                break
            try:
                consider(gen.value(schema, full=i % 4 == 0))
            except (RecursionError, OverflowError, TypeError, AttributeError, KeyError):
                continue  # odd schema shapes; a lost proposal is harmless

    propose((n_valid + 1) // 2)
    labelled: dict[str, list[Any]] = {}
    for value in list(valid.values())[:3]:
        try:
            for label, new in itertools.islice(stretches(schema, value, schema), 200):
                labelled.setdefault(label, []).append(new)
        except (RecursionError, OverflowError, TypeError, AttributeError, KeyError):
            continue
    tiers: Iterator[tuple[Any, ...]] = itertools.zip_longest(*labelled.values(), fillvalue=...)
    for tier in itertools.islice(tiers, 20):
        for new in tier:
            if new is not ...:
                consider(new)
    propose(n_valid)
    for value in [*list(valid.values())[:4], *SCALARS]:
        try:
            for mutant in itertools.islice(mutations(schema, value, schema), 100):
                if len(invalid) >= n_invalid * 8:
                    break  # a count, not a clock, so results do not depend on machine speed
                consider(mutant)
        except (RecursionError, OverflowError, TypeError, AttributeError, KeyError):
            continue
    # Prefer variety: round-robin over the sets of violated keywords, fewest keywords first.
    groups: dict[tuple[str, ...], list[Witness]] = {}
    for w in invalid.values():
        groups.setdefault(w.keywords, []).append(w)
    ordered = sorted(groups.values(), key=lambda g: (len(g[0].keywords), g[0].keywords))
    picked = [w for row in itertools.zip_longest(*ordered) for w in row if w is not None][:n_invalid]
    return [Witness(t, True) for t in valid] + picked


def _has_surrogate(text: str) -> bool:
    return any(0xD800 <= ord(ch) <= 0xDFFF for ch in text)


def plain(v: Any) -> Any:
    """`v` with integral floats written as integers; the same JSON value."""
    if isinstance(v, dict):
        return {k: plain(x) for k, x in v.items()}
    if isinstance(v, list):
        return [plain(x) for x in v]
    return int(v) if isinstance(v, float) and v.is_integer() else v


def same_order_spellings(value: Any) -> list[str]:
    """What standard serializers emit for `value`: compact or spaced, raw or escaped non-ASCII."""
    texts = [dumps(value), json.dumps(value, ensure_ascii=False), dumps(plain(value)), json.dumps(plain(value))]
    return list(dict.fromkeys(texts))


class Undecided(Exception):
    """The search budget ran out before the question was settled."""


def reachable(
    value: Any,
    start: Any,
    advance: Callable[[Any, str], Any | None],
    at_end: Callable[[Any], bool],
    any_order: bool = True,
) -> str | None:
    """A text for `value` that the engine accepts, over *every* key order, or None if there is none.

    `advance(state, text)` returns the state after `text`, or None if the engine refuses it. The
    search is depth-first over key orders and abandons a branch as soon as its prefix is refused. The
    original order is explored first, so the result is reordered only when it has to be. This is
    exhaustive; a fixed cap on permutations would misreport property-order limits as bugs.
    """
    for text in same_order_spellings(value):
        state = advance(start, text)
        if state is not None and at_end(state):
            return text
    if not any_order:
        return None
    left = SEARCH_BUDGET
    Path = tuple[Any, str]  # engine state, text so far

    def step(at: Path, text: str) -> Path | None:
        nonlocal left
        left -= 1
        if left < 0:
            raise Undecided
        state = advance(at[0], text)
        return None if state is None else (state, at[1] + text)

    def members(at: Path, rest: dict[str, Any], sep: str) -> Iterator[Path]:
        if not rest and (end := step(at, "}")):
            yield end
        for k, v in rest.items():
            if head := step(at, f"{sep}{dumps(k)}:"):
                others = {a: b for a, b in rest.items() if a != k}
                for longer in extend(head, v):
                    yield from members(longer, others, ",")

    def items(at: Path, rest: list[Any], sep: str) -> Iterator[Path]:
        if not rest:
            if end := step(at, "]"):
                yield end
        elif head := step(at, sep) if sep else at:
            for longer in extend(head, rest[0]):
                yield from items(longer, rest[1:], ",")

    def extend(at: Path, v: Any) -> Iterator[Path]:
        if isinstance(v, (dict, list)):
            if head := step(at, "{" if isinstance(v, dict) else "["):
                yield from members(head, v, "") if isinstance(v, dict) else items(head, v, "")
        else:
            yield from (end for t in same_order_spellings(v) if (end := step(at, t)))

    return next((text for state, text in extend((start, ""), value) if at_end(state)), None)
