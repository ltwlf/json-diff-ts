"""Exercise the local agent commit in a disposable offline test container."""

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path, PurePosixPath

NODE = "node:22-trixie-slim@sha256:45721e27b64d8e502e2f73c1662ecc4ec1e21da6c750402cbff7b508b4e42298"
PYTHON = "python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2"
SUITES = {
    "python": (
        PYTHON,
        "pip install --only-binary=:all: pip==25.3 && pip install --only-binary=:all: --group dev",
        "ruff check src && mypy src && pytest tests -q",
    ),
    "npm": (
        NODE,
        "npm ci --ignore-scripts --no-audit --no-fund",
        "npm run build && npm run lint && npm run typecheck && npm test -- --runInBand",
    ),
    "voice": (
        NODE,
        "npm install -g pnpm@9.15.0 && pnpm install --frozen-lockfile --ignore-scripts",
        "pnpm -r run build && pnpm -r run typecheck && pnpm -r run test && pnpm -r run lint && pnpm -r run format:check",
    ),
    "ui": (
        NODE,
        "apt-get update && apt-get install -y --no-install-recommends git && npm install -g pnpm@10.23.0 && pnpm install --frozen-lockfile --ignore-scripts",
        "git init -q && git add . && node scripts/check-sensitive-terms.mjs --staged && pnpm test && pnpm pack:check",
    ),
    "stdlib": (
        PYTHON,
        "pip install polib==1.2.0",
        "python -m unittest discover -s tests -p 'test_*.py'",
    ),
}


def git(*args):
    return subprocess.check_output(
        ["git", "--no-replace-objects", "-c", "core.fsmonitor=false", *args], timeout=45
    )


def matches(name, pattern):
    parts = re.escape(pattern).replace(r"\*\*/", "(?:[^/]+/)*").replace(r"\*", "[^/]*")
    return re.fullmatch(parts, name) is not None


def test_path(name, suite):
    pattern = {
        "python": r"tests/test_[^/]+\.py",
        "stdlib": r"tests/test_[^/]+\.py",
        "npm": r"tests/[^/]+\.(?:test|spec)\.ts",
        "voice": r"packages/react/(core|utils)/[^/]+\.(?:test|spec)\.tsx?",
        "ui": r"packages/web-voice/src/__tests__/[^/]+\.test\.tsx?",
    }[suite]
    return re.fullmatch(pattern, name) is not None


def changes(base, head, patterns, suite="npm"):
    files = {}
    raw = git(
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "--name-status",
        "-z",
        base,
        head,
    )
    it = iter(raw.decode().split("\0")[:-1])
    for status in it:
        name = next(it)
        if (
            status not in ("A", "M")
            or not re.fullmatch(r"[a-zA-Z0-9._/-]+", name)
            or ".." in PurePosixPath(name).parts
            or name.startswith("/")
            or not any(matches(name, pattern) for pattern in patterns)
        ):
            raise ValueError("Unexpected patch path or status")
        mode = git("ls-tree", head, "--", name).split()[0]
        if mode not in (b"100644", b"100755") or mode != (
            git("ls-tree", base, "--", name).split()[0] if status == "M" else b"100644"
        ):
            raise ValueError("Only ordinary files are accepted")
        content = git("show", f"{head}:{name}")
        if len(content) > 512000 or b"\0" in content or len(files) >= 6:
            raise ValueError("Oversized or binary change")
        if name.startswith(".changeset/") and (
            status != "A"
            or not re.fullmatch(
                rb'---\n"@lykomi/web-voice": patch\n---\n\n[^\n]{10,250}\n?', content
            )
        ):
            raise ValueError("Expected a new web-voice patch changeset")
        files[name] = (content, mode == b"100755")
    if not any(test_path(p, suite) for p in files):
        raise ValueError("A regression test must accompany a change")
    return files


