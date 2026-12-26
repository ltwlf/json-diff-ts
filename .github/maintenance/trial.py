"""Run candidate code only inside disposable, offline containers on hosted runners."""

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

LOCK = "package-lock.json"
NODE = "node:22-trixie-slim@sha256:45721e27b64d8e502e2f73c1662ecc4ec1e21da6c750402cbff7b508b4e42298"
PYTHON = "python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2"


def suite(py):
    if py:
        return (
            "ruff check src && mypy src && python -m build --no-isolation && "
            "pytest tests -q --cov=json_atom --cov-fail-under=90"
        )
    return (
        "npm run build && npm run lint && npm run typecheck && "
        "npm test -- --runInBand && node scripts/check-interop.mjs"
    )


def image(root, py):
    setup = (
        "RUN pip install --only-binary=:all: pip==25.3 && pip install --only-binary=:all: --group dev build hatchling"
        if py
        else "RUN npm ci --ignore-scripts --no-audit --no-fund && apt-get update && "
        "apt-get install -y --no-install-recommends python3"
    )
    recipe = f"FROM {PYTHON if py else NODE}\nWORKDIR /app\nCOPY . .\n{setup}\n"
    return subprocess.check_output(
        ["docker", "build", "-q", "-f", "-", str(root)], input=recipe, text=True, timeout=360
    ).strip()


def run(image_id, overlay, command):
    # No host writes, environment forwarding, network, Docker socket or Git metadata.
    args = [
        "docker",
        "run",
        "--rm",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user=10001:10001",
        "--pids-limit=256",
        "--memory=4g",
        "--cpus=2",
        "--tmpfs=/tmp:exec,size=2g,mode=1777",
        "-v",
        f"{overlay}:/changes:ro",
        "-e",
        "HOME=/tmp",
        "-e",
        "PYTHONDONTWRITEBYTECODE=1",
        "-e",
        "JSON_ATOM_PYTHON=python3",
        "-e",
        "JSON_ATOM_PY_SOURCE=/app/interop/src",
        image_id,
        "sh",
        "-ec",
        "mkdir /tmp/work; cd /tmp/work; cp -R /app/. .; cp -R /changes/. .; " + command,
    ]
    # Avoid runner workflow commands from test output.
    return subprocess.run(args, timeout=240, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT).returncode


def prepare(root, py, files, defect):
    for path in subprocess.check_output(["git", "ls-files", "-z"], text=True).split("\0"):
        if not path or path.startswith(".") or Path(path).is_symlink():
            continue
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, root / path)
    if not py:
        shutil.copytree(".interop/python/src", root / "interop/src")
    if files:
        for path, content in files.items():
            (root / path).write_text(content)
    if defect:
        path, old, new = defect
        (root / path).write_text((root / path).read_text().replace(old, new, 1))


def check(files, test, py, defect=None):
    with tempfile.TemporaryDirectory() as work:
        root, overlay = Path(work) / "base", Path(work) / "changes"
        root.mkdir()
        overlay.mkdir()
        prepare(root, py, {} if test else files, defect)
        tag = image(root, py)
        if test:
            (overlay / "tests").mkdir()
            (overlay / test).write_text(files[test])
            focus = f"pytest -q {test}" if py else f"npm test -- --runInBand --runTestsByPath {test}"
            if run(tag, overlay, focus) != 1:
                return False
            for path, content in files.items():
                if path != test:
                    (overlay / path).parent.mkdir(parents=True, exist_ok=True)
                    (overlay / path).write_text(content)
            if run(tag, overlay, focus) != 0:
                return False
        return run(tag, overlay, suite(py)) == 0


def versions(value):
    if not re.fullmatch(r"\d{1,6}\.\d{1,6}(?:\.\d{1,6})?", value, re.ASCII):
        raise ValueError("stable releases only")
    return tuple(map(int, value.split("."))) + (0,) * (2 - value.count("."))


def isolate(name, old, new, py):
    """Update a single, already declared development tool. Never install from PR data."""
    if not re.fullmatch(r"(?:@[a-z0-9-]+/)?[a-z0-9.-]+", name) or name.startswith(("-", ".")):
        return {}
    if not (versions(old) < versions(new) and versions(old)[0] == versions(new)[0]):
        return {}
    if py:
        import tomllib

        source = Path("pyproject.toml").read_text()
        dev = tomllib.loads(source)["dependency-groups"]["dev"]
        matches = [
            spec
            for spec in dev
            if isinstance(spec, str)
            and spec.startswith(f"{name}>=")
            and re.fullmatch(r"\d{1,6}\.\d{1,6}(?:\.\d{1,6})?", spec.split(">=")[1], re.ASCII)
            and versions(spec.split(">=")[1]) == versions(old)
        ]
        if len(matches) != 1:
            return {}
        spec = matches[0]
        if source.count(f'"{spec}"') != 1:
            return {}
        return {"pyproject.toml": source.replace(f'"{spec}"', f'"{name}>={new}"')}
    package = json.loads(Path("package.json").read_text())
    lock = json.loads(Path(LOCK).read_text())
    entry = "node_modules/" + name
    if name not in package["devDependencies"] or lock["packages"].get(entry, {}).get("version") != old:
        return {}
    with tempfile.TemporaryDirectory() as folder:
        Path(folder).chmod(0o755)
        for path in ("package.json", LOCK):
            shutil.copyfile(path, Path(folder) / path)
        command = [
            "docker",
            "run",
            "--rm",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--user=10001:10001",
            "-e",
            "HOME=/scratch",
            "-v",
            f"{folder}:/input:ro",
            "-w",
            "/scratch",
            "--tmpfs=/scratch:exec,size=512m,uid=10001,gid=10001,mode=0700",
            NODE,
            "sh",
            "-ec",
            "cp /input/* .; npm install --ignore-scripts --no-audit --no-fund "
            '--package-lock-only --save-dev "$1" >/dev/null; cat package-lock.json',
            "npm",
            f"{name}@{new}",
        ]
        result = json.loads(subprocess.check_output(command, timeout=120))
    packages = result["packages"]
    if packages[entry]["version"] != new:
        return {}
    # Preserve the declared range. npm ci must independently accept the resulting lock.
    target = packages[entry]
    if not target.get("integrity", "").startswith("sha512-") or not target.get("resolved", "").startswith(
        "https://registry.npmjs.org/"
    ):
        return {}
    # Ignore incidental resolver churn outside the single verified package.
    lock["packages"][entry] = target
    return {LOCK: json.dumps(lock, ensure_ascii=False, indent=2) + "\n"}
