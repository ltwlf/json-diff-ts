"""Choose at most one bounded assignment. Never put issue text in job outputs."""

import json
import os
import re
from http.client import HTTPSConnection
from pathlib import Path

BOT = 49699333
ACTIONS = 41898282
JSON_DIFF_OWNER = 965766  # ltwlf
FEATURE_APPROVAL = "feature-approved"
FEATURE_LABELS = {"enhancement", "feature", FEATURE_APPROVAL}
FEATURE_TITLE = re.compile(r"\b(feature request|enhancement|funktionswunsch|feature[- ]vorschlag)\b", re.I)
ASSOCIATES = {"OWNER", "MEMBER", "COLLABORATOR"}
STOP = {
    "human-only",
    "no-ai",
    "security",
    "wontfix",
    "duplicate",
    "spam",
    "invalid",
    "blocked",
}
SENSITIVE = re.compile(
    r"no-ai|human-only|password|credential|token|key vault|secrets?|private key|confidential|security|"
    r"auth[eno]|permissions?|tenant|customer|billing|deploy|migrat|production|release|"
    r"delete|prune|vulnerab|exploit|CVE-|GHSA-|github_pat_|gh[pousr]_|sk-[A-Za-z0-9_-]{12,}",
    re.I,
)


def api(path, *, message=None):
    repo = os.environ["GITHUB_REPOSITORY"]
    if (
        not re.fullmatch(r"[a-zA-Z0-9._-]+/[a-zA-Z0-9._-]+", repo)
        or not re.fullmatch(r"[a-zA-Z0-9_./?&=-]+", path)
        or ".." in path
        or path.startswith("/")
    ):
        raise ValueError("Invalid repository route")
    if message is not None and not re.fullmatch(r"issues/[0-9]+/comments", path):
        raise ValueError("Unsupported write")
    client = HTTPSConnection("api.github.com", timeout=45)
    try:
        client.request(
            "GET" if message is None else "POST",
            f"/repos/{repo}/{path}",
            body=None if message is None else json.dumps({"body": message}),
            headers={
                "User-Agent": "weekly-maintainer",
                "Content-Type": "application/json",
                "Authorization": "Bearer " + os.environ["GH_TOKEN"],
            },
        )
        response = client.getresponse()
        if response.status != (200 if message is None else 201):
            raise RuntimeError(f"GitHub returned {response.status}")
        return json.load(response)
    finally:
        client.close()


def available(item):
    return (
        item["state"] == "open"
        and not item["locked"]
        and not item["assignees"]
        and not STOP.intersection(label["name"].lower() for label in item["labels"])
    )


# Only identifiers enter Actions history. Never download an agent artifact or
# interpolate issue titles, branch names, PR bodies or failure text into a job.
MARKER = "weekly-attempt-"
KEY = re.compile(
    r"(?:protocol-[a-f0-9]{40}|feature-[a-z0-9-]{3,48}|issue-[1-9][0-9]*|repair-[1-9][0-9]*-[0-9a-f]{40})"
)


def task_key(task):
    protocol = re.fullmatch(
        r"repair protocol ([a-f0-9]{40}) case [a-z0-9][a-z0-9-]{0,62}", task
    )
    if protocol:
        return "protocol-" + protocol[1]
    match = re.fullmatch(
        r"repair compatibility for Dependabot PR #([0-9]+) at ([a-f0-9]{40})", task
    )
    if match:
        key = f"repair-{match[1]}-{match[2]}"
    elif match := re.fullmatch(
        r"(?:fix|feature|answer) issue #([0-9]+)(?: at [0-9TZ:-]+)?", task
    ):
        key = f"issue-{match[1]}"
    else:
        if not task.startswith("feature "):
            raise ValueError("Invalid task")
        key = task.replace("feature ", "feature-", 1)
    if not KEY.fullmatch(key):
        raise ValueError("Invalid assignment identifier")
    return key


