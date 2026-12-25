"""Delta debugging over a (schema, witness) pair.

A candidate is kept only if it is strictly smaller and the *same* finding still reproduces live:
same engine, same kind, same classification, and for false accepts no violated keyword that the
original did not have. To stop the search sliding from one bug onto another it also pins a cause:
a keyword whose removal makes the engine answer correctly must stay in the schema and stay causal.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from dataclasses import dataclass, replace
from typing import Any

from .check import Finding, accepted, explain_accept, explain_rejects, refused
from .classify import LISTS, MAPS, SINGLES, keywords_used, remove_keyword
from .engines import dumps
from .oracle import Oracle, unresolved_refs
from .pool import Worker
from .witness import resolve

CONTAINERS = frozenset({*MAPS, *LISTS, *SINGLES, "$ref"})


@dataclass(frozen=True)
class Minimal:
    schema: Any
    witness: str
    finding: Finding
    cause: str | None  # removing this keyword makes the engine answer correctly
    tests: int
    complete: bool  # False if the time budget ran out before a fixpoint


def is_cause(worker: Worker, schema: Any, value: Any, kind: str, keyword: str) -> bool:
    """Does removing `keyword` make the engine give the right answer for `value`?"""
    without = remove_keyword(schema, keyword)
    if without == schema:
        return False
    try:
        still = Oracle(without).judge(value).status
    except ValueError:
        return False
    if still != ("invalid" if kind == "false_accept" else "valid"):
        return False
    run = worker.run(dumps(without), [dumps(value)])
    if run.status != "ok":
        return False
    row = run.witnesses[0]
    return refused(row) if kind == "false_accept" else accepted(row)


def find_cause(worker: Worker, schema: Any, value: Any, kind: str) -> str | None:
    """Try leaf keywords first: removing a container "fixes" whatever is broken inside it."""
    for k in sorted(keywords_used(schema), key=lambda k: (k in CONTAINERS, k)):
        if is_cause(worker, schema, value, kind, k):
            return k
    return None


def reproduce(
    worker: Worker, schema: Any, value: Any, like: Finding, cause: str | None = None
) -> Finding | None:
    """Re-run from scratch; return the finding if it is the same one as `like`."""
    try:
        verdict = Oracle(schema).judge(value)
    except ValueError:
        return None
    text = dumps(value)
    if like.kind == "false_accept":
        if verdict.status != "invalid" or not set(verdict.keywords) <= set(like.keywords):
            return None
        run = worker.run(dumps(schema), [text])
        if run.status != "ok" or not accepted(run.witnesses[0]):
            return None
        cls, why = explain_accept(worker.engine, schema, text, run.warnings)
    else:
        if verdict.status != "valid":
            return None
        run = worker.run(dumps(schema), [text])
        if run.status != "ok" or not refused(run.witnesses[0]):
            return None
        [(cls, why)] = explain_rejects(worker, dumps(schema), [text])
    if cls != like.classification:
        return None
    if cause and not is_cause(worker, schema, value, like.kind, cause):
        return None
    return Finding(worker.engine, like.kind, cls, why, text, verdict.keywords)


def _shrink(node: Any) -> Iterator[Any]:
    """Smaller variants of a JSON value, largest cuts first."""
    if isinstance(node, dict):
        keys = list(node)
        yield from _drop_chunks(keys, lambda kept: {k: node[k] for k in kept})
        for k in keys:
            if isinstance(node[k], (dict, list)) and node[k]:
                yield {**node, k: {}}
                yield {**node, k: True}
            yield from ({**node, k: x} for x in _shrink(node[k]))
            if isinstance(node[k], dict):
                yield node[k]
            if isinstance(node[k], list):
                yield from node[k]
    elif isinstance(node, list):
        yield from _drop_chunks(node, list)
        for i, x in enumerate(node):
            yield from ([*node[:i], y, *node[i + 1 :]] for y in _shrink(x))
    elif isinstance(node, str) and node:
        yield from ("", node[: len(node) // 2], node[len(node) // 2 :], node[1:], node[:-1])
    elif isinstance(node, (int, float)) and not isinstance(node, bool):
        yield from (x for x in (0, 1, int(node), int(node) // 2) if x != node)


def _drop_chunks(items: list[Any], build: Any) -> Iterator[Any]:
    size = len(items)
    while size:
        for i in range(0, len(items), size):
            yield build(items[:i] + items[i + size :])
        size //= 2


def _descend(schema: Any, value: Any) -> Iterator[tuple[Any, Any]]:
    """Replace the pair by one child schema and the matching child of the witness."""
    if not isinstance(schema, dict):
        return
    if "$ref" in schema:
        inlined = resolve(schema, schema)
        if isinstance(inlined, dict):
            yield {k: v for k, v in inlined.items() if k not in ("$defs", "definitions")}, value
        yield inlined, value
    shared = {k: schema[k] for k in ("$schema", "$defs", "definitions") if k in schema}
    children: list[tuple[Any, Any]] = []
    if isinstance(value, dict):
        children += [(s, value[k]) for k, s in (schema.get("properties") or {}).items() if k in value]
        children += [(schema.get("additionalProperties"), v) for v in value.values()]
        children += [(s, v) for s in (schema.get("patternProperties") or {}).values() for v in value.values()]
    if isinstance(value, list):
        items = schema.get("items")
        children += [(items, v) for v in value]
        children += list(zip(schema.get("prefixItems") or [], value, strict=False))
        children += list(zip(items, value, strict=False)) if isinstance(items, list) else []
    for sub, v in children:
        if isinstance(sub, dict):
            yield {**shared, **sub}, v


def _size(schema: Any, value: Any) -> int:
    return len(dumps(schema)) + len(dumps(value))


def minimize(
    worker: Worker, schema: Any, finding: Finding, budget_s: float = 60.0, fast: Worker | None = None
) -> Minimal | None:
    """Shrink to a local minimum. None if the finding does not reproduce in the first place.

    `fast` is an optional byte-vocabulary worker to search with. Its answer is only used if the
    result also reproduces on `worker`; otherwise the search is repeated there.
    """
    if fast is not None:
        quick = _search(fast, schema, finding, budget_s)
        if quick:
            hit = reproduce(worker, quick.schema, json.loads(quick.witness), finding, quick.cause)
            if hit:
                return replace(quick, finding=hit, tests=quick.tests + 1)
    return _search(worker, schema, finding, budget_s)


def _search(worker: Worker, schema: Any, finding: Finding, budget_s: float) -> Minimal | None:
    value = json.loads(finding.witness)
    best = reproduce(worker, schema, value, finding)
    if best is None:
        return None
    cause = find_cause(worker, schema, value, finding.kind)
    dangling = unresolved_refs(schema)
    deadline, tests, seen = time.monotonic() + budget_s, 1, {(dumps(schema), dumps(value))}
    progress = True
    while progress:
        progress = False
        candidates = (
            pair
            for source in (
                _descend(schema, value),
                ((s, value) for s in _shrink(schema)),
                ((schema, v) for v in _shrink(value)),
            )
            for pair in source
        )
        for s, v in candidates:
            key = (dumps(s), dumps(v))
            if not isinstance(s, (dict, bool)) or key in seen or _size(s, v) >= _size(schema, value):
                continue
            seen.add(key)
            if not unresolved_refs(s) <= dangling:
                continue  # never invent a broken reference
            if time.monotonic() > deadline:
                return Minimal(schema, dumps(value), best, cause, tests, False)
            tests += 1
            hit = reproduce(worker, s, v, best, cause)
            if hit:
                schema, value, best, progress = s, v, hit, True
                break
    return Minimal(schema, dumps(value), best, cause, tests, True)
