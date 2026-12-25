"""Run action.yml's own shell steps the way a cold runner would.

Usage: run_action.py <python> <workspace> KEY=VALUE...   (inputs, as in `with:`)
The repository is exported with `git archive`, so only tracked files are available, and each step gets
a bare environment: no virtualenv, no project folder, no caches. Exits with the action's exit code.
"""

import io
import os
import platform
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    python, workspace, *pairs = sys.argv[1:]
    action = yaml.safe_load((ROOT / "action.yml").read_text())
    inputs = {k: v.get("default", "") for k, v in action["inputs"].items()}
    inputs |= dict(p.split("=", 1) for p in pairs)
    known = {f"inputs.{k}": v for k, v in inputs.items()} | {"steps.python.outputs.python-path": python}
    with tempfile.TemporaryDirectory() as folder:
        source, temp = Path(folder, "action"), Path(folder, "temp")
        temp.mkdir()
        archive = subprocess.run(["git", "archive", "HEAD"], cwd=ROOT, capture_output=True, check=True).stdout
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(source, filter="data")
        base = {"PATH": "/usr/bin:/bin", "HOME": folder, "TMPDIR": folder}
        base |= {"GITHUB_ACTION_PATH": str(source), "RUNNER_TEMP": str(temp), "RUNNER_OS": platform.system()}
        base["GITHUB_OUTPUT"] = str(temp / "output")
        base |= {k: v for k, v in os.environ.items() if k in ("PIP_CACHE_DIR", "TIKTOKEN_CACHE_DIR")}
        for step in action["runs"]["steps"]:
            if "run" not in step:
                continue
            env = {k: re.sub(r"\$\{\{ *(.*?) *\}\}", lambda m: known[m[1]], v) for k, v in step.get("env", {}).items()}
            shell = ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]]
            code = subprocess.run(shell, cwd=workspace, env=base | env, check=False).returncode
            if code:
                return code
    return 0


if __name__ == "__main__":
    sys.exit(main())
