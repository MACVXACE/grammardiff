"""Re-derive every published number from the raw records, sharing no code with aggregate.py.

Standard library only, so it can be read and run on its own. Exits 1 on any mismatch.
"""

import json
import sys
from pathlib import Path
from typing import Any

RESULTS = Path(__file__).resolve().parent.parent / "results"
ENGINES = ["llguidance", "xgrammar", "outlines-core"]
problems: list[str] = []
checked = 0


def same(where: str, published: Any, derived: Any) -> None:
    global checked
    checked += 1
    if published != derived:
        problems.append(f"{where}: published {published!r}, derived {derived!r}")


def raw(name: str) -> list[dict[str, Any]]:
    with open(RESULTS / "raw" / name) as f:
        return [json.loads(line) for line in f]


def tally(items: Any) -> dict[Any, int]:
    out: dict[Any, int] = {}
    for x in items:
        out[x] = out.get(x, 0) + 1
    return out


def percent(a: int, b: int) -> float:
    return round(a / b * 100, 2) if b else 0.0


def group_of(name: str) -> str:
    first, _, rest = name.partition("/")
    return f"bench/{rest.split('/')[0]}" if first == "bench" else first


def count(x: Any) -> int:
    return x if isinstance(x, int) else len(x)


def verify_summary(where: str, pub: dict[str, Any], rows: list[dict[str, Any]]) -> None:
    same(f"{where}.schemas", pub["schemas"], len(rows))
    same(f"{where}.verdicts", pub["verdicts"], tally(r["verdict"] for r in rows))
    ok = len([1 for r in rows if r["status"] == "ok"])
    same(f"{where}.compiled", pub["compiled"], ok)
    same(f"{where}.compiled_pct", pub["compiled_pct"], percent(ok, len(rows)))
    total = 0
    for kind, field in (("false_accept", "invalid_tested"), ("false_reject", "valid_tested")):
        tested = wrong = schemas = 0
        affected = 0
        classes: dict[str, int] = {}
        for r in rows:
            mine = [f for f in r["findings"] if f["kind"] == kind]
            tested += r[field]
            wrong += len(mine)
            if r[field] > 0:
                schemas += 1
                affected += bool(mine)
                for c in {f["classification"] for f in mine}:
                    classes[c] = classes.get(c, 0) + 1
        total += tested
        p, at = pub[kind], f"{where}.{kind}"
        same(f"{at}.schemas_tested", p["schemas_tested"], schemas)
        same(f"{at}.schemas_affected", p["schemas_affected"], affected)
        same(f"{at}.schemas_affected_pct", p["schemas_affected_pct"], percent(affected, schemas))
        same(f"{at}.by_class", p["by_class"], classes)
        same(f"{at}.by_class_pct", p["by_class_pct"], {c: percent(n, schemas) for c, n in classes.items()})
        same(f"{at}.witnesses_tested", p["witnesses_tested"], tested)
        same(f"{at}.witnesses_wrong", p["witnesses_wrong"], wrong)
    same(f"{where}.witnesses", pub["witnesses"], total)
    for key in ("tokenization_dependent", "mask_leaks", "spelling_only", "undecided"):
        same(f"{where}.{key}", pub[key], sum(count(r[key]) for r in rows))


def verify_census() -> None:
    pub = json.loads((RESULTS / "census.json").read_text())
    ids = [m["id"] for m in json.loads((RESULTS / "corpus_manifest.json").read_text())]
    same("corpus ids unique", len(ids), len(set(ids)))
    same("corpus", pub["corpus"], tally(map(group_of, ids)))
    for e in ENGINES:
        rows = raw(f"census.{e}.jsonl")
        same(f"{e} covers corpus", sorted(r["id"] for r in rows), sorted(ids))
        p = pub["engines"][e]["census"]
        verify_summary(f"{e}.census", p, rows)
        verify_summary(f"{e}.fuzz", pub["engines"][e]["fuzz"], raw(f"fuzz.{e}.jsonl"))
        words: dict[str, dict[str, int]] = {}
        groups: dict[str, dict[str, int]] = {}
        for r in rows:
            g = groups.setdefault(group_of(r["id"]), {"schemas": 0, "compiled": 0, "false_accept": 0})
            g["schemas"] += 1
            g["compiled"] += r["status"] == "ok"
            g["false_accept"] += any(f["kind"] == "false_accept" for f in r["findings"])
            for k, c in {(f["keywords"][0], f["classification"]) for f in r["findings"] if len(f["keywords"]) == 1}:
                words.setdefault(k, {})[c] = words.get(k, {}).get(c, 0) + 1
        same(f"{e}.false_accept_keywords", p["false_accept_keywords"], words)
        same(f"{e}.by_source", p["by_source"], groups)


