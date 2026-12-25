"""The driver must agree 100% with jsonschema on trivial schemas before any finding is believable."""

import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from grammardiff.engines import ENGINE_NAMES, dumps
from grammardiff.pool import Worker

CASES: list[dict[str, Any]] = json.loads((Path(__file__).parent / "calibration.json").read_text())


def test_suite_is_well_formed() -> None:
    assert len(CASES) == 50 == len({c["id"] for c in CASES})
    for c in CASES:
        Draft202012Validator.check_schema(c["schema"])
        oracle = Draft202012Validator(c["schema"])
        assert c["valid"] and c["invalid"]
        assert all(oracle.is_valid(w) for w in c["valid"]), c["id"]
        assert not any(oracle.is_valid(w) for w in c["invalid"]), c["id"]


@pytest.mark.parametrize("engine", ENGINE_NAMES)
def test_engine_agrees_with_oracle(engine: str) -> None:
    problems = []
    with Worker(engine) as worker:
        for c in CASES:
            texts = [dumps(w) for w in c["valid"] + c["invalid"]]
            run = worker.run(dumps(c["schema"]), texts)
            if run.status != "ok":
                problems.append((c["id"], run.status, run.error))
                continue
            for i, (text, row) in enumerate(zip(texts, run.witnesses, strict=True)):
                want = i < len(c["valid"])
                for mode in ("bpe", "bytes"):
                    if row[mode]["accepted"] != want or row[mode]["mask_leak"]:
                        problems.append((c["id"], mode, text, f"want {want}", row[mode]))
    assert not problems, "\n".join(map(str, problems))


def test_known_defect_outlines_root_number() -> None:
    """Not a calibration failure: outlines-core 0.2.14 drops these transitions (upstream #310).

    The engine's own regex matches the text, and a 256-entry byte vocabulary (no BPE at all)
    still refuses it, so the fault is in Index construction and not in this driver.
    """
    import re

    import outlines_core

    regex = outlines_core.json_schema.build_regex_from_schema('{"type":"number"}')
    vocab = outlines_core.Vocabulary(256, {bytes([b]): [b] for b in range(256)})
    guide = outlines_core.Guide(outlines_core.Index(regex, vocab))
    assert re.fullmatch(regex, "1.5")
    assert not guide.accepts_tokens(list(b"1.5"))
