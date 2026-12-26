import os
import unittest
from unittest.mock import patch
from pathlib import Path
import tempfile
import json

import choose

ITEM = dict(
    number=4,
    updated_at="2026-01-02T03:04:05Z",
    title="Add a counter",
    body="",
    labels=[{"name": "enhancement"}],
    comments=0,
    user={"type": "User", "id": 11},
    author_association="MEMBER",
    locked=False,
    assignees=[],
    state="open",
)
REPO = "example/demo"
BOT_PR = ITEM | dict(
    user={"id": choose.BOT},
    draft=False,
    base={"ref": "main"},
    head={
        "sha": "a" * 40,
        "ref": "dependabot/npm_and_yarn/tool",
        "repo": {"full_name": REPO},
    },
)
CONF = dict(
    suite="python",
    repo=REPO,
    branch="main",
    features={"counter": "Count operations"},
    issues=True,
)


class Selection(unittest.TestCase):
    def test_priority(self):
        bug = ITEM | dict(number=5, labels=[{"name": "bug"}])
        question = ITEM | dict(number=6, labels=[{"name": "question"}])
        self.assertEqual(choose.choose_issue([ITEM, question, bug], []), "fix issue #5")
        self.assertEqual(
            choose.choose_issue([ITEM, question], []),
            "answer issue #6 at 2026-01-02T03:04:05Z",
        )
        self.assertEqual(choose.choose_issue([ITEM], []), "feature issue #4")
        self.assertIsNone(choose.choose_issue([ITEM], [{"title": "Fix #4"}]))

    def test_exact_issue_references(self):
        for ref in ("#4", "/issues/4"):
            pr = {"title": "Already linked", "body": "See " + ref}
            self.assertIsNone(choose.choose_issue([ITEM], [pr]))
            pr["body"] += "0"
            self.assertEqual(choose.choose_issue([ITEM], [pr]), "feature issue #4")

    def test_reservations(self):
        for delta in (
            dict(author_association="NONE"),
            dict(locked=True),
            dict(assignees=[1]),
            dict(comments=1),
            dict(body="password reset"),
            dict(labels=[{"name": "no-ai"}]),
            dict(pull_request={}),
        ):
            self.assertIsNone(choose.choose_issue([ITEM | delta], []))

    @patch("choose.api")
    def test_signed_failure_only(self, api):
        failure = {
            "check_runs": [
                dict(
                    name="build-and-test (22)", app={"id": 15368}, conclusion="failure"
                )
            ]
        }
        for verified in (False, True):
            commit = dict(
                sha=BOT_PR["head"]["sha"],
                author={"id": choose.BOT},
                commit={
                    "verification": {"verified": verified},
                    "message": "Bump\n---\nupdated-dependencies:\n- dependency-name: tool\n  update-type: version-update:semver-patch\n...\n",
                },
            )
            api.side_effect = [failure, [commit]]
            self.assertEqual(
                bool(choose.failed_update([BOT_PR], REPO, "main")), verified
            )
        commit["commit"]["message"] = commit["commit"]["message"].replace(
            "semver-patch", "semver-major"
        )
        api.side_effect = [failure, [commit]]
        self.assertIsNone(choose.failed_update([BOT_PR], REPO, "main"))
        api.reset_mock()
        for delta in (
            dict(user={"id": 1}),
            dict(draft=True),
            dict(head=BOT_PR["head"] | {"repo": None}),
        ):
            self.assertIsNone(choose.failed_update([BOT_PR | delta], REPO, "main"))
        api.assert_not_called()

    @patch.dict(os.environ, GITHUB_SHA="base")
    @patch("choose.api")
    def test_duplicate_and_base_change(self, api):
        api.side_effect = [{"sha": "base"}, [], [], []]
        self.assertEqual(choose.assignment(CONF), "feature counter")
        api.side_effect = [{"sha": "base"}, [], [], [dict(title="Add counter")]]
        self.assertIsNone(choose.assignment(CONF))
        api.side_effect = [{"sha": "other"}]
        self.assertIsNone(choose.assignment(CONF))
        api.side_effect = [
            {"sha": "base"},
            [BOT_PR | dict(user={"id": choose.ACTIONS}, title="[weekly] pending")],
        ]
        self.assertIsNone(choose.assignment(CONF))

    @patch("choose.assignment", return_value="feature counter")
    def test_no_inference_on_dispatch_retry_or_disabled(self, assign):
        profile = (
            json.loads(Path(__file__).with_name("profile.json").read_text())
            if Path(__file__).with_name("profile.json").exists()
            else CONF
        )
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(choose, "__file__", str(Path(folder) / "choose.py")),
        ):
            root = Path(folder)
            (root / "profile.json").write_text(json.dumps(profile))
            for event, attempt, enabled, expected in (
                ("schedule", "1", "true", "yes"),
                ("schedule", "2", "true", "no"),
                ("schedule", "1", "false", "no"),
                ("workflow_dispatch", "1", "true", "no"),
            ):
                out = root / "output"
                out.write_text("")
                with patch.dict(
                    os.environ,
                    GITHUB_REPOSITORY=profile["repo"],
                    GITHUB_REF="refs/heads/" + profile["branch"],
                    GITHUB_STEP_SUMMARY=str(root / "summary"),
                    GITHUB_OUTPUT=str(out),
                    ENABLED=enabled,
                    GITHUB_EVENT_NAME=event,
                    GITHUB_RUN_ATTEMPT=attempt,
                ):
                    choose.main()
                    self.assertIn(
                        "go="
                        + ("no" if profile["suite"] == "native" else expected)
                        + "\n",
                        out.read_text(),
                    )

    @patch.dict(os.environ, GITHUB_REPOSITORY=REPO, GH_TOKEN="test")
    @patch("choose.HTTPSConnection")
    def test_api_routes(self, client):
        for path in ("../other", "//other", "issues/1\n", "issues/1 with spaces"):
            with self.assertRaises(ValueError):
                choose.api(path)
        with self.assertRaises(ValueError):
            choose.api("issues/1", message="no")
        client.assert_not_called()
        response = client.return_value.getresponse.return_value
        response.read.return_value = b"{}"
        for path, body, status in (
            ("issues/1", None, 200),
            ("issues/1/comments", "ok", 201),
        ):
            response.status = status
            self.assertEqual(choose.api(path, message=body), {})
            client.assert_called_with("api.github.com", timeout=45)
            self.assertEqual(
                client.return_value.request.call_args.args[1],
                "/repos/example/demo/" + path,
            )
        response.status = 302
        with self.assertRaises(RuntimeError):
            choose.api("issues/1")

    @patch("choose.api")
    def test_feature_history(self, api):
        full = [dict(title="Other")] * 100
        api.side_effect = [full, [dict(title="Dismissed COUNTER")]]
        self.assertEqual(choose.unproposed(["counter", "next"]), "feature next")
        self.assertIn("page=2", api.call_args.args[0])
        api.side_effect = [full] * 100
        self.assertIsNone(choose.unproposed(["counter"]))
