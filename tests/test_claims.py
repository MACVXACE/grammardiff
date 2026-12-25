"""Every number in the README and on the page must come from results/*.json."""

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from grammardiff import __version__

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


@pytest.mark.parametrize("name", ["README.md", "CHANGELOG.md"])
def test_prose_numbers(name: str) -> None:
    text = (ROOT / name).read_text()
    census, matrix, analyzer = load("census"), load("matrix"), load("analyzer")
    allowed = {f"{census['engines'][ENGINES[0]]['census']['schemas']:,}", str(len(matrix["cases"]))}
    allowed.add(str(len(json.loads((ROOT / "tests/calibration.json").read_text()))))
    allowed |= {f"{analyzer[e][k]}%" for e in ENGINES for k in ("recall_pct", "specificity_pct")}
    allowed |= {f"{sum(census['engines'][e][s]['witnesses'] for e in ENGINES for s in ('census', 'fuzz')):,}"}
    findings, claims = load("findings"), load("reverify")
    allowed.add(f"{sum(c['claims'] for c in claims.values()):,}")
    allowed.add(f"{sum(f['count'] for f in findings):,}")
    allowed |= {str(len(findings)), str(sum(bool(f["upstream"]) for f in findings))}
    allowed.add(f"{census['engines'][ENGINES[0]]['fuzz']['schemas']:,}")
    refusals = [f for f in findings if f["engine"] == "outlines-core" and f["kind"] == "false_reject"]
    allowed |= {str(sum(f["count"] for f in refusals)), str(max(f["count"] for f in refusals))}
    allowed.add(f"{census['engines']['outlines-core']['census']['false_reject']['by_class_pct']['SILENT_BUG_UNEXPECTED']}%")
    checked = subprocess.run([sys.executable, ROOT / "study/verify_results.py"], check=True, capture_output=True, text=True)
    allowed.add(checked.stdout.split()[0])
    prose = re.sub(r"```.*?```|`[^`]*`|\(http[^)]*\)|^\|.*$", "", text, flags=re.DOTALL | re.MULTILINE)
    numbers = re.findall(r"(?<![\w.#-])\d[\d,]*(?:\.\d+)*%?(?![\w-])", prose)
    fixed = {"0", "1", "2", "2.1.0", "2020", "10", "1.5", "2026", "3.11", __version__}  # exit codes, versions, limits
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


def test_one_version_everywhere() -> None:
    assert f'version = "{__version__}"' in (ROOT / "pyproject.toml").read_text()
    assert yaml.safe_load((ROOT / "CITATION.cff").read_text())["version"] == __version__
    assert f"## {__version__} (" in (ROOT / "CHANGELOG.md").read_text()
    assert f"grammardiff {__version__}." in (ROOT / "docs/index.html").read_text()
    assert f"grammardiff@v{__version__}'" in (ROOT / "README.md").read_text()
