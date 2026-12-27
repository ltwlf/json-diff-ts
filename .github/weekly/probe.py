"""Consume JSON data only. Never run files from the format repository."""

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

SOURCE = "https://github.com/ltwlf/json-atom-format.git"
CASE = r"[a-z0-9][a-z0-9-]{0,62}"
TASK = rf"repair protocol ([a-f0-9]{{40}}) case ({CASE})"


def fetch(ref):
    with tempfile.TemporaryDirectory() as work:

        def git(*args):
            return subprocess.check_output(
                ["git", "--no-replace-objects", *args], cwd=work, timeout=60
            )

        git("init", "-q")
        git("fetch", "-q", "--depth=1", "--no-tags", SOURCE, ref)
        sha = git("rev-parse", "FETCH_HEAD").decode().strip()
        paths = (
            git("ls-tree", "-z", "--name-only", sha + ":fixtures")
            .decode()
            .split("\0")[:-1]
        )
        cases = {}
        for path in paths:
            if path == "README.md":
                continue
            if not re.fullmatch(CASE + r"\.json", path) or len(cases) >= 200:
                raise ValueError("Unexpected protocol path or count")
            raw = git("show", sha + ":fixtures/" + path)
            if len(raw) > 65536:
                raise ValueError("Oversized fixture")
            f = json.loads(raw)
            if (
                f["name"] != path[:-5]
                or f["level"] not in (1, 2)
                or not {"delta", "source", "target"} <= f.keys()
            ):
                raise ValueError("Malformed protocol fixture")
            cases[f["name"]] = f
        if not cases:
            raise ValueError("Empty fixture set")
        return sha, cases


def main():
    if len(sys.argv) > 1:
        subject = os.environ["SUBJECT"]
        if not subject.startswith("repair protocol "):
            return
        sha, name = re.fullmatch(TASK, subject).groups()
        actual, cases = fetch(sha)
        if actual != sha or name not in cases:
            raise ValueError("Changed fixture set")
        folder = Path(os.environ["RUNNER_TEMP"]) / "weekly-policy"
        (folder / "protocol.json").write_text(json.dumps(cases, allow_nan=False))
        return
    sha, cases = fetch("refs/heads/main")
    runner = (
        ["node", ".github/weekly/conformance.mjs"]
        if Path("package.json").exists()
        else [sys.executable, ".github/weekly/conformance.py"]
    )
    data = json.dumps(cases, allow_nan=False)
    result = subprocess.run(
        runner, input=data, text=True, capture_output=True, check=True, timeout=90
    )
    failed = json.loads(result.stdout)
    if not isinstance(failed, list) or any(x not in cases for x in failed):
        raise ValueError("Unexpected compatibility result")
    # Exercise detection and the strict rejection path on a synthetic mismatch.
    sample = {
        "control": {
            "source": {"x": 1},
            "target": {"x": 2},
            "level": 1,
            "delta": {
                "format": "json-atom",
                "version": 1,
                "operations": [{"op": "replace", "path": "$.x", "value": 2}],
            },
        }
    }
    if json.loads(
        subprocess.check_output(runner, input=json.dumps(sample), text=True, timeout=30)
    ):
        raise ValueError("Invalid protocol control")
    sample["control"]["target"]["x"] = 3
    negative = subprocess.run(
        [*runner, "--require"],
        input=json.dumps(sample),
        capture_output=True,
        text=True,
        timeout=30,
    )
    if negative.returncode != 1 or json.loads(negative.stdout) != ["control"]:
        raise ValueError("Missed synthetic protocol mismatch")
    print("Synthetic mismatch rejected")
    print(f"Protocol {sha}: {len(cases)} cases, {len(failed)} failures")
    if failed:
        print("::warning::Protocol mismatch in " + failed[0])
        with open(os.environ["GITHUB_OUTPUT"], "a") as out:
            print(f"task=repair protocol {sha} case {failed[0]}", file=out)


if __name__ == "__main__":
    main()