def attempts(config):
    # The native queue makes suggestions only. Its evidence comes from actual PRs.
    if config["suite"] == "native":
        return {}
    branch = config["branch"]
    runs = api(
        "actions/workflows/weekly-maintainer.lock.yml/runs?"
        f"event=schedule&branch={branch}&per_page=13"
    )["workflow_runs"]
    seen = {}
    for run in runs:
        if (
            run["event"] != "schedule"
            or run["head_branch"] != branch
            or (run.get("head_repository") or {}).get("full_name") != config["repo"]
            or str(run["id"]) == os.environ.get("GITHUB_RUN_ID")
        ):
            continue
        run_id = int(run["id"])
        artifacts = api(f"actions/runs/{run_id}/artifacts?per_page=100")
        if artifacts["total_count"] > len(artifacts["artifacts"]):
            raise RuntimeError("Incomplete assignment history")
        for artifact in artifacts["artifacts"]:
            name = artifact["name"]
            if not name.startswith(MARKER) or artifact["expired"]:
                continue
            key = name[len(MARKER) :]
            if KEY.fullmatch(key):
                result = run["conclusion"] or "pending"
                if result not in {"success", "failure", "cancelled", "timed_out"}:
                    result = "unconfirmed"
                seen.setdefault(key, f"run {run_id} ({result})")
    return seen


def proposals(config, seen):
    # Preserve a durable record after Actions artifacts expire. Only repository
    # agent branches can retire issue identifiers. Never store their text.
    integrated = set()

    def record(key, result, merged):
        # Input is chronological. Prefer the latest merge over later proposals.
        if merged or key not in integrated:
            seen[key] = result
        if merged:
            integrated.add(key)

    for page in range(1, 101):
        history = api(
            f"pulls?state=all&sort=created&direction=asc&per_page=100&page={page}"
        )
        for pr in history:
            text = (pr["title"] + " " + (pr.get("body") or "")).lower()
            state = (
                "merged"
                if pr.get("merged_at")
                else ("closed" if pr.get("state") == "closed" else "open")
            )
            result = f"PR #{int(pr['number'])} ({state})"
            head = pr["head"]
            local = (head.get("repo") or {}).get("full_name") == config["repo"]
            merged = bool(pr.get("merged_at"))
            if not local and not merged:
                continue
            agent = local and (
                head["ref"].startswith("copilot/")
                or (pr["user"]["id"] == ACTIONS and "[weekly]" in pr["title"].lower())
            )
            for key in config["features"]:
                if re.search(
                    r"(?<![a-z0-9-])" + re.escape(key) + r"(?![a-z0-9-])", text
                ):
                    record(task_key("feature " + key), result, merged)
            if not agent:
                continue
            # A trusted local proposal can retire its protocol revision even
            # after the short-lived attempt marker expires.
            for revision in re.findall(
                r"(?<![a-f0-9])[a-f0-9]{40}(?![a-f0-9])", pr["title"].lower()
            ):
                record("protocol-" + revision, result, merged)
            # Non-closing references such as "Refs #4" and local issue URLs
            # survive closure even when no attempt artifact remains.
            repo = re.escape(config["repo"].lower())
            refs = rf"(?<![\w/.-])(?:#|{repo}#|https://github\.com/{repo}/issues/)([1-9][0-9]*)\b"
            for n in re.findall(refs, text):
                record(f"issue-{n}", result, merged)
        if len(history) < 100:
            return
    raise RuntimeError("Incomplete proposal history")


