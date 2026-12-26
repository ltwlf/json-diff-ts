"""Reconcile at most one fully checked, signed, Dependabot npm update."""

import json
import os
import re
import subprocess

REPO = "ltwlf/json-diff-ts"
BOT = 49699333
VERSION = r"(?:0|[1-9][0-9]*)"
RELEASE = rf"{VERSION}\.{VERSION}\.{VERSION}"
NAME = r"[@a-zA-Z0-9_./-]+"
RECORD = re.compile(
    rf"""- dependency-name: (?P<quote>["']?)(?P<name>{NAME})(?P=quote)\n"""
    rf"  dependency-version: (?P<version>{RELEASE})\n"
    r"  dependency-type: (?:direct:development|direct:production|indirect)\n"
    r"(?:  update-type: version-update:semver-(?P<kind>minor|patch)\n)?"
    rf"(?:  dependency-group: {NAME}\n)?"
)


def routine_update(message):
    # Accept only Dependabot's specific signed trailer, never editable PR text.
    body, sep, trailer = message.partition("\n---\nupdated-dependencies:\n")
    records, end, signature = trailer.partition("\n...\n")
    if (
        body.count("updated-dependencies:")
        or not sep
        or not end
        or signature.strip() != "Signed-off-by: dependabot[bot] <support@github.com>"
    ):
        return False
    remaining = records + "\n"
    seen = set()
    while remaining:
        record = RECORD.match(remaining)
        if not record or record["name"] in seen:
            return False
        name, version = re.escape(record["name"]), re.escape(record["version"])
        # Some single updates lack update-type. Require the exact signed old/new pair in every case.
        lines = re.findall(
            rf"^(?:Updates `{name}`|Bumps \[{name}\]\([^)\n]+\)) from ({RELEASE}) to {version}\.?$",
            body,
            re.M,
        )
        if len(lines) != 1:
            return False
        old_major, old_minor, old_patch = map(int, lines[0].split("."))
        major, minor, patch = map(int, record["version"].split("."))
        if major != old_major or (minor, patch) <= (old_minor, old_patch):
            return False
        kind = "minor" if minor > old_minor else "patch"
        if record["kind"] not in (None, kind):
            return False
        seen.add(record["name"])
        remaining = remaining[record.end() :]
    # Each unique trailer entry already matched exactly one distinct sentence.
    # Count the reverse direction too, including malformed or conflicting versions.
    sentences = sum(line.lstrip().startswith(("Updates ", "Bumps [")) for line in body.splitlines())
    return bool(seen) and sentences == len(seen)


def api(path, *args):
    return json.loads(subprocess.check_output(["gh", "api", f"repos/{REPO}/{path}", *args], timeout=30))


def candidate(pr):
    return (
        pr["state"] == "open"
        and not pr["draft"]
        and pr["user"]["id"] == BOT
        and pr["base"]["ref"] == "master"
        and pr["base"]["repo"]["full_name"] == REPO
        and (pr["head"]["repo"] or {}).get("id") == pr["base"]["repo"]["id"]
        and pr["head"]["ref"].startswith("dependabot/npm_and_yarn/")
    )


def review_and_checks_clear(number, head):
    query = """
    query($number: Int!) {
      repository(owner: "ltwlf", name: "json-diff-ts") {
        pullRequest(number: $number) {
          headRefOid reviewDecision
          reviewThreads(first: 100) { nodes { isResolved } pageInfo { hasNextPage } }
          commits(last: 1) { nodes { commit { oid statusCheckRollup { state } } } }
        }
      }
    }
    """
    raw = subprocess.check_output(
        ["gh", "api", "graphql", "-f", f"query={query}", "-F", f"number={number}"], timeout=30
    )
    response = json.loads(raw)
    if response.get("errors"):
        return False
    pr = response["data"]["repository"]["pullRequest"]
    commit = pr["commits"]["nodes"][0]["commit"]
    threads = pr["reviewThreads"]
    return (
        pr["headRefOid"] == commit["oid"] == head
        and (commit["statusCheckRollup"] or {}).get("state") == "SUCCESS"
        and pr["reviewDecision"] in (None, "APPROVED")
        and not threads["pageInfo"]["hasNextPage"]
        and all(t["isResolved"] for t in threads["nodes"])
    )


STALE = "waiting for a fresh signed Dependabot commit"


def refresh_pending(number, head):
    pages = api(f"issues/{number}/comments?per_page=100", "--paginate", "--slurp")
    marker = f"<!-- npm-refresh:{head} -->"
    return any(c["user"]["id"] == 41898282 and marker in c["body"] for page in pages for c in page)


def decision(number, head):
    pr = api(f"pulls/{number}")
    if not candidate(pr) or pr["head"]["sha"] != head or pr["commits"] != 1:
        return "changed PR or extra commits"
    commit = api(f"commits/{head}")
    if (
        commit["sha"] != head
        or (commit["author"] or {}).get("id") != BOT
        or commit["commit"]["verification"]["verified"] is not True
    ):
        return "unverified commit"
    if not routine_update(commit["commit"]["message"]):
        return "unverified version change"
    files = commit.get("files", [])
    if (
        not files
        or any(
            f["status"] != "modified" or f["filename"] not in {"package.json", "package-lock.json"}
            for f in files
        )
        or len(files) != pr["changed_files"]
    ):
        return "unexpected or incomplete npm diff"
    if pr["mergeable_state"] == "behind" and len(commit["parents"]) == 1:
        return STALE
    if pr["mergeable_state"] != "clean" or pr["mergeable"] is not True:
        return "waiting for branch protection"
    if [p["sha"] for p in commit["parents"]] != [api("commits/master")["sha"]]:
        return "needs an up-to-date base"
    if not review_and_checks_clear(number, head):
        return "waiting for checks or review"
    return None


def reconcile(apply=False):
    refresh = None
    for pr in api("pulls?state=open&base=master&per_page=100"):
        if not candidate(pr):
            continue
        number, head = pr["number"], pr["head"]["sha"]
        reason = decision(number, head)
        print(f"#{number} {head[:10]}: {reason or 'eligible'}")
        if apply and reason == STALE and refresh is None and not refresh_pending(number, head):
            refresh = number, head
        if apply and not reason and decision(number, head) is None:
            result = api(
                f"pulls/{number}/merge", "--method", "PUT", "-f", f"sha={head}", "-f", "merge_method=squash"
            )
            if result.get("merged") is not True:
                raise RuntimeError(f"GitHub declined merge of #{number}")
            print(f"Merged #{number} at {result['sha']}")
            return

    # Prefer merging a current PR. Let Dependabot produce a new signed commit
    # and trigger normal PR CI. Never push a merge commit to a bot branch.
    if refresh:
        number, head = refresh
        if not refresh_pending(number, head) and decision(number, head) == STALE:
            body = f"@dependabot rebase\n\n<!-- npm-refresh:{head} -->"
            api(f"issues/{number}/comments", "--method", "POST", "-f", f"body={body}")
            print(f"Requested refresh of #{number} at {head[:10]}")


if __name__ == "__main__":
    reconcile(os.environ.get("APPLY") == "true")
