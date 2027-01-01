"""Review small public bugfix PRs and reconcile their releases from trusted master."""

import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import maintainer
import minor_merge
import trial

REPO = "ltwlf/json-diff-ts"
BOT = "github-actions[bot]"
CLI_BOT = "app/github-actions"
OWNER = 965766  # ltwlf
SHA = r"[0-9a-f]{40}"
VERSION = r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
FIX = re.compile(rf"^Codex-Auto-Fix: #(\d+) ({SHA})$", re.M)
SOURCE = re.compile(r"src/[a-zA-Z0-9_-]+\.ts")
TEST = re.compile(r"tests/[a-zA-Z0-9_.-]+\.test\.ts")
PR_WORKFLOWS = {".github/workflows/ci.yml", ".github/workflows/codeql-analysis.yml"}
OPERATIONS = {
    "diff", "diffAtom", "applyAtom", "revertAtom", "applyChangeset", "revertChangeset",
    "atomizeChangeset", "unatomizeChangeset", "toAtom", "fromAtom", "affectedPaths",
}
# Library patches in this lane do not add system access or executable configuration.
SYSTEM_ACCESS = re.compile(
    r"\b(?:process|globalThis|eval|fetch|WebSocket|XMLHttpRequest|child_process|"
    r"node:fs|node:net|node:tls|node:http|node:https|node:dns|node:vm|node:worker_threads)\b"
    r"|\b(?:require|import)\s*\(|from\s+['\x22](?!\.|@jest/globals['\x22])"
)
REGISTRY = "https://registry.npmjs.org/json-diff-ts"


def command(*args, data=None):
    return subprocess.check_output(args, input=data, timeout=60)


def git(*args):
    return command("git", "--no-replace-objects", *args)


def api(path, method="GET", body=None):
    args = ["gh", "api", "--method", method, f"repos/{REPO}/{path}"]
    if body is not None:
        args += ["--input", "-"]
    result = command(*args, data=json.dumps(body).encode() if body is not None else None)
    return json.loads(result) if result.strip() else None


def view(number, fields):
    return json.loads(command("gh", "pr", "view", str(number), "-R", REPO, "--json", fields))


def output(name, value):
    with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
        print(f"{name}={json.dumps(value, separators=(',', ':'))}", file=stream)


def master():
    return api("git/ref/heads/master")["object"]["sha"]


def selected(pr):
    return (
        pr["state"] == "open" and not pr["draft"] and pr["base"]["ref"] == "master"
        and pr["head"]["repo"] is not None and pr["user"]["type"] == "User"
        and not maintainer.reserved(pr)
    )


def owner_approved(pr):
    if pr["user"]["id"] == OWNER and pr["head"]["repo"]["id"] == pr["base"]["repo"]["id"]:
        return True
    pages = json.loads(command(
        "gh", "api", "--paginate", "--slurp", f"repos/{REPO}/pulls/{pr['number']}/reviews?per_page=100"
    ))
    for review in reversed([review for page in pages for review in page]):
        if (review.get("user") or {}).get("id") != OWNER:
            continue
        if review["state"] in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}:
            return review["state"] == "APPROVED" and review["commit_id"] == pr["head"]["sha"]
    return False


def allowed_path(name):
    return SOURCE.fullmatch(name) or TEST.fullmatch(name) or name == "README.md"


def files_for_review(pr):
    if not 1 <= pr["changed_files"] <= 8:
        return None
    files = api(f"pulls/{pr['number']}/files?per_page=100")
    if len(files) != pr["changed_files"] or not any(SOURCE.fullmatch(f["filename"]) for f in files):
        return None
    if any(
        not allowed_path(f["filename"]) or f["status"] not in {"added", "modified"} or not f.get("patch")
        or (f["filename"] != "README.md" and any(
            SYSTEM_ACCESS.search(line[1:]) for line in f["patch"].splitlines() if line.startswith("+")
        ))
        for f in files
    ):
        return None
    return {f["filename"]: f["patch"] for f in files}


