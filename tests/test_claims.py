"""Every number in the README and on the page must come from results/*.json."""

import json
import re
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
ENGINES = ("llguidance", "xgrammar", "outlines-core")


def load(name: str) -> Any:
    return json.loads((ROOT / f"results/{name}.json").read_text())


def seconds(ms: float) -> str:
    return "over 10 s" if ms >= 10000 else f"{ms / 1000:.1f} s" if ms >= 1000 else f"{ms:.1f} ms"


def readme_table() -> list[str]:
    census, bench = load("census"), load("benchmarks")
    c = [census["engines"][e]["census"] for e in ENGINES]
    b = [bench["engines"][e] for e in ENGINES]
    bug, drop, narrow = "SILENT_BUG_UNEXPECTED", "SILENT_DROP_DOCUMENTED", "DOCUMENTED_NARROWING"

    def share(kind: str, cls: str) -> list[str]:
        return [f"{x[kind]['by_class_pct'].get(cls, 0.0)}%" for x in c]

    def verdict(name: str) -> list[str]:
        return [str(x["verdicts"].get(name, 0)) for x in c]

    rows = [
        ("Compiled", [f"{x['compiled_pct']}%" for x in c]),
        ("Refused with an error", verdict("REJECTED")),
        ("Hit the 10 s or 1.5 GB limit", verdict("TIMEOUT")),
        ("Crashed", verdict("CRASH")),
        ("Accepts invalid JSON, undocumented", share("false_accept", bug)),
        ("Accepts invalid JSON, documented", share("false_accept", drop)),
        ("Refuses valid JSON, undocumented", share("false_reject", bug)),
        ("Refuses valid JSON, documented", share("false_reject", narrow)),
        ("Median compile", [seconds(x["p50_ms"]) for x in b]),
        ("99th percentile compile", [seconds(x["p99_ms"]) for x in b]),
    ]
    return [f"| {label} | {' | '.join(values)} |" for label, values in rows]


def test_readme_table_matches_results() -> None:
    lines = (ROOT / "README.md").read_text().splitlines()
    missing = [row for row in readme_table() if row not in lines]
    assert not missing, "\n".join(missing)


def test_readme_prose_numbers() -> None:
    text = (ROOT / "README.md").read_text()
    census, matrix, analyzer = load("census"), load("matrix"), load("analyzer")
    allowed = {f"{census['engines'][ENGINES[0]]['census']['schemas']:,}", str(len(matrix["cases"]))}
    allowed.add(str(len(json.loads((ROOT / "tests/calibration.json").read_text()))))
    allowed |= {f"{analyzer[e][k]}%" for e in ENGINES for k in ("recall_pct", "specificity_pct")}
    allowed |= {f"{sum(census['engines'][e][s]['witnesses'] for e in ENGINES for s in ('census', 'fuzz')):,}"}
    prose = re.sub(r"```.*?```|`[^`]*`|\(http[^)]*\)|^\|.*$", "", text, flags=re.DOTALL | re.MULTILINE)
    numbers = re.findall(r"(?<![\w.#-])\d[\d,]*(?:\.\d+)*%?(?![\w-])", prose)
    fixed = {"0", "1", "2", "2.1.0", "2020", "10", "1.5", "2026", "3.11"}  # exit codes, versions, limits
    fixed |= set(matrix["versions"].values())
    unknown = [n for n in numbers if n.rstrip(",") not in allowed | fixed]
    assert not unknown, unknown


def test_page_data_is_the_published_results() -> None:
    text = (ROOT / "docs/data.js").read_text()
    data = json.loads(text[text.index("export default ") + 15 :].rstrip().rstrip(";"))
    for name in ("census", "benchmarks", "findings", "presets", "analyzer"):
        assert data[name] == load(name), name
    live = load("matrix")
    assert data["matrix"]["versions"] == live["versions"]
    for page, full in zip(data["matrix"]["cases"], live["cases"], strict=True):
        assert page["schema"] == full["schema"]
        assert {e: c["verdict"] for e, c in page["engines"].items()} == {
            e: c["verdict"] for e, c in full["engines"].items()
        }


def test_page_text_has_no_typed_in_results() -> None:
    for name in ("index.html", "app.js"):
        assert not re.findall(r"\d+(?:\.\d+)?%(?!\))", re.sub(r"\$\{[^}]*\}", "", (ROOT / "docs" / name).read_text()))


def test_nothing_is_left_unattributed() -> None:
    findings = load("findings")
    assert findings and not [f["key"] for f in findings if "unattributed" in f["key"]]


def test_every_bug_claim_was_confirmed_independently() -> None:
    assert all(r["claims"] and r["claims"] == r["confirmed"] for r in load("reverify").values())
