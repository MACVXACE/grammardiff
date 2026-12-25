"""How well does the static audit predict live behaviour? Writes results/analyzer.json.

Scored on fresh schemas: the fuzz campaign's own schemas were read while the audit was being written.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from run_census import RAW, load
from run_fuzz import campaign

from grammardiff.engines import ENGINE_NAMES
from grammardiff.fuzz import SchemaFuzzer

HELD_OUT, COUNT = 777_000_000, 500

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = """
import { audit } from "%s/docs/analyzer.js";
import { readFileSync } from "node:fs";
const { cases, engines, schemas } = JSON.parse(readFileSync(0));
console.log(JSON.stringify(schemas.map((s) => audit(s, cases, engines).map((r) => r.verdict))));
"""


def main() -> None:
    for e in ENGINE_NAMES:
        campaign(e, COUNT, HELD_OUT, f"holdout.{e}.jsonl")
    rows = {e: load(RAW / f"holdout.{e}.jsonl") for e in ENGINE_NAMES}
    schemas = [SchemaFuzzer(HELD_OUT + i).schema() for i in range(COUNT)]
    cases = json.loads((ROOT / "results/matrix.json").read_text())["cases"]
    payload = json.dumps({"cases": cases, "engines": ENGINE_NAMES, "schemas": schemas})
    cmd = ["node", "--input-type=module", "-e", SCRIPT % ROOT]
    said = json.loads(subprocess.run(cmd, input=payload, capture_output=True, text=True, check=True).stdout)
    with (RAW / "analyzer.jsonl").open("w") as f:
        for i, verdicts in enumerate(said):
            f.write(json.dumps({"i": i, **dict(zip(ENGINE_NAMES, verdicts, strict=True))}) + "\n")
    out: dict[str, Any] = {}
    for k, engine in enumerate(ENGINE_NAMES):
        bad = flagged_bad = good = clean_good = 0
        for r, verdicts in zip(rows[engine], said, strict=True):
            if r["verdict"] == "UNTESTED":
                continue
            loss = any(f["classification"] != "DOCUMENTED_NARROWING" for f in r["findings"])
            flagged = verdicts[k] not in ("NO_KNOWN_ISSUE", "NARROWED")
            if loss or r["verdict"] not in ("SAFE", "SILENT_LOSS"):
                bad, flagged_bad = bad + 1, flagged_bad + flagged
            else:
                good, clean_good = good + 1, clean_good + (not flagged)
        out[engine] = {"live_problem": bad, "flagged": flagged_bad, "live_clean": good, "passed": clean_good}
        out[engine]["recall_pct"] = round(100 * flagged_bad / bad, 1)
        out[engine]["specificity_pct"] = round(100 * clean_good / good, 1)
    (ROOT / "results/analyzer.json").write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps(out))


if __name__ == "__main__":
    main()