def probe(text):
    case = json.loads(text)
    if not isinstance(case, dict) or set(case) != {"steps", "expected"}:
        raise ValueError("A regression needs calls and an expected JSON result")
    steps = case["steps"]
    if not isinstance(steps, list) or not 1 <= len(steps) <= 8:
        raise ValueError("Invalid regression length")
    for index, step in enumerate(steps):
        if (
            not isinstance(step, dict) or set(step) != {"fn", "args"}
            or step["fn"] not in OPERATIONS or not isinstance(step["args"], list)
            or not 1 <= len(step["args"]) <= 4
        ):
            raise ValueError("Unsupported regression call")
        for arg in step["args"]:
            if not isinstance(arg, dict) or not (
                set(arg) == {"value"}
                or set(arg) == {"result"} and type(arg["result"]) is int and 0 <= arg["result"] < index
            ):
                raise ValueError("Invalid regression argument")
    result = json.dumps(case, allow_nan=False)
    if len(result) > 5000 or maintainer.SENSITIVE.search(result):
        raise ValueError("Invalid regression data")
    return case


def work_to_resume():
    raw = git("log", "--first-parent", "--format=%H%x00%B%x00", "--grep=^Codex-Auto-Fix:", "HEAD")
    parts = raw.decode().strip().split("\0")
    for commit, message in zip(parts[::2], parts[1::2]):
        match = FIX.search(message)
        if not match:
            continue
        number = int(match[1])
        pr = view(number, "state,headRefOid,mergeCommit,mergedBy")
        if (
            pr["state"] != "MERGED" or pr["headRefOid"] != match[2]
            or (pr["mergeCommit"] or {}).get("oid") != commit.strip()
            or (pr["mergedBy"] or {}).get("login") not in {BOT, CLI_BOT}
        ):
            continue
        if not has_comment(number, f"<!-- codex-auto-release:{commit.strip()} -->"):
            return {"number": number, "commit": commit.strip()}
    return {}


def pending_runs(head):
    runs = api(f"actions/runs?event=pull_request&head_sha={head}&status=action_required&per_page=100")
    return [
        run for run in runs["workflow_runs"]
        if run["head_sha"] == head and run["event"] == "pull_request"
        and run["path"].split("@", 1)[0] in PR_WORKFLOWS and run["conclusion"] == "action_required"
    ]


def plan():
    if work_to_resume() or master() != os.environ["GITHUB_SHA"]:
        return
    pulls = api("pulls?state=open&base=master&sort=created&direction=asc&per_page=100")
    for summary in pulls:
        if not selected(summary):
            continue
        number = summary["number"]
        pr = api(f"pulls/{number}")
        head = pr["head"]["sha"]
        if not selected(pr) or pr["base"]["sha"] != os.environ["GITHUB_SHA"]:
            continue
        if not owner_approved(pr):
            print(f"#{number}: waiting for the repository owner's review of {head[:12]}")
            continue
        waiting_for_approval = pr["mergeable_state"] == "blocked" and pending_runs(head)
        if not waiting_for_approval and (
            pr["mergeable_state"] != "clean" or not minor_merge.review_and_checks_clear(number, head)
        ):
            continue
        patches = files_for_review(pr)
        if not patches:
            continue
        texts = api(f"issues/{number}/comments?per_page=100")
        if len(texts) != pr["comments"]:
            continue
        conversation = [pr["title"], pr["body"] or "", *[c["body"] for c in texts if c["user"]["type"] == "User"]]
        context = {path: Path(path).read_text() for path in patches if SOURCE.fullmatch(path) and Path(path).is_file()}
        data = {"discussion": conversation, "diff": patches, "baseSource": context}
        serialized = json.dumps(data)
        if len(serialized) > 140000 or maintainer.SENSITIVE.search(serialized):
            continue
        answer = maintainer.model(
            data,
            "Review a small JSON diff library bugfix for correctness, compatibility and regressions. "
            "Return defer for unclear, unrelated, system access, or breaking work. "
            "For a sound bugfix, design a minimal independent regression using synthetic JSON values. "
            "Return recipe as a JSON string containing steps (one to eight calls) and expected (final JSON). "
            "Each step has fn and args. Arguments are either {value: JSON} or {result: zero-based prior step}. "
            "Use only these public functions: " + ", ".join(sorted(OPERATIONS)) + ". "
            "Require the base result to differ and the patched result to equal expected.",
            {"decision": ["verify", "defer"], "recipe": []},
        )
        if answer["decision"] == "verify":
            try:
                case = probe(answer["recipe"])
            except (ValueError, TypeError, RecursionError):
                print(f"#{number}: could not construct an independent regression")
                return
            output("plan", {"number": number, "base": pr["base"]["sha"], "head": head, "case": case})
        return


