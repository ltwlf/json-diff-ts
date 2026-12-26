"""Choose at most one bounded assignment. Never put issue text in job outputs."""

import json
import os
import re
from http.client import HTTPSConnection
from pathlib import Path

BOT = 49699333
ACTIONS = 41898282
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


def choose_issue(issues, pulls):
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
            or issue["comments"]
            or issue["user"]["type"] != "User"
        ):
            continue
        text = issue["title"] + "\n" + (issue.get("body") or "")
        if len(text) > 6000 or SENSITIVE.search(text):
            continue
        n = int(issue["number"])
        if str(n) in referenced:
            continue
        labels = {label["name"].lower() for label in issue["labels"]}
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


def failed_update(pulls, repo, branch):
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
        runs = api(f"commits/{sha}/check-runs?per_page=100")["check_runs"]
        if not any(
            r["app"]["id"] == 15368
            and r["conclusion"] == "failure"
            and re.match(
                r"^(build|build-and-test|test|quality|ci)(?:[ (]|$)", r["name"], re.I
            )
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


def assignment(config):
    repo, branch = config["repo"], config["branch"]
    if api(f"commits/{branch}")["sha"] != os.environ["GITHUB_SHA"]:
        return None
    pulls = api("pulls?state=open&per_page=100")
    if len(pulls) >= 100 or any(
        p["user"]["id"] == ACTIONS
        and "[weekly]" in p["title"].lower()
        or p["head"]["ref"].startswith(("maintenance/repair-", "copilot/"))
        and (p["head"]["repo"] or {}).get("full_name") == repo
        for p in pulls
    ):
        return None
    failed = failed_update(pulls, repo, branch)
    if failed:
        return failed
    if config["issues"]:
        item = choose_issue(api("issues?state=open&sort=updated&per_page=100"), pulls)
        if item:
            return item
    # A finite, repository-owned backlog. Do not retry a dismissed proposal.
    return unproposed(config["features"])


def unproposed(features):
    remaining = list(features)
    if not all(re.fullmatch(r"[a-z0-9-]{3,48}", goal) for goal in remaining):
        raise ValueError("Invalid feature identifier")
    # New PRs cannot move old results to earlier pages in creation order.
    for page in range(1, 101):
        if not remaining:
            return None
        history = api(
            f"pulls?state=all&sort=created&direction=asc&per_page=100&page={page}"
        )
        for pr in history:
            text = (pr["title"] + " " + (pr.get("body") or "")).lower()
            remaining = [goal for goal in remaining if goal not in text]
        if len(history) < 100:
            return "feature " + remaining[0] if remaining else None
    # Incomplete history cannot establish eligibility.
    return None


def main():
    conf = json.loads(Path(__file__).with_name("profile.json").read_text())
    repo = os.environ["GITHUB_REPOSITORY"]
    ref = os.environ["GITHUB_REF"]
    if repo != conf["repo"] or ref != "refs/heads/" + conf["branch"]:
        raise RuntimeError(
            "Repository or default branch does not match the reviewed profile"
        )
    task = assignment(conf)
    active = (
        conf["suite"] != "native"
        and os.environ.get("ENABLED") == "true"
        and os.environ["GITHUB_EVENT_NAME"] == "schedule"
        and os.environ["GITHUB_RUN_ATTEMPT"] == "1"
        and bool(task)
    )
    if active and task.startswith("answer issue #"):
        (Path(os.environ["RUNNER_TEMP"]) / "selected-question.txt").write_text(task)
    report = f"### Weekly maintenance\n\n{task or 'No eligible assignment'}\n\nAgent enabled for this run: {active}"
    print(report)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as out:
        print(report, file=out)
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        print("go=" + ("yes" if active else "no"), file=out)
        print("subject=" + (task or "none"), file=out)


if __name__ == "__main__":
    main()
