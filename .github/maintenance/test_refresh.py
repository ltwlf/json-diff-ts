import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from minor_merge import OWNER, STALE, refresh, refresh_command
from test_minor_merge import PR, HEAD

NOW = datetime(2026, 12, 26, tzinfo=timezone.utc)
STALE_PR = PR | dict(locked=False, assignees=[], labels=[], requested_reviewers=[],
                     requested_teams=[], review_comments=0, comments=0, mergeable_state="behind")


def request(text, hours=2):
    date = (NOW - timedelta(hours=hours)).isoformat()
    return dict(user={"id": OWNER}, body=text, created_at=date, updated_at=date)


class Refresh(unittest.TestCase):
    def test_exact_owner_head_and_cooldown(self):
        first = refresh_command([], HEAD, NOW)
        self.assertTrue(first.startswith("@dependabot rebase\n"))
        self.assertIsNone(refresh_command([request(first, 1)], HEAD, NOW))
        second = refresh_command([request(first)], HEAD, NOW)
        self.assertTrue(second.startswith("@dependabot recreate\n"))
        self.assertIsNone(refresh_command([request(first), request(second)], HEAD, NOW))
        self.assertIsNone(refresh_command([request(first) | {"updated_at": "edited"}], HEAD, NOW))
        self.assertEqual(refresh_command([request(first) | {"user": {"id": 123}}], HEAD, NOW), first)
        self.assertTrue(refresh_command([request(first)], "b" * 40, NOW).startswith("@dependabot rebase"))

    @patch("minor_merge.post_command")
    @patch("minor_merge.review_and_checks_clear", return_value=True)
    @patch("minor_merge.api")
    def test_stale_signed_only_and_preview(self, api, clear, post):
        from test_minor_merge import COMMIT
        for token in (None, "fixture"):
            api.side_effect = [[PR], STALE_PR, COMMIT, [], STALE_PR, [], STALE_PR, COMMIT]
            refresh(token)
            self.assertEqual(post.call_count, int(bool(token)))
        post.assert_called_once_with(41, refresh_command([], HEAD, NOW), "fixture")

    @patch("minor_merge.post_command")
    @patch("minor_merge.review_and_checks_clear", return_value=True)
    @patch("minor_merge.decision")
    @patch("minor_merge.api")
    def test_race_and_waits(self, api, decide, clear, post):
        for changed in (
            dict(locked=True), dict(assignees=[1]), dict(labels=[{"name":"blocked"}]),
            dict(review_comments=1), dict(requested_reviewers=[1]), dict(requested_teams=[1]), dict(comments=1),
            dict(mergeable=None), {},
        ):
            api.side_effect = [[PR], [], STALE_PR | changed, []]
            decide.side_effect = [STALE, "changed PR or extra commits"]
            refresh("fixture")
        for state in ("APPROVED", "COMMENTED", "CHANGES_REQUESTED"):
            decide.side_effect = [STALE, STALE]
            api.side_effect = [[PR], [], STALE_PR, [{"state": state}]]
            refresh("fixture")
        decide.side_effect = [STALE, STALE]
        api.side_effect = [[PR], [{}] * 100]
        refresh("fixture")
        clear.return_value = False
        api.side_effect = [[PR], []]
        refresh("fixture")
        post.assert_not_called()