HARNESS = """import { readFileSync } from 'node:fs';
import { isDeepStrictEqual } from 'node:util';
import * as library from './dist/index.js';
const { steps, expected } = JSON.parse(readFileSync('codex-regression.json', 'utf8'));
const results = [];
for (const { fn, args } of steps) {
  if (typeof library[fn] !== 'function') process.exit(2);
  results.push(library[fn](...args.map(arg => structuredClone(
    Object.hasOwn(arg, 'value') ? arg.value : results[arg.result]
  ))));
}
process.exit(isDeepStrictEqual(results.at(-1), expected) ? 0 : 41);
"""


def changed_sources(base, head):
    raw = git("diff", "--no-ext-diff", "--no-renames", "--name-status", "-z", base, head)
    changes = iter(raw.decode().split("\0")[:-1])
    sources = {}
    count = 0
    for status in changes:
        path = next(changes)
        count += 1
        if count > 8 or status not in {"A", "M"} or not allowed_path(path):
            raise ValueError("Patch contains an ineligible path or file change")
        if git("ls-tree", head, "--", path).split()[0] != b"100644":
            raise ValueError("Patch contains a non-regular file")
        if SOURCE.fullmatch(path):
            content = git("show", f"{head}:{path}")
            if len(content) > 160000 or b"\0" in content:
                raise ValueError("Unsupported source file")
            sources[path] = content
    if not sources:
        raise ValueError("No source change")
    return sources


def reproduce(base, head, case):
    sources = changed_sources(base, head)
    with tempfile.TemporaryDirectory() as name:
        root = Path(name)
        root.chmod(0o755)
        baseline = root / "baseline"
        candidate = root / "candidate"
        image_source = root / "base"
        for path in (baseline, candidate, image_source):
            path.mkdir(mode=0o755)
        with subprocess.Popen(["git", "archive", base], stdout=subprocess.PIPE) as archive:
            subprocess.run(["tar", "-xf", "-", "-C", image_source], stdin=archive.stdout, check=True)
            if archive.wait() != 0:
                raise RuntimeError("Cannot export the trusted base")
        (image_source / ".dockerignore").write_text(".git\n.env*\n**/.env*\n")
        for path in (baseline, candidate):
            (path / "codex-regression.mjs").write_text(HARNESS)
            (path / "codex-regression.json").write_text(json.dumps(case, allow_nan=False))
        for filename, data in sources.items():
            dest = candidate / filename
            dest.parent.mkdir(exist_ok=True)
            dest.write_bytes(data)
        image = trial.image(image_source, False)
        try:
            test = "npm run build && node codex-regression.mjs"
            before = trial.run(image, baseline, test)
            after = trial.run(image, candidate, test) if before == 41 else None
            print(f"Independent reproduction: base={before}, candidate={after}")
            return before == 41 and after == 0
        finally:
            subprocess.run(["docker", "image", "rm", image], stdout=subprocess.DEVNULL, check=False, timeout=60)


def historical():
    case = {
        "steps": [
            {"fn": "diff", "args": [{"value": {"a": ["x", "y", "z"]}}, {"value": {"a": ["x"]}}]},
            {"fn": "atomizeChangeset", "args": [{"result": 0}]},
            {"fn": "unatomizeChangeset", "args": [{"result": 1}]},
            {"fn": "applyChangeset", "args": [{"value": {"a": ["x", "y", "z"]}}, {"result": 2}]},
        ],
        "expected": {"a": ["x"]},
    }
    if not reproduce("ed808cac5d052c1511c61a60cf6f76f306f61f19",
                     "1043f7be8e145bdc8090ee7174db9369d5cbeafa", probe(json.dumps(case))):
        raise RuntimeError("The #459 fixture did not reproduce")


def verify():
    plan_data = json.loads(os.environ["PLAN"])
    number, base, head = (plan_data[key] for key in ("number", "base", "head"))
    if type(number) is not int or number < 1 or not re.fullmatch(SHA, head) or base != os.environ["GITHUB_SHA"]:
        raise ValueError("Invalid PR coordinates")
    git("fetch", "--no-tags", "origin", f"refs/pull/{number}/head")
    if git("rev-parse", "FETCH_HEAD").decode().strip() != head:
        print(f"#{number}: head changed")
        return
    if subprocess.run(["git", "merge-base", "--is-ancestor", base, head]).returncode != 0:
        print(f"#{number}: needs an updated PR base")
        return
    if reproduce(base, head, probe(json.dumps(plan_data["case"]))):
        output("verified", {"number": number, "base": base, "head": head})


