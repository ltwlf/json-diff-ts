import json
import unittest
from unittest.mock import patch

from minor_merge import BOT, REPO, candidate, decision, routine_update, reconcile, review_and_checks_clear

HEAD = "a" * 40
BASE = "b" * 40
PR = {
    "number": 41,
    "state": "open",
    "draft": False,
    "commits": 1,
    "changed_files": 1,
    "user": {"id": BOT},
    "head": {"repo": {"id": 8}, "sha": HEAD, "ref": "dependabot/npm_and_yarn/example"},
    "base": {"repo": {"id": 8, "full_name": REPO}, "ref": "master"},
    "mergeable_state": "clean",
    "mergeable": True,
}
MESSAGE = """Updates `demo` from 1.0.0 to 1.1.0
Updates `@org/lib` from 2.0.1 to 2.5.0

---
updated-dependencies:
- dependency-name: demo
  dependency-version: 1.1.0
  dependency-type: direct:development
  update-type: version-update:semver-minor
  dependency-group: dev-dependencies-minor
- dependency-name: @org/lib
  dependency-version: 2.5.0
  dependency-type: direct:development
  update-type: version-update:semver-minor
  dependency-group: dev-dependencies-minor
...

Signed-off-by: dependabot[bot] <support@github.com>"""
COMMIT = {
    "sha": HEAD,
    "author": {"id": BOT},
    "parents": [{"sha": BASE}],
    "files": [{"filename": "package-lock.json", "status": "modified"}],
    "commit": {"message": MESSAGE, "verification": {"verified": True}},
}


