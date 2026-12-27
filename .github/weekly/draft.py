"""Read-only selection of one maintenance draft and its current review evidence."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from choose import api

ACTIONS, CODEX, COPILOT = 41898282, 199175422, 198982749
STOP = {"no-ai", "human-only", "blocked", "do-not-merge", "security", "wip"}
FIX = "Repair reviewed weekly draft"
SHA = re.compile("[0-9a-f]{40}")


def profile():
    config = json.loads(Path(__file__).with_name("profile.json").read_text())
    if (
        config["repo"] != os.environ["GITHUB_REPOSITORY"]
        or "refs/heads/" + config["branch"] != os.environ["GITHUB_REF"]
        or api("commits/" + config["branch"])["sha"] != os.environ["GITHUB_SHA"]
    ):
        raise RuntimeError("The reviewed default branch has moved")
    return config


def eligible(p, cfg):
    name = p["head"]["ref"]
    native = cfg["suite"] == "native"
    owner = p["user"]["id"]
    if (
        not p["draft"]
        or p["state"] != "open"
        or p["locked"]
        or p["base"]["ref"] != cfg["branch"]
        or (p["head"]["repo"] or {}).get("full_name") != cfg["repo"]
        or p["base"]["ref"] == name
        or p.get("auto_merge")
        or p["requested_reviewers"]
        or p["requested_teams"]
        or STOP.intersection(x["name"].lower() for x in p["labels"])
        or not SHA.fullmatch(p["head"]["sha"])
    ):
        return False
    if native:
        return (
            name.startswith("copilot/task-")
            and {u["id"] for u in p["assignees"]} == {owner, COPILOT}
            and p["author_association"] in {"MEMBER", "OWNER", "COLLABORATOR"}
        )
    if p["assignees"]:
        return False
    if str(p["number"]) in cfg.get("existing_drafts", {}):
        return name.startswith("copilot/") and owner == 965766
    return (
        owner == ACTIONS
        and p["title"].startswith("[weekly] ")
        and re.fullmatch(r"(?:weekly-maintainer-|weekly/)[a-zA-Z0-9._/-]+", name)
        and ".." not in name
    )


def lineage(commits, p, cfg):
    """Allow only the enrolled initial commit and our signed continuations."""
    if (
        not commits
        or len(commits) > 4
        or p["commits"] != len(commits)
        or commits[-1]["sha"] != p["head"]["sha"]
    ):
        return False
    expected = cfg.get("existing_drafts", {}).get(str(p["number"]))
    app_id = os.environ.get("MAINTAINER_APP_BOT_ID", "")
    prior = cfg.get("prior_actions_refreshes", {}).get(str(p["number"]))
    repairs = updates = 0
    for i, c in enumerate(commits):
        info = c["commit"]
        if not info["verification"]["verified"]:
            return False
        author = (c["author"] or {}).get("id")
        parents = c["parents"]
        if i == 0:
            if len(parents) != 1:
                return False
            if cfg["suite"] == "native":
                return (
                    len(commits) == 1
                    and author == p["user"]["id"]
                    and "198982749+Copilot@users.noreply.github.com" in info["message"]
                )
            if expected:
                if c["sha"] != expected:
                    return False
            elif author != ACTIONS:
                return False
        elif not parents or parents[0]["sha"] != commits[i - 1]["sha"]:
            return False
        elif len(parents) == 1 and info["message"].splitlines()[0] == FIX:
            if author != ACTIONS:
                return False
            repairs += 1
        elif len(parents) == 2 and info["message"].startswith("Merge "):
            if author != ACTIONS:
                if (
                    not isinstance(author, int)
                    or str(author) != app_id
                    or c["author"].get("type") != "Bot"
                ):
                    return False
                # A reviewed pilot may migrate exactly one prior Actions refresh.
                if updates == 1 and expected and i == 2 and commits[1]["sha"] == prior:
                    if commits[1]["author"]["id"] != ACTIONS:
                        return False
                    continue
            updates += 1
        else:
            return False
    return repairs <= 2 and updates <= 1


def verdict(comments, head):
    for c in comments:
        if c["user"]["id"] != CODEX:
            continue
        text = c["body"].removeprefix("<!-- codex-review-receipt:v1 -->").strip()
        if not re.match(r"Codex Review:\s*Didn't find any major issues\b", text):
            continue
        commits = re.findall(
            r"(?m)^[ \t]*(?:\*\*)?Reviewed commit:(?:\*\*)?[ \t]*`?([0-9a-f]{7,40})`?[ \t]*\r?$",
            text,
        )
        if len(commits) == 1 and head.startswith(commits[0]):
            if commits[0] == head or api(f"commits/{commits[0]}")["sha"] == head:
                return True
    return False


def evidence(p, native):
    n, head = int(p["number"]), p["head"]["sha"]
    checks = api(f"commits/{head}/check-runs?per_page=100")
    statuses = api(f"commits/{head}/status?per_page=100")
    notes = api(f"issues/{n}/comments?per_page=100")
    reviews = api(f"pulls/{n}/reviews?per_page=100")
    inline = api(f"pulls/{n}/comments?per_page=100")
    if (
        checks["total_count"] != len(checks["check_runs"])
        or statuses["total_count"] != len(statuses["statuses"])
        or max(map(len, [reviews, inline, notes])) >= 100
        or any(r["user"]["id"] != CODEX for r in reviews + inline)
        or any(
            r["state"] in {"CHANGES_REQUESTED", "PENDING", "APPROVED"} for r in reviews
        )
        or any(
            c["user"]["type"] == "User" and c["body"].strip() != "@codex review"
            for c in notes
        )
    ):
        return "hold", []
    failed = []
    for c in checks["check_runs"]:
        name = c["name"].rsplit(" / ", 1)[-1]
        if native and name in {"CI", "CodeQL merge check"}:
            continue
        if c["conclusion"] in {"success", "skipped", "neutral"}:
            continue
        if (
            c["app"]["id"] == 15368
            and c["conclusion"] == "failure"
            and re.match(
                r"^(build|test|quality|ci|frontend|backend tests|spaces (?:(?:unit|graph|change-stream) )?tests)(?:[ (/-]|$)",
                name,
                re.I,
            )
        ):
            failed.append(name[:100])
        else:
            return "hold", []
    if any(s["state"] != "success" for s in statuses["statuses"]):
        return "hold", []
    ids = {
        r["id"]
        for r in reviews
        if r["commit_id"] == head
        and r["state"] == "COMMENTED"
        and re.search(
            r"^#{1,6}[ \t]+(?:💡[ \t]+)?Codex Review[ \t]*\r?$", r["body"] or "", re.M
        )
    }
    findings = []
    if inline:
        # Never act on resolved or outdated review threads.
        query = """query($owner:String!,$name:String!,$n:Int!){
        repository(owner:$owner,name:$name){pullRequest(number:$n){
        reviewThreads(first:100){pageInfo{hasNextPage} nodes{
        isResolved isOutdated comments(first:1){nodes{databaseId}}}}}}}"""
        owner, repo = os.environ["GITHUB_REPOSITORY"].split("/")
        data = json.loads(
            subprocess.check_output(
                [
                    "gh",
                    "api",
                    "graphql",
                    "-f",
                    "query=" + query,
                    "-f",
                    "owner=" + owner,
                    "-f",
                    "name=" + repo,
                    "-F",
                    f"n={n}",
                ],
                timeout=35,
            )
        )
        threads = data["data"]["repository"]["pullRequest"]["reviewThreads"]
        if threads["pageInfo"]["hasNextPage"]:
            return "hold", []
        active = {
            t["comments"]["nodes"][0]["databaseId"]
            for t in threads["nodes"]
            if not t["isResolved"] and not t["isOutdated"]
        }
        findings = [
            c["body"][:1800]
            for c in inline
            if c["id"] in active
            and c["commit_id"] == head
            and c["pull_request_review_id"] in ids
        ]
        if len(active) != len(findings):
            return "hold", []
    if failed or findings:
        return "repair", failed + findings
    if native and not any(
        c["app"]["id"] == 15368
        and c["conclusion"] == "success"
        and c["name"] not in {"Dependency review", "guidance-impact"}
        for c in checks["check_runs"]
    ):
        return "validate", []
    if not ids and not verdict(notes, head):
        return "review", []
    if (
        p["mergeable_state"] == "behind"
        and p["mergeable"] is True
        and not inline
        and not reviews
        and any(
            c["app"]["id"] == 15368 and c["conclusion"] == "success"
            for c in checks["check_runs"]
        )
    ):
        return "refresh", []
    return "verified", []


def inspect_draft(n, cfg):
    p = api(f"pulls/{int(n)}")
    if not eligible(p, cfg):
        return None
    commits = api(f"pulls/{int(n)}/commits?per_page=5")
    if not lineage(commits, p, cfg):
        return None
    task, info = evidence(p, cfg["suite"] == "native")
    count = sum(c["commit"]["message"].startswith(FIX) for c in commits)
    if (task == "repair" and count >= 2) or (
        task == "refresh" and any(len(c["parents"]) == 2 for c in commits)
    ):
        task = "hold"
    return p, task, info


def select(cfg, target=None):
    if target:
        return inspect_draft(int(target), cfg)
    pulls = api("pulls?state=open&per_page=100")
    if len(pulls) == 100:
        raise RuntimeError("Incomplete open pull request list")
    for p in sorted(pulls, key=lambda x: x["number"]):
        if eligible(p, cfg):
            result = inspect_draft(p["number"], cfg)
            if result and result[1] not in {"verified", "hold"}:
                return result
    return None


def report(message):
    print(message)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as out:
        print(message, file=out)


if __name__ == "__main__":
    item = select(profile())
    report("## Existing draft follow-up")
    if item:
        p, task, _ = item
        report(
            f"Priority: {task} draft #{p['number']} at `{p['head']['sha']}`. Follow .github/weekly/README.md."
        )
    else:
        report("No eligible draft action.")