def owner_feature_approval(issue):
    if not any(label["name"].lower() == FEATURE_APPROVAL for label in issue["labels"]):
        return False
    latest = None
    for page in range(1, 11):
        events = api(f"issues/{int(issue['number'])}/events?per_page=100&page={page}")
        for event in events:
            if event["event"] not in {"labeled", "unlabeled"}:
                continue
            if (event.get("label") or {}).get("name", "").lower() != FEATURE_APPROVAL:
                continue
            if latest is None or (event["created_at"], event["id"]) > (latest["created_at"], latest["id"]):
                latest = event
        if len(events) < 100:
            return (
                latest is not None and latest["event"] == "labeled"
                and (latest.get("actor") or {}).get("id") == JSON_DIFF_OWNER
                and issue["updated_at"] <= latest["created_at"]
            )
    return False


def choose_issue(issues, pulls, seen=(), *, approve_feature=None):
    referenced = {
        ref
        for pr in pulls
        for ref in re.findall(
            r"(?:#|/issues/)([0-9]+)\b", pr["title"] + " " + (pr.get("body") or "")
        )
    }
    candidates = []
    for issue in issues:
        if (
            "pull_request" in issue
            or not available(issue)
            or issue["user"]["type"] != "User"
        ):
            continue
        text = issue["title"] + "\n" + (issue.get("body") or "")
        if len(text) > 6000 or SENSITIVE.search(text):
            continue
        n = int(issue["number"])
        if str(n) in referenced or f"issue-{n}" in seen:
            continue
        labels = {label["name"].lower() for label in issue["labels"]}
        if approve_feature and (labels & FEATURE_LABELS or FEATURE_TITLE.search(issue["title"])):
            if approve_feature(issue):
                candidates.append((2, n, "feature"))
            continue
        if issue["comments"]:
            continue
        if not (
            issue["author_association"] in ASSOCIATES or labels & {"bug", "question"}
        ):
            continue
        if "bug" in labels or re.search(
            r"\b(bug|regression|fails|broken|crashes)\b", issue["title"], re.I
        ):
            candidates.append((0, n, "fix"))
        elif "question" in labels:
            candidates.append((1, n, "answer"))
        elif issue["author_association"] in ASSOCIATES and labels & {
            "enhancement",
            "feature",
        }:
            candidates.append((2, n, "feature"))
    if candidates:
        _, number, kind = min(candidates)
        if kind == "answer":
            current = next(i for i in issues if i["number"] == number)
            return f"answer issue #{number} at {current['updated_at']}"
        return f"{kind} issue #{number}"
    return None


def failed_update(pulls, repo, branch, *, native=False, seen=()):
    # The platform's aggregate CI gate fails by design before ready_for_review.
    checks = (
        r"^(?:Backend tests \(web-api\)|SPACES tests|Frontend build \+ SPA boot|SPACES change-stream tests|LYKOMI Apps SDK|LYKOMI Shell \(Windows\)"
        r"|(?:Frontend unit tests|SPACES (?:unit|graph) tests|LYKOMI Shell) \((?:Spot, |Linux, )?[0-9]+\)(?: \[isolated\])?)$"
        if native
        else r"^(build|build-and-test|test|quality|ci)(?:[ (]|$)"
    )
    eligible = [
        p
        for p in pulls
        if p["user"]["id"] == BOT
        and not p["draft"]
        and available(p)
        and p["base"]["ref"] == branch
        and (p["head"]["repo"] or {}).get("full_name") == repo
        and p["head"]["ref"].startswith(
            ("dependabot/npm_and_yarn/", "dependabot/pip/", "dependabot/uv/")
        )
    ]
    for pr in eligible[:12]:
        sha = pr["head"]["sha"]
        if f"repair-{int(pr['number'])}-{sha}" in seen:
            continue
        runs = api(f"commits/{sha}/check-runs?per_page=100")["check_runs"]
        if not any(
            r["app"]["id"] == 15368
            and r["conclusion"] == "failure"
            and re.match(checks, r["name"].rsplit(" / ", 1)[-1], re.I)
            for r in runs
        ):
            continue
        commits = api(f"pulls/{pr['number']}/commits?per_page=2")
        if len(commits) != 1:
            continue
        c = commits[0]
        trailer = c["commit"]["message"].partition("\n---\nupdated-dependencies:\n")[2]
        kinds = re.findall(
            r"^  update-type: version-update:semver-(\w+)$", trailer, re.M
        )
        if (
            not kinds
            or len(kinds) != trailer.count("- dependency-name:")
            or not set(kinds) <= {"minor", "patch"}
        ):
            continue
        if (
            c["sha"] == sha
            and (c["author"] or {}).get("id") == BOT
            and c["commit"]["verification"]["verified"] is True
        ):
            return (
                f"repair compatibility for Dependabot PR #{int(pr['number'])} at {sha}"
            )
    return None