def verify(base, files, suite):
    image, setup, command = SUITES[suite]
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)
        folder.chmod(0o755)
        overlay = folder / "candidate"
        overlay.mkdir()
        for name, (content, executable) in files.items():
            dest = overlay / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)
            dest.chmod(0o755 if executable else 0o644)
        if os.environ.get("SUBJECT", "").startswith("repair protocol "):
            data = Path(__file__).with_name("protocol.json").read_bytes()
            (overlay / "protocol.json").write_bytes(data)
            command += " && node .github/weekly/conformance.mjs --require < /candidate/protocol.json"
        # Only the trusted revision is available while fetching dependencies.
        recipe = f"FROM {image}\nWORKDIR /app\nCOPY . .\nRUN {setup}\n"
        source = folder / "base"
        source.mkdir()
        with subprocess.Popen(
            ["git", "--no-replace-objects", "archive", base]
            + (["scripts/untranslated.py"] if suite == "stdlib" else []),
            stdout=subprocess.PIPE,
        ) as archive:
            subprocess.run(
                ["tar", "-xf", "-", "-C", str(source)], stdin=archive.stdout, check=True
            )
            if archive.wait() != 0:
                raise RuntimeError("Cannot export trusted base")
        # Application image filters may omit workspace test packages.
        (source / ".dockerignore").write_text(".git\n.env*\n**/.env*\n")
        tag = subprocess.check_output(
            ["docker", "build", "-q", "-f", "-", str(source)],
            input=recipe,
            text=True,
            timeout=420,
        ).strip()
        subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--network=none",
                "--read-only",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges",
                "--user=10001:10001",
                "--pids-limit=512",
                "--memory=6g",
                "--cpus=3",
                "--tmpfs=/tmp:exec,size=4g,mode=1777",
                "-e",
                "HOME=/tmp",
                "-e",
                "CI=true",
                "-v",
                f"{overlay}:/candidate:ro",
                tag,
                "sh",
                "-ec",
                "mkdir /tmp/work && cd /tmp/work && cp -R /app/. . && cp -R /candidate/. . && "
                + command,
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
            timeout=600,
        )


def bind_bundle(root, base, head):
    if git("show", "-s", "--format=%P", head).decode().strip() != base:
        raise ValueError("Expected one commit directly on the trusted base")
    bundles = list(root.glob("aw-*.bundle"))
    patches = list(root.glob("aw-*.patch"))
    if len(bundles) != 1 or patches != [bundles[0].with_suffix(".patch")]:
        raise ValueError("Expected one matching Git bundle and policy patch")
    for artifact in [*bundles, *patches]:
        if (
            artifact.is_symlink()
            or not artifact.is_file()
            or artifact.stat().st_uid != os.getuid()
            or artifact.stat().st_mode & 0o022
        ):
            raise ValueError("Unexpected artifact type or ownership")
    refs = git("bundle", "list-heads", str(bundles[0])).decode().splitlines()
    if len(refs) != 1 or refs[0].split()[0] != head:
        raise ValueError("Proposed commit differs from tested checkout")
    # gh-aw writes a companion format-patch for file policy, even in bundle
    # mode. Reconstruct its tree without changing the checkout or real index.
    with tempfile.TemporaryDirectory() as folder:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(folder) / "index"))

        def indexed(*args):
            return subprocess.check_output(
                ["git", "--no-replace-objects", "-c", "core.fsmonitor=false", *args],
                env=env,
                timeout=45,
            )

        indexed("read-tree", base)
        indexed("apply", "--cached", "--whitespace=nowarn", "--", str(patches[0]))
        if indexed("write-tree") != git("rev-parse", head + "^{tree}"):
            raise ValueError("Policy patch differs from tested checkout")


def main():
    conf = json.loads(Path(__file__).with_name("profile.json").read_text())
    base = os.environ["GITHUB_SHA"]
    head = git("rev-parse", "HEAD").decode().strip()
    if os.environ["HAS_PATCH"] == "false":
        if head != base:
            raise ValueError("Unexpected commit without a patch")
        print("No draft patch requested")
        return
    if os.environ["SUBJECT"].startswith("answer issue #"):
        raise ValueError("A question cannot authorize a draft")
    if head == base or git("status", "--porcelain", "--untracked-files=no"):
        raise ValueError("Expected a clean local commit")
    # gh-aw stages artifacts below the runner's shared temporary directory.
    root = Path(tempfile.gettempdir()) / "gh-aw"
    if root.is_symlink() or root.stat().st_uid != os.getuid():
        raise ValueError("Expected runner-owned artifact directory")
    bind_bundle(root, base, head)
    files = changes(base, head, conf["paths"], conf["suite"])
    if conf["suite"] == "ui":
        # Neither the scanner nor its denylist is an allowed candidate path.
        # The clean checkout still contains the original Git history here.
        subprocess.run(
            ["node", "scripts/check-sensitive-terms.mjs", "--range", f"{base}..{head}"],
            check=True,
            timeout=90,
        )
    verify(base, files, conf["suite"])
    print(f"Passed offline verification of {len(files)} files at {head}")


if __name__ == "__main__":
    main()