def has_comment(number, marker):
    pages = json.loads(command(
        "gh", "api", "--paginate", "--slurp", f"repos/{REPO}/issues/{number}/comments?per_page=100"
    ))
    return any(c["user"]["login"] == BOT and marker in c["body"] for page in pages for c in page)


def comment(number, message, marker):
    if not has_comment(number, marker):
        api(f"issues/{number}/comments", "POST", {"body": f"{message}\n\n{marker}"})


def linked_issues(number):
    query = """
    query($number: Int!) {
      repository(owner: "ltwlf", name: "json-diff-ts") {
        pullRequest(number: $number) {
          closingIssuesReferences(first: 50) {
            nodes { number repository { nameWithOwner } }
            pageInfo { hasNextPage }
          }
        }
      }
    }
    """
    response = json.loads(command(
        "gh", "api", "graphql", "-f", f"query={query}", "-F", f"number={number}"
    ))
    links = response["data"]["repository"]["pullRequest"]["closingIssuesReferences"]
    if links["pageInfo"]["hasNextPage"]:
        raise RuntimeError(f"PR #{number} has too many linked issues")
    return [i["number"] for i in links["nodes"] if i["repository"]["nameWithOwner"] == REPO]


def approve_runs(pr):
    head = pr["head"]["sha"]
    for run in pending_runs(head):
        if (
            run["head_branch"] != pr["head"]["ref"]
            or (run["head_repository"] or {}).get("id") != pr["head"]["repo"]["id"]
        ):
            continue
        live = api(f"pulls/{pr['number']}")
        if live["state"] != "open" or live["head"]["sha"] != head:
            return
        api(f"actions/runs/{run['id']}/approve", "POST")
        print(f"Approved {run['path']} for PR #{pr['number']} at {head[:12]}")


def merge(pr, title, message, *, require_owner_review=False):
    head = pr["head"]["sha"]
    if (
        pr["state"] != "open" or pr["mergeable_state"] != "clean"
        or not minor_merge.review_and_checks_clear(pr["number"], head)
        or pr["base"]["sha"] != master()
    ):
        return None
    if require_owner_review and not owner_approved(pr):
        return None
    result = api(f"pulls/{pr['number']}/merge", "PUT", {
        "sha": head, "merge_method": "squash", "commit_title": title, "commit_message": message,
    })
    if not result.get("merged") or not re.fullmatch(SHA, result.get("sha", "")):
        raise RuntimeError(f"GitHub declined merge of PR #{pr['number']}")
    return result["sha"]


def versions():
    request = urllib.request.Request(
        f"{REGISTRY}?verify={time.time_ns()}",
        headers={"Accept": "application/json", "Cache-Control": "no-cache"},
    )
    with urllib.request.build_opener(maintainer.report.NoRedirect()).open(request, timeout=30) as response:
        return json.load(response)


def ref(name):
    refs = api(f"git/matching-refs/{name}")
    return next((r["object"]["sha"] for r in refs if r["ref"] == f"refs/{name}"), None)


def create_ref(name, sha):
    existing = ref(name)
    if existing is None:
        api("git/refs", "POST", {"ref": f"refs/{name}", "sha": sha})
    elif existing != sha:
        raise RuntimeError(f"Existing ref {name} has a different commit")


def published(registry, version, commit):
    entry = registry["versions"].get(version)
    return entry is not None and entry.get("gitHead") == commit and ref(f"tags/v{version}") == commit


def contents(commit, filename):
    # All callers pin a target-repository commit and one of the two npm manifests.
    data = api(f"contents/{filename}?ref={commit}")
    return base64.b64decode(data["content"]).decode()


def package_version(commit):
    return json.loads(contents(commit, "package.json"))["version"]


def manifest_updates(base, version):
    package = contents(base, "package.json")
    lock = contents(base, "package-lock.json")
    old = json.loads(package)["version"]
    if not re.fullmatch(VERSION, old) or not re.fullmatch(VERSION, version) or old == version:
        raise ValueError("Invalid stable version bump")
    updates = {}
    for filename, original, count in (("package.json", package, 1), ("package-lock.json", lock, 2)):
        replacement = re.sub(
            rf'(?m)^( {{2}}| {{6}})"version": "{re.escape(old)}"(?=,?$)',
            lambda match: f'{match[1]}"version": "{version}"',
            original, count=count,
        )
        expected = json.loads(original)
        if expected["version"] != old:
            raise ValueError("Mismatched manifest versions")
        expected["version"] = version
        if filename == "package-lock.json":
            if expected["packages"][""]["version"] != old:
                raise ValueError("Mismatched root lockfile version")
            expected["packages"][""]["version"] = version
        if json.loads(replacement) != expected:
            raise ValueError("Version edits would change unrelated manifest content")
        updates[filename] = replacement
    return updates


