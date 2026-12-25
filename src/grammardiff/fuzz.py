"""Seeded random schemas aimed at keyword interactions, where compilers tend to lose constraints."""

from __future__ import annotations

import random
from typing import Any

PATTERNS = ["^[a-z]+$", "^[0-9]{2,4}$", "^(foo|bar)$", "^a", "b$", "x", "^[^\"]{1,3}$", "^\\w+$", "^$"]
NAMES = ["a", "b", "id", "kind", 'q"q', "\u00e9", "x y"]


class SchemaFuzzer:
    """Small schemas: two or three interacting constraints beat one large schema for finding bugs."""

    def __init__(self, seed: int) -> None:
        self.rng = random.Random(seed)

    def schema(self) -> dict[str, Any]:
        s = self._any(0)
        if self.rng.random() < 0.15:
            s = {"$defs": {"T": s}, "$ref": "#/$defs/T"}
            if self.rng.random() < 0.5:
                s |= self._numeric()
        return s

    def _maybe(self, p: float) -> bool:
        return self.rng.random() < p

    def _any(self, depth: int) -> dict[str, Any]:
        makers = [self._string, self._numeric, self._numeric, self._enum]
        if depth < 3:
            makers += [lambda: self._object(depth), lambda: self._object(depth), lambda: self._array(depth)]
            makers += [lambda: self._combine(depth)]
        return self.rng.choice(makers)()

    def _string(self) -> dict[str, Any]:
        s: dict[str, Any] = {"type": "string"}
        if self._maybe(0.5):
            s["minLength"] = self.rng.randint(0, 3)
        if self._maybe(0.5):
            s["maxLength"] = s.get("minLength", 0) + self.rng.randint(0, 4)
        if self._maybe(0.4):
            s["pattern"] = self.rng.choice(PATTERNS)
        elif self._maybe(0.15):
            s["format"] = self.rng.choice(["date", "ipv4", "uuid", "email"])
        return s

    def _numeric(self) -> dict[str, Any]:
        kind = self.rng.choice(["integer", "integer", "number"])
        s: dict[str, Any] = {"type": kind}
        lo = self.rng.choice([-1000, -10, -1, 0, 1, 7, 99, 0.5, -2.5])
        if self._maybe(0.6):
            s[self.rng.choice(["minimum", "exclusiveMinimum"])] = lo
        if self._maybe(0.6):
            s[self.rng.choice(["maximum", "exclusiveMaximum"])] = lo + self.rng.choice([3, 10, 101, 2.5])
        if self._maybe(0.3):
            s["multipleOf"] = self.rng.choice([2, 3, 5, 10] if kind == "integer" else [0.5, 0.25, 0.1, 2])
        return s

    def _enum(self) -> dict[str, Any]:
        pool: list[Any] = ["a", "ab", "", 0, 1, False, True, None, 1.5, 'q"q', "\u00e9", [1], {"a": 1}]
        s: dict[str, Any] = {"enum": self.rng.sample(pool, self.rng.randint(1, 4))}
        if self._maybe(0.3):
            s["type"] = self.rng.choice(["string", "integer", "boolean"])
        if self._maybe(0.2):
            return {"const": s["enum"][0]}
        return s

    def _object(self, depth: int) -> dict[str, Any]:
        names = self.rng.sample(NAMES, self.rng.randint(0, 3))
        s: dict[str, Any] = {"type": "object", "properties": {n: self._any(depth + 1) for n in names}}
        if self._maybe(0.7):
            s["required"] = self.rng.sample(names, self.rng.randint(0, len(names)))
        if self._maybe(0.1):
            s.setdefault("required", []).append("undeclared")
        r = self.rng.random()
        if r < 0.5:
            s["additionalProperties"] = False
        elif r < 0.7:
            s["additionalProperties"] = self._any(depth + 1)
        if self._maybe(0.15):
            s["patternProperties"] = {"^p_": self._any(depth + 1)}
        if self._maybe(0.15):
            s["minProperties"] = self.rng.randint(1, 2)
        if self._maybe(0.15):
            s["maxProperties"] = self.rng.randint(1, 3)
        if self._maybe(0.1) and len(names) > 1:
            s["dependentRequired"] = {names[0]: [names[1]]}
        if self._maybe(0.1):
            s["propertyNames"] = {"maxLength": 3}
        return s

    def _array(self, depth: int) -> dict[str, Any]:
        s: dict[str, Any] = {"type": "array", "items": self._any(depth + 1)}
        if self._maybe(0.25):
            s["prefixItems"] = [self._any(depth + 1) for _ in range(self.rng.randint(1, 2))]
            if self._maybe(0.4):
                s["items"] = False
        if self._maybe(0.4):
            s["minItems"] = self.rng.randint(0, 2)
        if self._maybe(0.4):
            s["maxItems"] = s.get("minItems", 0) + self.rng.randint(0, 3)
        if self._maybe(0.15):
            s["uniqueItems"] = True
        if self._maybe(0.1):
            s["contains"] = self._any(depth + 1)
        return s

    def _combine(self, depth: int) -> dict[str, Any]:
        key = self.rng.choice(["allOf", "anyOf", "oneOf"])
        s: dict[str, Any] = {key: [self._any(depth + 1) for _ in range(self.rng.randint(1, 3))]}
        if self._maybe(0.3):
            s |= self._object(depth + 1) if self._maybe(0.5) else self._numeric()
        if self._maybe(0.1):
            s["not"] = self._enum()
        return s
