import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft4Validator

from grammardiff import cli as cli_module
from grammardiff import sarif

ROOT = Path(__file__).resolve().parent.parent
LOSSY = {"type": "array", "items": {"type": "integer"}, "uniqueItems": True}
CLEAN = {
    "type": "object", "properties": {"n": {"type": "integer"}},
    "required": ["n"], "additionalProperties": False,
}  # fmt: skip


def cli(*args: str, cwd: Path, stdin: str = "") -> subprocess.CompletedProcess[str]:
    cmd = [sys.executable, "-m", "grammardiff.cli", *args]
    return subprocess.run(cmd, check=False, cwd=cwd, input=stdin, capture_output=True, text=True)


@pytest.fixture
def work(tmp_path: Path) -> Path:
    (tmp_path / "lossy schema.json").write_text(json.dumps(LOSSY))
    (tmp_path / "clean.json").write_text(json.dumps(CLEAN))
    return tmp_path


def test_exit_codes(work: Path) -> None:
    assert cli("check", "clean.json", "--strict", cwd=work).returncode == 0
    assert cli("check", "lossy schema.json", "--target", "xgrammar", cwd=work).returncode == 0
    strict = cli("check", "lossy schema.json", "--target", "xgrammar", "--strict", cwd=work)
    assert strict.returncode == 1 and "uniqueItems" in strict.stdout


@pytest.mark.parametrize(
    "args",
    [["check", "missing.json"], ["check", "clean.json", "--target", "nope"], ["check", "no_such_mod:Model"],
     ["diff", "clean.json", "{not json"], ["check", "bad.json"], ["check", "notschema.json"],
     ["check", "clean.json", "--target", "llguidance", "--sarif", "no/such/folder/x.sarif"]],
)  # fmt: skip
def test_bad_input_is_exit_2(work: Path, args: list[str]) -> None:
    (work / "bad.json").write_text("{")
    (work / "notschema.json").write_text('{"type": "nope"}')
    r = cli(*args, cwd=work)
    assert r.returncode == 2 and r.stderr.startswith("grammardiff: ") and "Traceback" not in r.stderr


def test_hostile_names_cannot_issue_runner_commands(work: Path) -> None:
    """A CI runner obeys output lines that start with `::`, and a pull request chooses its file names."""
    name = "x\n::error::pwned \x1b[31m.json"
    (work / name).write_text(json.dumps({**CLEAN, "\n::error::key": 1, "contains": {}}))
    for r in (cli("check", name, cwd=work), cli("check", name + "\n::error::", cwd=work)):
        assert "pwned" in r.stdout + r.stderr and "\x1b" not in r.stdout + r.stderr
        assert not [x for x in (r.stdout + r.stderr).splitlines() if x.lstrip().startswith("::")]


def test_internal_fault_is_exit_2(work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: Any) -> Any:
        raise KeyError("ours")

    monkeypatch.setattr(cli_module, "run_check", broken)
    monkeypatch.setattr(sys, "argv", ["grammardiff", "check", "clean.json"])
    with pytest.raises(SystemExit) as stop:
        cli_module.main()
    assert stop.value.code == 2


def test_json_is_deterministic_and_sarif_is_valid(work: Path) -> None:
    (work / "refused.json").write_text('{"type":"integer","maximum":9.5}')  # xgrammar stamps the time on this error
    args = ["check", "lossy schema.json", "refused.json", "clean.json", "--json", "--sarif"]
    first, second = (cli(*args, f"{n}.sarif", cwd=work) for n in "ab")
    assert "cpp/json_schema_converter.cc" in first.stdout and not re.search(r"\d\d:\d\d:\d\d", first.stdout)
    assert first.stdout == second.stdout and json.loads(first.stdout)["files"]
    assert (work / "a.sarif").read_bytes() == (work / "b.sarif").read_bytes()
    log = json.loads((work / "a.sarif").read_text())
    official = json.loads((ROOT / "tests/vendor/sarif-schema-2.1.0.json").read_text())
    assert not list(Draft4Validator(official).iter_errors(log))
    assert {r["ruleId"] for r in log["runs"][0]["results"]} >= {"false-accept", "rejected"}
    uri = log["runs"][0]["results"][0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
    assert uri == "lossy%20schema.json"


def test_sarif_covers_every_verdict_and_the_check_has_teeth() -> None:
    official = json.loads((ROOT / "tests/vendor/sarif-schema-2.1.0.json").read_text())
    base: dict[str, Any] = {"engine": "e", "classification": "X", "error": "boom", "findings": []}
    log = sarif.to_sarif([{"uri": "s.json", "engines": [{**base, "verdict": v} for v in ("REJECTED", "CRASH", "TIMEOUT")]}])
    assert not list(Draft4Validator(official).iter_errors(log))
    log["runs"][0]["results"][0]["level"] = "fatal"
    assert list(Draft4Validator(official).iter_errors(log))


def test_diff(work: Path) -> None:
    r = cli("diff", "lossy schema.json", "-", "--target", "xgrammar,llguidance", cwd=work, stdin="[1,1]")
    assert "oracle: invalid uniqueItems" in r.stdout
    assert "REJECTED" in r.stdout and "SILENT_LOSS" in r.stdout
    right = cli("diff", "lossy schema.json", "[1,2]", "--target", "xgrammar", "--strict", cwd=work)
    assert right.returncode == 0 and "AGREES" in right.stdout


def test_pydantic_model(work: Path) -> None:
    (work / "models.py").write_text("from pydantic import BaseModel\nclass M(BaseModel):\n    n: int\n")
    r = cli("check", "models:M", "--target", "llguidance", "--strict", cwd=work)
    assert r.returncode == 0 and "SAFE" in r.stdout, r.stderr


def test_minimize_and_fuzz(work: Path) -> None:
    r = cli("minimize", "lossy schema.json", "[5,1,5]", "--target", "xgrammar", cwd=work)
    assert json.loads(r.stdout)["schema"] == {"uniqueItems": True, "items": {}} or "uniqueItems" in r.stdout
    nothing = cli("minimize", "clean.json", '{"n":1}', "--target", "xgrammar", cwd=work)
    assert nothing.returncode == 2 and "no finding" in nothing.stderr
    f = cli("fuzz", "--count", "40", "--target", "xgrammar", "--strict", cwd=work)
    assert f.returncode == 1 and all(json.loads(x)["schema"] for x in f.stdout.splitlines())


def test_action_never_interpolates_into_a_script() -> None:
    for path in (ROOT / "action.yml", *(ROOT / ".github/workflows").glob("*.yml")):
        block = None
        for line in path.read_text().splitlines():
            indent = len(line) - len(line.lstrip())
            if block is not None and line.strip() and indent <= block:
                block = None
            if re.match(r"\s*(- )?run:", line):
                block = indent
            assert not (block is not None and "${{" in line), f"{path.name}: {line}"
        for ref in re.findall(r"uses:\s*(?!MACVXACE/grammardiff@)\S+@(\S+)", path.read_text()):
            assert re.fullmatch(r"[0-9a-f]{40}", ref), f"{path.name} uses an unpinned action"


def test_readme_example_is_real_output() -> None:
    readme = (ROOT / "README.md").read_text()
    block = readme[readme.index("```console\n") + 11 :]
    command, _, shown = block[: block.index("```")].partition("\n")
    r = cli(*command.removeprefix("$ grammardiff ").split(), cwd=ROOT)
    assert r.stdout == shown and r.returncode == 1