def assignment(config, seen=None):
    repo, branch = config["repo"], config["branch"]
    if api(f"commits/{branch}")["sha"] != os.environ["GITHUB_SHA"]:
        return None
    if seen is None:
        seen = {}
    for key in config.get("retired", []):
        if not KEY.fullmatch(key):
            raise ValueError("Invalid retired task")
        seen[key] = "retired in profile"
    proposals(config, seen)
    pulls = api("pulls?state=open&per_page=100")
    if len(pulls) >= 100 or any(
        p["user"]["id"] == ACTIONS
        and "[weekly]" in p["title"].lower()
        or p["head"]["ref"].startswith(
            ("maintenance/repair-", "maintenance/framework-core-", "copilot/")
        )
        and (p["head"]["repo"] or {}).get("full_name") == repo
        for p in pulls
    ):
        return None
    protocol = os.environ.get("PROTOCOL_TASK")
    if protocol:
        if not protocol.startswith("repair protocol "):
            raise ValueError("Invalid protocol task")
        if task_key(protocol) not in seen:
            return protocol
    failed = failed_update(
        pulls, repo, branch, native=config["suite"] == "native", seen=seen
    )
    if failed:
        return failed
    if config["issues"]:
        item = choose_issue(
            api("issues?state=open&sort=updated&per_page=100"), pulls, seen,
            approve_feature=owner_feature_approval if repo == "ltwlf/json-diff-ts" else None,
        )
        if item:
            return item
    # A finite, repository-owned backlog. Do not retry a dismissed proposal.
    for goal in config["features"]:
        task = f"feature {goal}"
        if task_key(task) not in seen:
            return task
    return None


def main():
    conf = json.loads(Path(__file__).with_name("profile.json").read_text())
    repo = os.environ["GITHUB_REPOSITORY"]
    ref = os.environ["GITHUB_REF"]
    if repo != conf["repo"] or ref != "refs/heads/" + conf["branch"]:
        raise RuntimeError(
            "Repository or default branch does not match the reviewed profile"
        )
    seen = attempts(conf)
    task = assignment(conf, seen)
    active = (
        conf["suite"] != "native"
        and os.environ.get("ENABLED") == "true"
        and os.environ.get("CREDIT_STATUS") == "under_budget"
        and os.environ.get("CREDIT_EXCEEDED") == "false"
        and os.environ["GITHUB_EVENT_NAME"] == "schedule"
        and os.environ["GITHUB_RUN_ATTEMPT"] == "1"
        and bool(task)
    )
    if active and task.startswith("answer issue #"):
        (Path(os.environ["RUNNER_TEMP"]) / "selected-question.txt").write_text(task)
    report = f"### Weekly maintenance\n\n{task or 'No eligible assignment'}\n\nAgent enabled for this run: {active}"
    report += "\n\n### Task history\n"
    for key, source in sorted(seen.items())[:250]:
        report += f"\n- `{key}` — {source}"
    print(report)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as out:
        print(report, file=out)
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        if active:
            key = task_key(task)
            Path(os.environ["RUNNER_TEMP"], "weekly-task.txt").write_text(key)
            print("marker=" + MARKER + key, file=out)
        print("go=" + ("yes" if active else "no"), file=out)
        print("subject=" + (task or "none"), file=out)


if __name__ == "__main__":
    main()
