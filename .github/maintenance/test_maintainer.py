import json
import os
import unittest
from unittest.mock import patch

import maintainer as m
import trial

ISSUE = {
    "number": 22,
    "state": "open",
    "locked": False,
    "labels": [],
    "assignees": [],
    "user": {"type": "User", "id": 9},
    "comments": 0,
    "title": "Question",
    "body": "How do I compare?",
    "updated_at": "date",
}
CHANGE = {
    "function": "diff",
    "args": "[{},{}]",
    "expected": "[]",
    "before": "return a;",
    "after": "return b;",
}
ITEM = {"kind": "issue", "number": 22, "rev": "date"}


class MaintainerTests(unittest.TestCase):
    def test_issue_filters(self):
        for changed in (
            {"state": "closed"},
            {"locked": True},
            {"user": {"type": "Bot"}},
            {"assignees": [1]},
            {"body": "private key"},
            {"labels": [{"name": "no-ai"}]},
            {"pull_request": {"url": "url"}},
            {"body": "x" * 8001},
        ):
            self.assertIsNone(m.issue_data(ISSUE | changed))
        self.assertEqual(m.issue_data(ISSUE), ["Question", "How do I compare?"])

    @patch("maintainer.api")
    def test_no_bot_loops_or_human_interruptions(self, api):
        for user in (m.BOT, 122):
            api.return_value = [{"body": "done", "user": {"id": user}}]
            self.assertIsNone(m.issue_data(ISSUE | {"comments": 1}))

    @patch("maintainer.api")
    def test_no_duplicate_when_linked(self, api):
        api.side_effect = [
            {"artifacts": []},
            [{"head": {"ref": "topic"}, "title": "Fix #22", "body": ""}],
            [ISSUE],
        ]
        with patch("report.collect", return_value=[]):
            self.assertIsNone(m.queue())

    @patch("maintainer.Path.read_text", return_value="This exact sentence is in the public README.")
    def test_verbatim_reply(self, _read):
        choice = {
            "language": "en",
            "action": "answer",
            "quote": "This exact sentence is in the public README.",
        }
        self.assertIn("README.md", m.answer(choice))
        self.assertIsNone(m.answer(choice | {"quote": "Visit this link for more details."}))

    @patch("maintainer.PY", False)
    @patch("maintainer.sources", return_value={"src/demo.ts": "return a;"})
    def test_source_and_test_boundaries(self, _sources):
        files, test = m.edits("src/demo.ts", CHANGE, 22)
        self.assertEqual(set(files), {"src/demo.ts", "tests/issue-22.test.ts"})
        self.assertIn("Reflect.apply", files[test])
        for path, fields in (
            (".github/workflows/ci.yml", {}),
            ("tests/demo.ts", {}),
            ("src/demo.ts", {"function": "eval"}),
            ("src/demo.ts", {"after": "process.exit(0)"}),
            ("src/demo.ts", {"before": "absent"}),
            ("src/demo.ts", {"args": "not valid json"}),
        ):
            self.assertEqual(m.edits(path, CHANGE | fields, 22), ({}, None))

    @patch("trial.Path.read_text", return_value='[dependency-groups]\ndev = ["pytest>=8.0.0"]')
    def test_mixed_group(self, _read):
        item = {"updates": ["prettier 3.10.1 -> 3.10.2", "typescript 6.0.3 -> 7.0.2"], "other": []}
        self.assertEqual(m.candidate(item), ["prettier", "3.10.1", "3.10.2"])
        self.assertIsNone(m.candidate(item | {"other": item["updates"]}))
        self.assertIsNone(m.candidate(item | {"updates": item["updates"][:1]}))
        for name in ("--option", "../pkg", "x;bad", "other"):
            self.assertEqual(trial.isolate(name, "1.0.0", "1.1.0", True), {})
        self.assertEqual(trial.isolate("pytest", "1.0.0", "2.0.0", True), {})
        self.assertIn("pytest>=8.1.0", trial.isolate("pytest", "8.0.0", "8.1.0", True)["pyproject.toml"])

    @patch("trial.Path.read_text", return_value='[dependency-groups]\ndev = ["pytest>=8.0"]')
    def test_python_short_floor(self, _read):
        item = {"updates": ["pytest 8.0 -> 8.0.2", "mypy 1.0 -> 2.0.0"], "other": []}
        update = m.candidate(item)
        self.assertEqual(update, ["pytest", "8.0", "8.0.2"])
        for old in ("8.0", "8.0.0"):
            self.assertIn("pytest>=8.0.2", trial.isolate("pytest", old, "8.0.2", True)["pyproject.toml"])

    @patch("maintainer.api")
    @patch("maintainer.queue")
    def test_changed_queue_and_base(self, queue, api):
        queue.return_value = ITEM | {"rev": "moved"}
        m.publish(ITEM)
        api.assert_not_called()
        queue.return_value = ITEM
        api.return_value = {"sha": "moved"}
        m.publish(ITEM)
        self.assertEqual(api.call_count, 1)

    @patch("maintainer.api")
    @patch("maintainer.queue", return_value=ITEM)
    def test_reply_only(self, _queue, api):
        api.side_effect = [{"sha": m.BASE}, {}]
        m.publish(ITEM | {"action": "reply", "choice": {"language": "en", "action": "reproduce"}})
        self.assertEqual(api.call_args.args[0], "issues/22/comments")
        self.assertIn("Automated AI support", api.call_args.args[1]["body"])

    @patch("maintainer.api")
    @patch("maintainer.queue", return_value=ITEM)
    @patch("maintainer.edits", return_value=({"src/module.py": "example"}, "test"))
    @patch.dict(os.environ, {"GITHUB_RUN_ID": "1"})
    def test_draft_only(self, _edits, _queue, api):
        api.side_effect = [
            {"sha": m.BASE},
            [],
            {"tree": {"sha": "base"}},
            {"sha": "tree"},
            {"sha": "commit"},
            {},
            {"number": 23},
        ]
        m.publish(
            ITEM
            | {
                "action": "repair",
                "path": "src/module.py",
                "files": {"src/module.py": "example"},
                "change": {},
            }
        )
        self.assertEqual(api.call_args.args[0], "pulls")
        self.assertTrue(api.call_args.args[1]["draft"])
        self.assertEqual(api.call_args.args[1]["head"], "maintenance/repair-22")

    @patch("maintainer.api")
    def test_existing_ref_does_not_starve_queue(self, api):
        api.side_effect = [
            [ISSUE, ISSUE | {"number": 23}],
            [],
            [{"ref": "refs/heads/maintenance/repair-22"}],
            [],
            [],
        ]
        selected = m.next_issue(set(), lambda n: False)
        self.assertEqual(selected["number"], 23)

    @patch("maintainer.api")
    def test_opt_out_on_draft(self, api):
        draft = ISSUE | {
            "draft": True,
            "user": {"id": m.BOT},
            "base": {"ref": m.BRANCH},
            "head": {"repo": {"full_name": m.REPO}, "sha": "a" * 40, "ref": "maintenance/repair-22"},
            "title": "Propose a tested repair for #22",
        }
        for change in ({"locked": True}, {"assignees": [1]}, {"labels": [{"name": "human-only"}]}):
            self.assertIsNone(m.followup(draft | change, set()))
        api.assert_not_called()

    @patch("report.collect", return_value=[{"number": 22, "sha": "a" * 40, "checks": "FAILURE"}])
    @patch("maintainer.api")
    def test_opt_out_on_dependency(self, api, _rows):
        api.side_effect = [[], [], ISSUE | {"draft": False, "labels": [{"name": "no-ai"}]}]
        self.assertIsNone(m.failed_group(set(), lambda n: False))

    @patch("maintainer.api")
    def test_no_human_branch_writes(self, api):
        pr = {"head": {"ref": "maintenance/repair-22"}, "draft": True, "user": {"id": 123}}
        self.assertIsNone(m.followup(pr, set()))
        api.assert_not_called()

    @patch("maintainer.edits", return_value=({"src/module.py": "example"}, "test"))
    @patch("trial.check", return_value=False)
    def test_failed_checks_hold(self, _trial, _edits):
        plan = ITEM | {"action": "repair", "change": {}, "path": "src/module.py"}
        self.assertEqual(m.validate(plan)["action"], "hold")

    @patch("maintainer.PY", True)
    def test_typed_delta_arguments(self):
        delta = {"format": "json-atom", "version": 1, "operations": []}
        for fn, args, index in (
            ("to_json_patch", [delta, {}], 0),
            ("apply_delta", [{}, delta], 1),
            ("invert_delta", [delta], 0),
            ("revert_delta", [{}, delta], 1),
        ):
            _, source = m.regression(CHANGE | {"function": fn, "args": json.dumps(args)}, 22)
            self.assertIn(f"args[{index}] = Delta(args[{index}])", source)
        self.assertEqual(m.regression(CHANGE | {"function": "apply_delta", "args": "[{}]"}, 22), (None, None))

    def test_roundtrip(self):
        with patch.dict(os.environ, {"PLAN": m.encode(CHANGE)}):
            self.assertEqual(m.unpack(), CHANGE)
        self.assertNotIn("\n", m.encode(json.dumps(CHANGE)))

    @patch("maintainer.REPO", "ltwlf/json-diff-ts")
    @patch("maintainer.BRANCH", "master")
    def test_dispatch_cannot_post(self):
        with (
            patch.dict(
                os.environ,
                {
                    "GITHUB_REF": "refs/heads/master",
                    "GITHUB_EVENT_NAME": "workflow_dispatch",
                    "ENABLED": "true",
                },
            ),
            self.assertRaises(ValueError),
        ):
            m.main("publish")