def verify_benchmarks() -> None:
    pub = json.loads((RESULTS / "benchmarks.json").read_text())
    limit = pub["timeout_ms"]
    for e in ENGINES:
        steps = raw(f"cliffs.{e}.jsonl")
        for row in pub["cliffs"]:
            mine = [r for r in steps if r["family"] == row["family"]]
            good = [r for r in mine if r["status"] == "ok"]
            top = max(good, key=lambda r: r["size"]) if good else None
            stops = [r["status"] for r in mine if r["status"] != "ok"]
            want = {"compiled_size": top and top["size"], "ms": top and round(top["ms"], 1)}
            same(f"{e}.cliffs.{row['family']}", row["engines"][e], {**want, "stopped_by": stops[0] if stops else None})
    for e in ENGINES:
        rows, p = raw(f"bench.{e}.jsonl"), pub["engines"][e]
        times, stopped, again, still = [], 0, 0, 0
        for r in rows:
            bad = r["status"] in ("timeout", "oom") or (r["status"] == "ok" and r["ms"] > limit)
            if r["set"] == "recheck":
                again, still = again + 1, still + bad
            elif bad or r["status"] == "ok":
                times.append(float(limit) if bad else r["ms"])
                stopped += bad
        times.sort()

        def at(num: int, den: int, xs: list[float] = times) -> float:
            return round(xs[-(-num * len(xs) // den) - 1], 2)

        same(f"{e}.timed", p["timed"], len(times))
        for name, num in (("p50_ms", 50), ("p95_ms", 95), ("p99_ms", 99), ("max_ms", 100)):
            same(f"{e}.{name}", p[name], at(num, 100))
        slow = len([t for t in times if t > 1000])
        same(f"{e}.over_1s", p["over_1s"], slow)
        same(f"{e}.over_1s_pct", p["over_1s_pct"], percent(slow, len(times)))
        same(f"{e}.hit_limit", p["hit_limit"], stopped)
        same(f"{e}.rechecked_alone", p["rechecked_alone"], again)
        same(f"{e}.hit_limit_again", p["hit_limit_again"], still)
        same(f"{e}.curve_ms", p["curve_ms"], [at(q, 20) for q in range(1, 21)])


def verify_findings() -> None:
    pub = json.loads((RESULTS / "findings.json").read_text())
    for e in ENGINES:
        rows = [r for r in raw(f"minimal.{e}.jsonl") if r["reproduced"]]
        mine = [f for f in pub if f["engine"] == e]
        same(f"{e} findings total", sum(f["count"] for f in mine), len(rows))
        pairs = {(json.dumps(r["schema"], sort_keys=True), r["witness"], r["kind"]) for r in rows}
        for f in mine:
            key = (json.dumps(f["schema"], sort_keys=True), f["witness"], f["kind"])
            same(f"{f['key']} has a raw record", key in pairs, True)


def verify_reverify() -> None:
    """Every bug-class finding must have been re-checked, and none may be left unconfirmed."""
    pub = json.loads((RESULTS / "reverify.json").read_text())
    for e in ENGINES:
        rows = raw(f"reverify.{e}.jsonl")
        want = [(f"minimal/{n}", r["kind"]) for n, r in enumerate(raw(f"minimal.{e}.jsonl")) if r["reproduced"]]
        for name, label in ((f"fuzz.{e}.jsonl", "fuzz/{i}"), (f"census.{e}.jsonl", "{id}")):
            for r in raw(name):
                bugs = [f for f in r["findings"] if f["classification"] == "SILENT_BUG_UNEXPECTED"]
                want += [(label.format(**r), f["kind"]) for f in bugs]
        same(f"{e} re-checked claims", tally((r["id"], r["kind"]) for r in rows), tally(want))
        same(f"{e}.reverify", pub[e], {"claims": len(rows), "confirmed": len([r for r in rows if r["confirmed"]])})
        same(f"{e} unconfirmed", [r["id"] for r in rows if not r["confirmed"]], [])


def verify_analyzer() -> None:
    pub = json.loads((RESULTS / "analyzer.json").read_text())
    said = raw("analyzer.jsonl")
    for e in ENGINES:
        seen = {"live_problem": 0, "flagged": 0, "live_clean": 0, "passed": 0}
        rows = raw(f"holdout.{e}.jsonl")
        same(f"{e} held-out order", [r["i"] for r in rows], [r["i"] for r in said])
        for live, page in zip(rows, said, strict=True):
            quiet = page[e] in ("NO_KNOWN_ISSUE", "NARROWED")
            hurt = [f for f in live["findings"] if f["classification"] != "DOCUMENTED_NARROWING"]
            if live["verdict"] == "UNTESTED":
                continue
            if hurt or live["verdict"] in ("REJECTED", "CRASH", "TIMEOUT"):
                seen["live_problem"] += 1
                seen["flagged"] += not quiet
            else:
                seen["live_clean"] += 1
                seen["passed"] += quiet
        recall = round(100 * seen["flagged"] / seen["live_problem"], 1)
        passed = round(100 * seen["passed"] / seen["live_clean"], 1)
        same(f"{e}.analyzer", pub[e], {**seen, "recall_pct": recall, "specificity_pct": passed})


if __name__ == "__main__":
    verify_census()
    verify_benchmarks()
    verify_findings()
    verify_reverify()
    verify_analyzer()
    print(f"{checked} values checked, {len(problems)} mismatches")
    print("\n".join(problems[:50]))
    sys.exit(bool(problems))