class MergePolicy(unittest.TestCase):
    def test_group(self):
        self.assertTrue(routine_update(MESSAGE))
        for bad in (
            MESSAGE.replace("2.5.0", "3.0.0"),
            MESSAGE.replace("2.5.0", "2.0.2"),
            MESSAGE.replace("1.1.0", "1.1.0-beta.2"),
            MESSAGE.replace("minor", "major", 1),
            MESSAGE.replace("2.5.0", "2.6.0", 1),
            MESSAGE.replace("@org/lib", "demo"),
            MESSAGE.replace("  dependency-version", "  unexpected: value\n  dependency-version"),
            MESSAGE.split("---")[0],
        ):
            self.assertFalse(routine_update(bad))

    def test_extra_update_sentence_holds_group(self):
        for extra in (
            "Updates `third` from 1.0.0 to 2.0.0",
            "Updates `demo` from 1.0.0 to 1.0.1",
            "Bumps [demo](https://example.com) from 1.0.0 to 2.0.0.",
        ):
            self.assertFalse(routine_update(extra + "\n" + MESSAGE))

    def test_quoted_scoped_names(self):
        # Dependabot quotes scoped packages in its YAML trailer (51674a9).
        for quote in ('"', "'"):
            quoted = MESSAGE.replace("dependency-name: @org/lib", f"dependency-name: {quote}@org/lib{quote}")
            self.assertTrue(routine_update(quoted))
            self.assertFalse(routine_update(quoted.replace(f"@org/lib{quote}", "@org/lib")))
            self.assertFalse(routine_update(quoted.replace(f"@org/lib{quote}", f"demo{quote}")))
            self.assertFalse(routine_update(quoted.replace("`@org/lib`", "`@org/other`")))

    def test_single_signed_pair_without_type(self):
        text = """Bumps [demo](https://example.com) from 7.0.6 to 7.1.2.

---
updated-dependencies:
- dependency-name: demo
  dependency-version: 7.1.2
  dependency-type: indirect
...

Signed-off-by: dependabot[bot] <support@github.com>"""
        self.assertTrue(routine_update(text))
        self.assertFalse(routine_update(text.replace("7.0.6", "6.0.0")))

    def test_patch_and_mixed_records(self):
        mixed = MESSAGE.replace("1.1.0", "1.0.2").replace("semver-minor", "semver-patch", 1)
        self.assertTrue(routine_update(mixed))
        for bad in ("1.0.0", "1.0.2-rc", "1.1.0", "2.0.0"):
            self.assertFalse(routine_update(mixed.replace("1.0.2", bad)))
        self.assertFalse(routine_update(mixed.replace("1.0.2", "1.0.3", 1)))
        self.assertFalse(routine_update(mixed.replace("from 1.0.0", "from 1.0.3")))

    @patch("minor_merge.api")
    def test_stale_waits_for_dependabot_even_in_apply_mode(self, api):
        stale = PR | {"mergeable_state": "behind"}
        for apply in (False, True):
            api.reset_mock()
            api.side_effect = [[PR], stale, COMMIT]
            with patch("builtins.print") as log:
                reconcile(apply=apply)
            self.assertIn("@dependabot rebase", log.call_args.args[0])
            self.assertFalse(any("--method" in c.args for c in api.call_args_list))

    @patch("minor_merge.api")
    def test_reject_other_files_and_partial_diffs(self, api):
        for change in ([], [{"filename": ".github/workflows/ci.yml", "status": "modified"}]):
            api.side_effect = [PR, COMMIT | {"files": change}]
            self.assertIn("diff", decision(41, HEAD))

    def test_scope(self):
        for changed in (
            {"draft": True},
            {"head": PR["head"] | {"ref": "dependabot/github_actions/actions"}},
            {"user": {"id": 1}},
            {"state": "closed"},
            {"head": PR["head"] | {"repo": {"id": 2}}},
            {"base": PR["base"] | {"ref": "other"}},
        ):
            self.assertFalse(candidate(PR | changed))

    @patch("minor_merge.api")
    def test_reject_stale_or_unverified(self, api):
        for overrides in ({"commits": 2}, {"mergeable_state": "behind"}, {"mergeable": None}):
            api.side_effect = [PR | overrides, COMMIT]
            self.assertIsNotNone(decision(41, HEAD))
        for bad in (
            {"author": None},
            {"commit": {"verification": {"verified": False}}},
            {"sha": BASE},
            {"parents": [{"sha": HEAD}]},
        ):
            api.side_effect = [PR, COMMIT | bad, {"sha": BASE}]
            self.assertIsNotNone(decision(41, HEAD))

    @patch("minor_merge.subprocess.check_output")
    def test_checks_and_threads(self, run):
        for status, resolved, more, expected in (
            ("SUCCESS", True, False, True),
            ("PENDING", True, False, False),
            ("FAILURE", True, False, False),
            ("SUCCESS", False, False, False),
            ("SUCCESS", True, True, False),
        ):
            pr = {
                "headRefOid": HEAD,
                "reviewDecision": None,
                "reviewThreads": {"nodes": [{"isResolved": resolved}], "pageInfo": {"hasNextPage": more}},
                "commits": {"nodes": [{"commit": {"oid": HEAD, "statusCheckRollup": {"state": status}}}]},
            }
            run.return_value = json.dumps({"data": {"repository": {"pullRequest": pr}}})
            self.assertEqual(review_and_checks_clear(41, HEAD), expected)

    @patch("minor_merge.review_and_checks_clear", return_value=True)
    @patch("minor_merge.api")
    def test_preview_and_race(self, api, checks):
        api.side_effect = [[PR], PR, COMMIT, {"sha": BASE}]
        reconcile()
        self.assertEqual(api.call_count, 4)
        api.side_effect = [[PR], PR, COMMIT, {"sha": BASE}, PR | {"head": PR["head"] | {"sha": BASE}}]
        reconcile(apply=True)
        self.assertFalse(any("PUT" in c.args for c in api.call_args_list))

    @patch("minor_merge.review_and_checks_clear", return_value=True)
    @patch("minor_merge.api")
    def test_skip_ineligible_older_update(self, api, checks):
        stale = PR | {"number": 40, "mergeable_state": "behind"}
        api.side_effect = [
            [PR, stale], stale, COMMIT,
            PR, COMMIT, {"sha": BASE}, PR, COMMIT, {"sha": BASE},
            {"merged": True, "sha": "done"},
        ]
        reconcile(apply=True)
        self.assertEqual(api.call_args_list[1].args, ("pulls/40",))
        self.assertEqual(api.call_args.args[0], "pulls/41/merge")

    @patch("minor_merge.review_and_checks_clear", return_value=True)
    @patch("minor_merge.api")
    def test_merge_one_exact_head(self, api, checks):
        api.side_effect = [
            [PR | {"number": 42}, PR],
            PR,
            COMMIT,
            {"sha": BASE},
            PR,
            COMMIT,
            {"sha": BASE},
            {"merged": True, "sha": "done"},
        ]
        reconcile(apply=True)
        self.assertEqual(checks.call_count, 2)
        api.assert_called_with(
            "pulls/41/merge", "--method", "PUT", "-f", f"sha={HEAD}", "-f", "merge_method=squash"
        )
