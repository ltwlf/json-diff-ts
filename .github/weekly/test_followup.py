import os
import json
import unittest
from unittest.mock import patch
import followup as follow
from test_draft import CFG, PR, HEAD

FILES = {"src/a.ts": (b"return false;", False), "tests/a.test.ts": (b"test A", False)}
FIXES = [
    dict(path="src/a.ts", old="false", new="true"),
    dict(
        path="tests/a.test.ts",
        old="test A",
        new="test A\nit('regression', () => expect(true).toBe(true))",
    ),
]


class FollowUp(unittest.TestCase):
    def test_exact_edits(self):
        after = follow.edits(FILES, FIXES, "npm")
        self.assertEqual(after["src/a.ts"][0], b"return true;")
        self.assertNotEqual(follow.fingerprint(after), follow.fingerprint(FILES))
        for value in (
            [],
            FIXES[:1],
            FIXES[1:],
            [FIXES[0], FIXES[1] | dict(new="//test A")],
            [FIXES[0], FIXES[1] | dict(new="test A\n// dummy")],
            [FIXES[1] | dict(new="test B")],
            [FIXES[1] | dict(new="test A.skip")],
            [FIXES[0] | dict(path=".github/workflows/ci.yml"), FIXES[1]],
            [FIXES[0] | dict(old="absent"), FIXES[1]],
        ):
            with self.assertRaises(ValueError):
                follow.edits(FILES, value, "npm")

    @patch.dict(
        os.environ, GITHUB_EVENT_PATH="event", GITHUB_SHA=HEAD, GITHUB_RUN_ATTEMPT="1"
    )
    @patch("followup.Path.read_text")
    @patch("draft.api")
    def test_budget(self, api, read):
        event = dict(
            event="schedule",
            run_attempt=1,
            conclusion="success",
            head_branch="main",
            head_repository=dict(full_name=CFG["repo"]),
            path=".github/workflows/weekly-maintainer.lock.yml",
            head_sha=HEAD,
            id=44,
        )
        read.return_value = json.dumps(dict(workflow_run=event))
        for state in ("success", "cancelled", "failure", "skipped"):
            api.return_value = dict(
                total_count=2,
                jobs=[
                    dict(
                        name="choose",
                        conclusion="success",
                        steps=[
                            dict(
                                name="Confirm unused weekly budget",
                                conclusion="success",
                            )
                        ],
                    ),
                    dict(name="agent", conclusion=state),
                ],
            )
            self.assertEqual(follow.unused_slot(CFG), state == "skipped")
        step = api.return_value["jobs"][0]["steps"][0]
        step["conclusion"] = "skipped"
        self.assertFalse(follow.unused_slot(CFG))
        step["conclusion"] = "success"
        for field in [
            dict(run_attempt=2),
            dict(head_branch="other"),
            dict(event="workflow_dispatch"),
            dict(head_sha="b" * 40),
            dict(head_repository=dict(full_name="a/b")),
        ]:
            read.return_value = json.dumps(dict(workflow_run=event | field))
            self.assertFalse(follow.unused_slot(CFG))

    @patch.dict(
        os.environ,
        GITHUB_EVENT_NAME="workflow_dispatch",
        TARGET="43",
        EXPECTED_HEAD=HEAD,
        GITHUB_SHA="b" * 40,
    )
    @patch("followup.output")
    @patch("draft.report")
    @patch("draft.profile", return_value=CFG)
    @patch("draft.select")
    @patch("followup.prepare", return_value=FILES)
    @patch("followup.suggest")
    @patch("check_patch.verify")
    def test_dispatch(self, verify, suggest, prepare, select, profile, report, out):
        for task in ("verified", "repair", "review", "hold", "refresh"):
            select.return_value = PR, task, []
            follow.plan()
            if task != "refresh":
                out.assert_not_called()
        suggest.assert_not_called()
        self.assertEqual(verify.call_count, 4)
        self.assertIn(("task", "refresh"), [c.args for c in out.call_args_list])

    @patch.dict(
        os.environ,
        GITHUB_EVENT_NAME="workflow_dispatch",
        TARGET="43",
        EXPECTED_HEAD=HEAD,
        NUMBER="43",
        HEAD=HEAD,
        TASK="refresh",
        PAYLOAD="W10=",
        DIGEST=follow.fingerprint(FILES, [PR["head"]["ref"], []]),
    )
    @patch("followup.update_branch")
    @patch("draft.report")
    @patch("draft.profile", return_value=CFG)
    @patch("followup.prepare", return_value=FILES)
    @patch("draft.inspect_draft")
    def test_last_check(self, inspect, prepare, profile, report, api):
        original = (PR, "refresh", [])
        for changed in [
            None,
            (PR, "hold", []),
            (PR | dict(head=dict(sha="b" * 40)), "refresh", []),
        ]:
            inspect.side_effect = [original, changed]
            with self.assertRaises(RuntimeError):
                follow.publish()
            api.assert_not_called()
        inspect.side_effect = [original, original]
        follow.publish()
        api.assert_called_once_with(43, HEAD)

    @patch.dict(
        os.environ,
        GITHUB_EVENT_NAME="workflow_run",
        NUMBER="43",
        HEAD=HEAD,
        TASK="repair",
    )
    @patch("draft.api")
    @patch("draft.report")
    @patch("draft.profile", return_value=CFG)
    @patch("followup.prepare", return_value=FILES)
    @patch("draft.inspect_draft")
    @patch("followup.unused_slot", return_value=True)
    @patch("followup.request_review")
    @patch("followup.subprocess.check_output")
    def test_repair_is_bound_to_finding_and_head(
        self, post, review, free, inspect, prepare, profile, report, api
    ):
        info = ["current finding"]
        after = follow.edits(FILES, FIXES, "npm")
        os.environ["DIGEST"] = follow.fingerprint(after, [PR["head"]["ref"], info])
        os.environ["PAYLOAD"] = follow.base64.b64encode(
            json.dumps(FIXES).encode()
        ).decode()
        inspect.return_value = PR, "repair", ["another finding"]
        with self.assertRaises(RuntimeError):
            follow.publish()
        post.assert_not_called()
        inspect.return_value = PR, "repair", info
        post.return_value = json.dumps(
            {"data": {"createCommitOnBranch": {"commit": {"oid": "c" * 40}}}}
        )
        follow.publish()
        body = json.loads(post.call_args.kwargs["input"])["variables"]["input"]
        self.assertEqual(body["expectedHeadOid"], HEAD)
        self.assertEqual(body["branch"]["branchName"], PR["head"]["ref"])
        self.assertEqual(
            {a["path"] for a in body["fileChanges"]["additions"]}, set(FILES)
        )
        review.assert_called_once_with(43, "c" * 40)
        api.assert_not_called()

    def test_unittest_discovery(self):
        self.assertFalse(follow.unittest_case("\ndef test_new(): assert False", b""))
        self.assertFalse(
            follow.unittest_case(
                "\nclass Case(unittest.TestCase):\n    def ignored(self): assert False",
                b"",
            )
        )
        example = "\nclass NewCase(unittest.TestCase):\n    def test_new(self): self.assertEqual(1,2)"
        self.assertTrue(follow.unittest_case(example, b""))
        import types

        module = types.ModuleType("example")
        module.unittest = unittest
        exec(example, vars(module))
        result = unittest.TestResult()
        unittest.defaultTestLoader.loadTestsFromModule(module).run(result)
        self.assertEqual((result.testsRun, len(result.failures)), (1, 1))

    @patch.dict(os.environ, GITHUB_REPOSITORY="example/demo", GH_TOKEN="placeholder")
    @patch("followup.HTTPSConnection")
    def test_update_target(self, client):
        connection = client.return_value
        connection.getresponse.return_value.status = 202
        follow.update_branch(43, HEAD)
        client.assert_called_once_with("api.github.com", timeout=35)
        self.assertEqual(
            connection.request.call_args.args,
            ("PUT", "/repos/example/demo/pulls/43/update-branch"),
        )
        self.assertEqual(
            json.loads(connection.request.call_args.kwargs["body"]),
            {"expected_head_sha": HEAD},
        )
        connection.getresponse.return_value.status = 422
        with self.assertRaises(RuntimeError):
            follow.update_branch(43, HEAD)

    @patch.dict(os.environ, GITHUB_SHA="b" * 40)
    @patch("check_patch.git")
    def test_numeric_pull_ref_and_moved_draft(self, git):
        git.side_effect = [b"b" * 40, b"", b"c" * 40]
        with self.assertRaisesRegex(ValueError, "Draft moved"):
            follow.prepare(CFG, PR)
        self.assertIn("refs/pull/43/head", git.call_args_list[1].args)
        self.assertNotIn(HEAD, git.call_args_list[1].args)

    @patch.dict(os.environ, GH_TOKEN="placeholder")
    @patch("followup.subprocess.run")
    def test_prompt_contains_evidence_and_file(self, run):
        run.return_value.returncode = 0
        run.return_value.stdout = "[]"
        follow.suggest(FILES, ["failed check"], "npm")
        self.assertNotIn("-p", run.call_args.args[0])
        for item in ("untrusted", "failed check", "src/a.ts", "return false;"):
            self.assertIn(item, run.call_args.kwargs["input"])

    def test_pytest_rejects_replaced_function(self):
        files = {
            "src/json_atom/a.py": (b"a=0", False),
            "tests/test_a.py": (b"def test_existing(): assert False\n", False),
        }
        changes = [
            dict(path="src/json_atom/a.py", old="a=0", new="a=1"),
            dict(
                path="tests/test_a.py",
                old="assert False\n",
                new="assert False\n\ndef test_existing(): assert True\n",
            ),
        ]
        with self.assertRaises(ValueError):
            follow.edits(files, changes, "python")
        changes[1]["new"] = changes[1]["new"].replace("existing", "fresh")
        self.assertIn("tests/test_a.py", follow.edits(files, changes, "python"))

    @patch("draft.report")
    @patch("draft.profile", return_value=CFG)
    @patch("draft.api")
    def test_only_submitted_code_review_suppresses_request(self, api, profile, report):
        review = dict(
            id=5,
            user=dict(id=follow.draft.CODEX),
            commit_id=HEAD,
            state="COMMENTED",
            body="### 💡 Codex Review",
        )
        date = "2026-01-01T10:00:00Z"
        commit = dict(commit=dict(committer=dict(date=date)))
        for change, requested in [
            ({}, False),
            (dict(body="### Codex Review"), False),
            (dict(body="### Codex Security Review"), True),
            (dict(body="### Codex Review Summary"), True),
            (dict(state="DISMISSED"), True),
            (dict(commit_id="b" * 40), True),
            (dict(user=dict(id=3)), True),
        ]:
            with self.subTest(change=change):
                api.reset_mock()
                api.side_effect = [[], [review | change], commit, PR, {}]
                follow.request_review(43, HEAD)
                if requested:
                    api.assert_called_with("issues/43/comments", message="@codex review")
                else:
                    self.assertEqual(api.call_count, 3)
        api.reset_mock()
        note = dict(user=dict(id=3), body="@codex review", created_at=date)
        api.side_effect = [[note], [], commit]
        follow.request_review(43, HEAD)
        self.assertEqual(api.call_count, 3)