def patch_marker(fix, version):
    return f"Codex-Auto-Patch: #{fix['number']} {fix['commit']} {version}"


def prepare_patch(fix, base, version, branch):
    files = manifest_updates(base, version)
    original_tree = api(f"git/commits/{base}")["tree"]["sha"]
    tree = api("git/trees", "POST", {
        "base_tree": original_tree,
        "tree": [{"path": p, "type": "blob", "mode": "100644", "content": data} for p, data in files.items()],
    })["sha"]
    commit = api("git/commits", "POST", {
        "tree": tree, "parents": [base],
        "message": f"Prepare json-diff-ts {version}\n\n{patch_marker(fix, version)}",
    })["sha"]
    create_ref(f"heads/{branch}", commit)
    return commit


def verify_patch_pr(pr, fix, version):
    if pr["user"]["login"] != BOT or pr["base"]["ref"] != "master":
        raise RuntimeError("The release PR is not owned by this workflow")
    if patch_marker(fix, version) not in (pr["body"] or "").splitlines():
        raise RuntimeError("The release PR does not match the bugfix and version")
    base, head = pr["base"]["sha"], pr["head"]["sha"]
    expected = manifest_updates(base, version)
    files = api(f"pulls/{pr['number']}/files?per_page=100")
    return set(expected) == {f["filename"] for f in files} and all(
        contents(head, path) == data for path, data in expected.items()
    )


def ancestor(base, head):
    return api(f"compare/{base}...{head}")["status"] in {"identical", "ahead"}


def finalize(fix, version, commit, latest):
    number = fix["number"]
    pr = api(f"pulls/{number}")
    login = pr["user"]["login"]
    package = f"https://www.npmjs.com/package/json-diff-ts/v/{version}"
    thanks = f"Thanks for the clear report and the fix, @{login}! The fix is now live in [{version}]({package}). :)"
    tag = f"v{version}"
    if not any(r["tag_name"] == tag for r in api("releases?per_page=100")):
        api("releases", "POST", {
            "tag_name": tag, "target_commitish": commit, "name": tag, "make_latest": str(latest == version).lower(),
            "body": f"Patch release for #{number}. Thanks to @{login} for the fix.",
        })
    # Confirm the reference is an issue in this repo. GitHub may have closed it when the PR merged.
    for issue_number in linked_issues(number):
        issue = api(f"issues/{issue_number}")
        if "pull_request" in issue or issue["locked"] or maintainer.reserved(issue):
            continue
        message = f"Thanks for the report! The fix from #{number} is now live in [{version}]({package})."
        comment(issue_number, message, f"<!-- codex-auto-issue-release:{fix['commit']} -->")
        if issue["state"] == "open":
            api(f"issues/{issue_number}", "PATCH", {"state": "closed", "state_reason": "completed"})
    # This comment marks the complete operation so a later run can safely continue with the queue.
    comment(number, thanks, f"<!-- codex-auto-release:{fix['commit']} -->")
    print(f"PR #{number} shipped in {version} from {commit}")


def dispatch_publish(version, commit):
    runs = api(f"actions/workflows/npm.yml/runs?event=workflow_dispatch&head_sha={commit}&per_page=100")
    recent = runs["workflow_runs"]
    if any(run["status"] != "completed" or run["conclusion"] == "success" for run in recent):
        print(f"Publish for {version} already started. Waiting for the npm registry and tag.")
        return
    if recent:
        raise RuntimeError(f"Publish for {version} failed. Inspect {recent[0]['html_url']}")
    branch = f"codex/auto-publish-{version}"
    create_ref(f"heads/{branch}", commit)
    api("actions/workflows/npm.yml/dispatches", "POST", {"ref": branch})
    print(f"Dispatched Publish for {version} at {commit}")


