import json
import unittest
from unittest.mock import patch

import bugfix_release as release


BASE = "b" * 40
HEAD = "a" * 40
FIX = {"number": 459, "commit": "f" * 40}


class RegressionTests(unittest.TestCase):
    def test_composed_regression_uses_only_json_values_and_prior_results(self):
        recipe = {
            "steps": [
                {"fn": "diff", "args": [{"value": {"a": [1, 2, 3]}}, {"value": {"a": [1]}}]},
                {"fn": "atomizeChangeset", "args": [{"result": 0}]},
            ],
            "expected": [],
        }
        self.assertEqual(release.probe(json.dumps(recipe)), recipe)
        recipe["steps"][1]["args"] = [{"result": 1}]
        with self.assertRaises(ValueError):
            release.probe(json.dumps(recipe))
        recipe["steps"] = [{"fn": "eval", "args": [{"value": "anything"}]}]
        with self.assertRaises(ValueError):
            release.probe(json.dumps(recipe))

    @patch.object(release, "api")
    def test_workflow_file_and_new_system_access_are_ineligible(self, api):
        pr = {"number": 459, "changed_files": 2}
        source = {"filename": "src/index.ts", "status": "modified", "patch": "+export const example = 1;"}
        test = {"filename": "tests/example.test.ts", "status": "added", "patch": "+expect(1).toBe(1);"}
        api.return_value = [source, test]
        self.assertIsNotNone(release.files_for_review(pr))
        api.return_value = [source, dict(test, filename=".github/workflows/ci.yml")]
        self.assertIsNone(release.files_for_review(pr))
        api.return_value = [source, dict(test, patch="+process.env.GITHUB_TOKEN")]
        self.assertIsNone(release.files_for_review(pr))


class ReleaseTests(unittest.TestCase):
    @patch.object(release, "command")
    def test_external_approval_must_be_the_owners_current_review(self, command):
        pr = {"number": 459, "user": {"id": 12}, "head": {"sha": HEAD, "repo": {"id": 2}},
              "base": {"repo": {"id": 1}}}
        approval = {"state": "APPROVED", "commit_id": HEAD, "user": {"id": release.OWNER}}
        for reviews, expected in (
            ([approval], True),
            ([dict(approval, user={"id": 12})], False),
            ([dict(approval, commit_id=BASE)], False),
            ([approval, dict(approval, state="CHANGES_REQUESTED")], False),
            ([approval, dict(approval, state="COMMENTED")], True),
            ([dict(approval, state="DISMISSED")], False),
        ):
            command.return_value = json.dumps([reviews]).encode()
            self.assertEqual(release.owner_approved(pr), expected)
        self.assertTrue(release.owner_approved(dict(pr, user={"id": release.OWNER},
                                                    head={"sha": HEAD, "repo": {"id": 1}})))

    @patch.object(release, "contents")
    def test_bump_updates_only_own_manifest_versions(self, contents):
        package = {"name": "json-diff-ts", "version": "5.2.1", "dependencies": {"other": "5.2.1"}}
        lock = {
            "name": "json-diff-ts", "version": "5.2.1",
            "packages": {"": {"version": "5.2.1"}, "node_modules/other": {"version": "5.2.1"}},
        }
        contents.side_effect = [json.dumps(package, indent=2), json.dumps(lock, indent=2)]
        manifests = release.manifest_updates(BASE, "5.2.2")
        updated_package = json.loads(manifests["package.json"])
        updated_lock = json.loads(manifests["package-lock.json"])
        self.assertEqual(updated_package["version"], "5.2.2")
        self.assertEqual(updated_package["dependencies"], package["dependencies"])
        self.assertEqual(updated_lock["version"], "5.2.2")
        self.assertEqual(updated_lock["packages"][""]["version"], "5.2.2")
        self.assertEqual(updated_lock["packages"]["node_modules/other"], lock["packages"]["node_modules/other"])

    @patch.object(release, "api")
    @patch.object(release, "create_ref")
    def test_existing_publish_is_never_dispatched_twice(self, create_ref, api):
        api.return_value = {"workflow_runs": [{"status": "completed", "conclusion": "success"}]}
        release.dispatch_publish("5.2.2", HEAD)
        create_ref.assert_not_called()
        self.assertEqual(api.call_count, 1)
        api.reset_mock()
        api.return_value = {"workflow_runs": []}
        release.dispatch_publish("5.2.2", HEAD)
        create_ref.assert_called_once_with("heads/codex/auto-publish-5.2.2", HEAD)
        self.assertEqual(api.call_args.args, (
            "actions/workflows/npm.yml/dispatches", "POST", {"ref": "codex/auto-publish-5.2.2"}
        ))

    @patch.object(release, "ref")
    def test_publish_requires_both_npm_git_head_and_matching_tag(self, ref):
        registry = {"versions": {"5.2.2": {"gitHead": HEAD}}}
        ref.return_value = BASE
        self.assertFalse(release.published(registry, "5.2.2", HEAD))
        ref.return_value = HEAD
        self.assertTrue(release.published(registry, "5.2.2", HEAD))
        self.assertFalse(release.published(registry, "5.2.3", HEAD))

    @patch.object(release, "view")
    @patch.object(release, "git")
    @patch.object(release, "has_comment")
    def test_resume_requires_bot_merge_and_unfinished_release(self, has_comment, git, view):
        git.return_value = f"{FIX['commit']}\0Codex-Auto-Fix: #459 {HEAD}\0".encode()
        record = {"state": "MERGED", "headRefOid": HEAD, "mergeCommit": {"oid": FIX["commit"]},
                  "mergedBy": {"login": release.CLI_BOT}}
        view.return_value = record
        has_comment.return_value = False
        self.assertEqual(release.work_to_resume(), FIX)
        has_comment.return_value = True
        self.assertEqual(release.work_to_resume(), {})
        has_comment.return_value = False
        view.return_value = dict(record, mergedBy={"login": "contributor"})
        self.assertEqual(release.work_to_resume(), {})
