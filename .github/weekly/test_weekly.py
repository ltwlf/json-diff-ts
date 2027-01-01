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
    @patch("choose.api")
    def test_json_diff_features_require_current_owner_label_even_for_external_reporters(self, api):
        issue = ITEM | dict(author_association="NONE", comments=2)
        choose_feature = lambda value: choose.choose_issue([value], [], approve_feature=choose.owner_feature_approval)
        self.assertIsNone(choose_feature(issue))
        self.assertIsNone(choose_feature(issue | dict(title="Feature request for broken UI", labels=[{"name": "bug"}])))
        api.assert_not_called()
        issue = issue | dict(labels=[{"name": choose.FEATURE_APPROVAL}])
        label = dict(id=14, event="labeled", actor={"id": choose.JSON_DIFF_OWNER},
                     created_at="2026-01-02T03:04:06Z", label={"name": choose.FEATURE_APPROVAL})
        api.return_value = [label]
        self.assertEqual(choose_feature(issue), "feature issue #4")
        self.assertIsNone(choose_feature(issue | dict(updated_at="2026-01-02T03:04:07Z")))
        api.return_value = [label, label | dict(id=15, event="unlabeled")]
        self.assertIsNone(choose_feature(issue))
        api.return_value = [label | dict(actor={"id": 12})]
        self.assertIsNone(choose_feature(issue))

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
        run = failure["check_runs"][0]
        for name, expected in (
            ("CI", False),
            ("Backend tests (web-api)", True),
            ("SPACES tests", True),
            ("spaces-unit / hosted / SPACES unit tests (1)", True),
            ("frontend-unit / hosted / Frontend unit tests (2)", True),
            ("spaces-unit / spot / SPACES unit tests (Spot, 3) [isolated]", True),
            ("spaces-graph / hosted / SPACES graph tests (1)", True),
            ("eomi-cli / hosted / LYKOMI Shell (Linux, 1)", True),
            ("frontend-unit / hosted / validate", False),
        ):
            api.side_effect = [{"check_runs": [run | {"name": name}]}, [commit]]
            self.assertEqual(
                bool(choose.failed_update([BOT_PR], REPO, "main", native=True)),
                expected,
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
        api.side_effect = [
            {"sha": "base"},
            [BOT_PR | dict(title="Add counter")],
            [],
            [],
        ]
        self.assertIsNone(choose.assignment(CONF))
        api.side_effect = [{"sha": "other"}]
        self.assertIsNone(choose.assignment(CONF))
        api.side_effect = [
            {"sha": "base"},
            [],
            [BOT_PR | dict(user={"id": choose.ACTIONS}, title="[weekly] pending")],
        ]
        self.assertIsNone(choose.assignment(CONF))

        repair = BOT_PR | {
            "head": BOT_PR["head"] | {"ref": "maintenance/framework-core-1.0"}
        }
        api.side_effect = [{"sha": "base"}, [], [BOT_PR, repair]]
        self.assertIsNone(choose.assignment(CONF | {"suite": "native"}))

    @patch("choose.attempts", return_value={})
    @patch("choose.assignment", return_value="feature counter")
    def test_no_inference_on_dispatch_retry_or_disabled(self, assign, attempts):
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
                    RUNNER_TEMP=folder,
                    ENABLED=enabled,
                    CREDIT_STATUS="under_budget",
                    CREDIT_EXCEEDED="false",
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
        full = [BOT_PR | dict(title="Other")] * 100
        api.side_effect = [
            full,
            [BOT_PR | dict(title="Dismissed COUNTER", state="closed")],
        ]
        seen = {}
        choose.proposals(CONF, seen)
        self.assertEqual(seen, {"feature-counter": "PR #4 (closed)"})
        self.assertIn("page=2", api.call_args.args[0])
        api.side_effect = [full] * 100
        with self.assertRaises(RuntimeError):
            choose.proposals(CONF, {})

    @patch("choose.api")
    def test_prefer_integrations_and_ignore_dismissed_forks(self, api):
        head = BOT_PR["head"] | dict(ref="copilot/queue")
        proposal = BOT_PR | dict(
            title="Add counter", body="Refs #4", head=head, state="closed"
        )
        fork = proposal | dict(head=head | dict(repo={"full_name": "another/fork"}))
        api.return_value = [fork]
        seen = {}
        choose.proposals(CONF, seen)
        self.assertEqual(seen, {})
        api.return_value = [fork | dict(merged_at="today")]
        choose.proposals(CONF, seen)
        self.assertEqual(seen, {"feature-counter": "PR #4 (merged)"})
        merged = proposal | dict(number=10, merged_at="today")
        for history in (
            [proposal, merged],
            [merged, proposal],
            [merged, proposal | dict(state="open")],
        ):
            api.return_value = history
            seen = {}
            choose.proposals(CONF, seen)
            self.assertEqual(
                seen,
                {"feature-counter": "PR #10 (merged)", "issue-4": "PR #10 (merged)"},
            )

    @patch("choose.api")
    def test_issue_evidence(self, api):
        head = BOT_PR["head"] | dict(ref="copilot/queue")
        proposal = BOT_PR | dict(title="Fixes #4", head=head, merged_at="today")
        api.side_effect = [[proposal | dict(head=head | dict(repo=None))], [proposal]]
        seen = {}
        choose.proposals(CONF, seen)
        self.assertFalse(seen)
        choose.proposals(CONF, seen)
        self.assertEqual(seen, {"issue-4": "PR #4 (merged)"})
        self.assertEqual(
            choose.choose_issue([ITEM, ITEM | dict(number=5)], [], seen),
            "feature issue #5",
        )

    @patch("choose.api")
    def test_non_closing_issue_references(self, api):
        proposal = BOT_PR | dict(
            head=BOT_PR["head"] | dict(ref="copilot/queue"),
            title="Repair",
            state="closed",
        )
        for text in (
            "Refs #4",
            "Fix #4",
            "See #4",
            "https://github.com/example/demo/issues/4",
            "example/demo#4",
        ):
            api.return_value = [
                proposal
                | dict(
                    body=text
                    + " unrelated/demo#8 https://github.com/other/demo/issues/7"
                )
            ]
            seen = {}
            choose.proposals(CONF, seen)
            self.assertEqual(seen, {"issue-4": "PR #4 (closed)"})

    @patch("choose.api")
    def test_only_scheduled_local_markers(self, api):
        run = dict(
            id=14,
            event="schedule",
            head_repository=dict(full_name=REPO),
            head_branch="main",
            conclusion="failure",
        )
        artifact = dict(name="weekly-attempt-feature-counter", expired=False)
        api.side_effect = [
            dict(
                workflow_runs=[
                    run | dict(event="workflow_dispatch"),
                    run | dict(head_branch="other"),
                    run | dict(head_repository=None),
                    run,
                ]
            ),
            dict(
                total_count=3,
                artifacts=[
                    artifact,
                    artifact | dict(name="weekly-attempt-issue-4", expired=True),
                    artifact | dict(name="weekly-attempt-issue-6\ntext"),
                ],
            ),
        ]
        self.assertEqual(choose.attempts(CONF), {"feature-counter": "run 14 (failure)"})
        self.assertEqual(api.call_count, 2)
        self.assertEqual(choose.attempts(CONF | dict(suite="native")), {})

    @patch.dict(os.environ, GITHUB_SHA="base")
    @patch("choose.api")
    def test_skip_attempts_and_retired_tasks(self, api):
        api.side_effect = [{"sha": "base"}, [], [], []]
        config = CONF | dict(
            features={"counter": "", "voice": "", "next": ""}, retired=["feature-voice"]
        )
        self.assertEqual(
            choose.assignment(config, {"feature-counter": "run 14"}), "feature next"
        )
        api.reset_mock()
        sha = BOT_PR["head"]["sha"]
        task = f"repair compatibility for Dependabot PR #4 at {sha}"
        self.assertIsNone(
            choose.failed_update([BOT_PR], REPO, "main", seen={choose.task_key(task)})
        )
        api.assert_not_called()
        self.assertEqual(
            choose.task_key("answer issue #5 at 2026-01-02T03:04:05Z"), "issue-5"
        )
        with self.assertRaises(ValueError):
            choose.task_key("feature other\nextra")


class ProtocolCases(unittest.TestCase):
    @patch("choose.api")
    def test_closed_protocol_draft(self, api):
        revision = "a" * 40
        head = BOT_PR["head"] | dict(ref="weekly/task")
        proposal = BOT_PR | dict(
            head=head,
            title="[weekly] Protocol " + revision,
            state="closed",
            user={"id": choose.ACTIONS},
        )
        api.return_value = [proposal]
        seen = {}
        choose.proposals(CONF, seen)
        self.assertIn("protocol-" + revision, seen)
        api.return_value = [
            proposal | dict(head=head | dict(repo={"full_name": "another/fork"}))
        ]
        seen = {}
        choose.proposals(CONF, seen)
        self.assertEqual(seen, {})

    @patch.dict(os.environ, GITHUB_SHA="base")
    @patch("choose.api")
    def test_dispatch_and_history(self, api):
        task = "repair protocol " + "c" * 40 + " case unicode-replace"
        with patch.dict(os.environ, PROTOCOL_TASK=task):
            api.side_effect = [{"sha": "base"}, [], []] * 2 + [[]]
            self.assertEqual(choose.assignment(CONF), task)
            self.assertEqual(
                choose.assignment(CONF, {choose.task_key(task): "reserved"}),
                "feature counter",
            )
        with self.assertRaises(ValueError):
            choose.task_key(task + "\nother")
