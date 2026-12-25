"""Run one standalone repro per bug-class root cause, and write UPSTREAM.md (local only, git-ignored).

Only causes with no matching upstream issue or pull request get an entry; the rest are listed by number.

Usage: build_upstream.py <python>
Each script is run by <python>, alone in an empty folder, and its verbatim output is recorded.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
HEAD = '''"""{title}"""
import json
from importlib.metadata import version
import jsonschema
import tiktoken
{imports}

SCHEMA = json.loads({schema!r})
TEXT = {text!r}
enc = tiktoken.get_encoding("cl100k_base")
tokens = enc.encode_ordinary(TEXT)
'''
TAIL = """
valid = jsonschema.validators.validator_for(SCHEMA, jsonschema.Draft202012Validator)(SCHEMA).is_valid(json.loads(TEXT))
print("jsonschema:", "valid" if valid else "invalid")
print("{engine}", version("{engine}") + ":", "accepts" if accepted else "refuses")
"""
DRIVERS = {
    "llguidance": (
        "import llguidance\nimport llguidance.tiktoken",
        """
grammar = llguidance.LLMatcher.grammar_from_json_schema(json.dumps(SCHEMA))
matcher = llguidance.LLMatcher(llguidance.tiktoken.lltokenizer_from_encoding(enc), grammar)
accepted = True
for t in [*tokens, enc.eot_token]:
    mask = matcher.compute_bitmask()
    accepted = accepted and bool(mask[t >> 3] >> (t & 7) & 1) and matcher.consume_token(t)
""",
    ),
    "xgrammar": (
        "import xgrammar",
        """
vocab = [b""] * enc.n_vocab
for piece, i in enc._mergeable_ranks.items():
    vocab[i] = piece
info = xgrammar.TokenizerInfo(vocab, xgrammar.VocabType.RAW, vocab_size=enc.n_vocab, stop_token_ids=[enc.eot_token])
matcher = xgrammar.GrammarMatcher(xgrammar.GrammarCompiler(info).compile_json_schema(json.dumps(SCHEMA)))
mask = xgrammar.allocate_token_bitmask(1, enc.n_vocab)
accepted = True
for t in [*tokens, enc.eot_token]:
    limited = matcher.fill_next_token_bitmask(mask)
    allowed = not limited or bool(int(mask[0, t >> 5]) >> (t & 31) & 1)
    accepted = accepted and allowed and matcher.accept_token(t)
""",
    ),
    "outlines-core": (
        "import outlines_core\nfrom outlines_core.json_schema import build_regex_from_schema",
        """
vocab = outlines_core.Vocabulary(enc.eot_token, {p: [i] for p, i in enc._mergeable_ranks.items()})
index = outlines_core.Index(build_regex_from_schema(json.dumps(SCHEMA)), vocab)
state = index.get_initial_state()
for t in tokens:
    state = None if state is None else index.get_next_state(state, t)
accepted = state is not None and index.is_final_state(state)
""",
    ),
}


def script(f: dict[str, Any]) -> str:
    imports, body = DRIVERS[f["engine"]]
    head = HEAD.format(title=f["title"], imports=imports, schema=json.dumps(f["schema"]), text=f["witness"])
    return head + body + TAIL.format(engine=f["engine"])


def run(f: dict[str, Any], python: str) -> tuple[str, bool]:
    with tempfile.TemporaryDirectory() as folder:
        Path(folder, "repro.py").write_text(script(f))
        done = subprocess.run([python, "repro.py"], check=False, cwd=folder, capture_output=True, text=True)
    want = ("invalid", "accepts") if f["kind"] == "false_accept" else ("valid", "refuses")
    lines = [x for x in done.stdout.splitlines() if x]
    good = len(lines) == 2 and lines[0].split()[-1] == want[0] and lines[1].split()[-1] == want[1]
    return done.stdout + (done.stderr[-600:] if not good else ""), good


def main() -> None:
    python = sys.argv[1]
    found = json.loads((ROOT / "results/findings.json").read_text())
    with ThreadPoolExecutor(3) as pool:
        results = list(pool.map(lambda f: run(f, python), found))
    rows = [(f, output, good) for f, (output, good) in zip(found, results, strict=True)]
    out = ["# UPSTREAM", "", "Local only. Nothing here has been filed. Issue lookups were done on 2026-12-25.", ""]
    for f, output, good in rows:
        if not f["upstream"]:
            status = f"{f['count']} minimized findings. Reproduced: {'yes' if good else 'NO'}."
            out += [f"## {f['engine']}: {f['title']}", "", f"No matching issue found. {status}", ""]
            out += ["```python", script(f).rstrip(), "```", "", "```text", output.rstrip(), "```", ""]
    out += ["## Already reported", "", "Each was reproduced the same way and needs no new issue.", ""]
    out += [f"- {f['engine']}: {f['title']} ({f['upstream']}){'' if good else ' NOT REPRODUCED'}"
            for f, _, good in rows if f["upstream"]] + [""]  # fmt: skip
    (ROOT / "UPSTREAM.md").write_text("\n".join(out))
    failed = [f["key"] for f, _, good in rows if not good]
    print(len(found), "repros,", len(failed), "failed", failed)
    sys.exit(bool(failed))


if __name__ == "__main__":
    main()
