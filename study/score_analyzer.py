"""How well does the static audit predict live behaviour? Writes results/analyzer.json.

Compares the browser analyzer with the live fuzzing results, on schemas neither was tuned on.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from run_census import RAW, SEED, load

from grammardiff.engines import ENGINE_NAMES
from grammardiff.fuzz import SchemaFuzzer

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = """
import { audit } from "%s/docs/analyzer.js";
import { readFileSync } from "node:fs";
const { cases, engines, schemas } = JSON.parse(readFileSync(0));
console.log(JSON.stringify(schemas.map((s) => audit(s, cases, engines).map((r) => r.verdict))));
"""


def main() -> None:
    rows = {e: load(RAW / f"fuzz.{e}.jsonl") for e in ENGINE_NAMES}
    schemas = [SchemaFuzzer(SEED + r["i"]).schema() for r in rows[ENGINE_NAMES[0]]]
    cases = json.loads((ROOT / "results/matrix.json").read_text())["cases"]
    payload = json.dumps({"cases": cases, "engines": ENGINE_NAMES, "schemas": schemas})
    cmd = ["node", "--input-type=module", "-e", SCRIPT % ROOT]
    said = json.loads(subprocess.run(cmd, input=payload, capture_output=True, text=True, check=True).stdout)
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