def reconcile_release(fix):
    base = master()
    if not ancestor(fix["commit"], base):
        raise RuntimeError("The bugfix merge is missing from master")
    registry = versions()
    latest = registry["dist-tags"]["latest"]
    latest_head = registry["versions"][latest].get("gitHead", "")
    if re.fullmatch(VERSION, latest) and re.fullmatch(SHA, latest_head) and published(
        registry, latest, latest_head
    ) and ancestor(fix["commit"], latest_head):
        finalize(fix, latest, latest_head, latest)
        return
    number = fix["number"]
    branch = f"codex/auto-patch-pr-{number}"
    prs = api(f"pulls?state=all&base=master&head=ltwlf:{branch}&per_page=2")
    if len(prs) > 1:
        raise RuntimeError(f"Multiple release PRs for #{number}")
    if not prs:
        current = package_version(base)
        if current != latest or not re.fullmatch(VERSION, latest):
            raise RuntimeError("Master and npm have different release versions")
        major, minor, patch = (int(value) for value in latest.split("."))
        version = f"{major}.{minor}.{patch + 1}"
        if version in registry["versions"]:
            raise RuntimeError(f"Patch version {version} is already occupied")
        head = ref(f"heads/{branch}")
        if head is None:
            head = prepare_patch(fix, base, version, branch)
        if patch_marker(fix, version) not in api(f"git/commits/{head}")["message"].splitlines():
            raise RuntimeError("Existing patch branch has a different release marker")
        api("pulls", "POST", {
            "base": "master", "head": branch, "title": f"Prepare json-diff-ts {version}",
            "body": f"Version bump for #{number}. The Publish workflow runs after this PR merges.\n\n"
                    f"{patch_marker(fix, version)}",
        })
        print(f"Opened the version bump for PR #{number} and {version}")
        return
    pr = api(f"pulls/{prs[0]['number']}")
    version = package_version(pr["head"]["sha"])
    if pr["user"]["login"] != BOT or patch_marker(fix, version) not in (pr["body"] or "").splitlines():
        raise RuntimeError("Unexpected release PR")
    if pr["merged"] is True:
        commit = pr["merge_commit_sha"]
        if not (ancestor(fix["commit"], commit) and ancestor(commit, base)) or package_version(commit) != version:
            raise RuntimeError("The patch version is not on master with the expected fix")
        if published(registry, version, commit):
            finalize(fix, version, commit, latest)
        elif registry["versions"].get(version, {}).get("gitHead", commit) != commit:
            raise RuntimeError(f"npm version {version} belongs to a different commit")
        else:
            dispatch_publish(version, commit)
        return
    if pr["state"] != "open":
        raise RuntimeError(f"Release PR #{pr['number']} was closed without merging")
    if pr["mergeable_state"] == "behind":
        if package_version(base) != latest:
            raise RuntimeError("A different release is in progress")
        api(f"pulls/{pr['number']}/update-branch", "PUT", {"expected_head_sha": pr["head"]["sha"]})
        return
    if not verify_patch_pr(pr, fix, version):
        raise RuntimeError("Release PR contains changes beyond the expected version bump")
    approve_runs(pr)
    commit = merge(pr, f"Prepare json-diff-ts {version} (#{pr['number']})", patch_marker(fix, version))
    if commit:
        print(f"Version bump merged at {commit}")
        if not ancestor(commit, master()) or package_version(commit) != version:
            raise RuntimeError("Release commit verification failed")
        dispatch_publish(version, commit)


def apply():
    fix = work_to_resume()
    if fix:
        reconcile_release(fix)
        return
    verified = json.loads(os.environ["VERIFIED"] or "{}")
    if not verified:
        print("No bugfix eligible for automatic merge")
        return
    number, base, head = (verified[key] for key in ("number", "base", "head"))
    if type(number) is not int or number < 1 or not re.fullmatch(SHA, head) or base != master():
        return
    pr = api(f"pulls/{number}")
    if (
        not selected(pr) or pr["head"]["sha"] != head or pr["base"]["sha"] != base
        or not files_for_review(pr) or not owner_approved(pr)
    ):
        return
    approve_runs(pr)
    title = " ".join(pr["title"].split())[:110]
    commit = merge(pr, f"{title} (#{number})", f"Codex-Auto-Fix: #{number} {head}", require_owner_review=True)
    if commit:
        print(f"Bugfix #{number} merged at {commit}")
        reconcile_release({"number": number, "commit": commit})


if __name__ == "__main__":
    if os.environ.get("GITHUB_REPOSITORY") != REPO:
        raise SystemExit("Unexpected repository")
    {"plan": plan, "verify": verify, "historical": historical, "apply": apply}[sys.argv[1]]()
