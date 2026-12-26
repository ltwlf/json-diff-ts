"""Publish only the selected, still untouched question's answer."""

import json
import os
import re
import sys
import subprocess
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import choose


def prepare(selected, items):
    match = re.fullmatch(r"answer issue #(\d+) at [0-9TZ:-]+", selected)
    if not match or len(items) != 1 or items[0]["type"] != "answer_question":
        return None
    content = items[0]["message"].strip()
    if (
        not 30 <= len(content) <= 1100
        or re.search(r"https?://|www\.|@|[<>\[\]#]|\]\(|::|github\.com", content, re.I)
        or choose.SENSITIVE.search(content)
    ):
        return None
    evidence = items[0]["reference"]
    if (
        not re.fullmatch(
            r"(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-]+\.(?:md|py|tsx?)", evidence
        )
        or not Path(evidence).is_file()
        or Path(evidence).is_symlink()
    ):
        return None
    path = f"issues/{int(match[1])}"
    issue = choose.api(path)
    if choose.choose_issue([issue], []) != selected or choose.api(path + "/comments"):
        return None
    link = f"https://github.com/{os.environ['GITHUB_REPOSITORY']}"
    return (
        path + "/comments",
        f"{content}\n\n[Reference]({link}/blob/{os.environ['GITHUB_SHA']}/{evidence}) · [Automated answer]({link}/actions/runs/{os.environ['GITHUB_RUN_ID']})",
    )


if __name__ == "__main__":
    config = json.loads(Path(__file__).with_name("profile.json").read_text())
    if (
        os.environ.get("GH_AW_DETECTION_CONCLUSION") != "success"
        or os.environ["GITHUB_EVENT_NAME"] != "schedule"
        or os.environ["GITHUB_RUN_ATTEMPT"] != "1"
        or os.environ["GITHUB_REF"] != "refs/heads/" + config["branch"]
        or config["repo"] != os.environ["GITHUB_REPOSITORY"]
        or choose.api("commits/" + config["branch"])["sha"] != os.environ["GITHUB_SHA"]
    ):
        raise SystemExit("Changed repository, base or trigger")
    selected = (
        Path(os.environ["RUNNER_TEMP"]) / "question" / "selected-question.txt"
    ).read_text()
    result = prepare(
        selected,
        json.loads(Path(os.environ["GH_AW_AGENT_OUTPUT"]).read_text())["items"],
    )
    if result:
        path, message = result
        subprocess.run(
            [
                "gh",
                "api",
                "repos/" + config["repo"] + "/" + path,
                "--input",
                "-",
                "--silent",
            ],
            input=json.dumps({"body": message}),
            text=True,
            check=True,
        )
    else:
        print("No matching unanswered question or invalid answer. Skipped.")
