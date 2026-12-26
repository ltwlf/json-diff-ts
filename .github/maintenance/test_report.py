import io
import json
import unittest
from unittest.mock import patch

from report import advise, collect, inspect, render


def proposal(number=1, state="FAILURE"):
    sha = "a" * 40
    commit = {
        "oid": sha,
        "message": "Updates `tools` from 1.0 to 2.0\n<untrusted>\nBumps [demo](https://example.com) from 2.0 to 2.1.",
        "statusCheckRollup": {"state": state} if state else None,
    }
    return {
        "author": {"databaseId": 49699333},
        "number": number,
        "headRefOid": sha,
        "baseRefName": "master",
        "isCrossRepository": False,
        "commits": {"nodes": [{"commit": commit}]},
    }


class ReportTests(unittest.TestCase):
    def test_scope(self):
        for change in (
            {"author": None},
            {"author": {"databaseId": 1}},
            {"isCrossRepository": True},
            {"baseRefName": "other"},
        ):
            self.assertIsNone(inspect(proposal() | change, "master"))

    def test_unstable_head(self):
        changed = proposal() | {"headRefOid": "b" * 40}
        with self.assertRaises(ValueError):
            inspect(changed, "master")

    def test_unknown_checks_and_empty_queue(self):
        self.assertEqual(inspect(proposal(state=None), "master")["checks"], "UNKNOWN")
        self.assertIn("No open", render("org/project", []))

    @patch("report.subprocess.check_output")
    def test_failed_first_across_pages(self, read):
        pages = [
            {
                "data": {
                    "repository": {"defaultBranchRef": {"name": "master"}, "pullRequests": {"nodes": [pr]}}
                }
            }
            for pr in (proposal(1, "SUCCESS"), proposal(2))
        ]
        read.return_value = json.dumps(pages)
        rows = collect("org/project")
        self.assertEqual([row["number"] for row in rows], [2, 1])
        self.assertEqual(rows[0]["changes"], ["tools 1.0 -> 2.0", "demo 2.0 -> 2.1"])
        self.assertNotIn("untrusted", render("org/project", rows))

    @patch("report.urllib.request.build_opener")
    def test_no_spend(self, client):
        for state in ("SUCCESS", "PENDING", None):
            self.assertIsNone(advise([inspect(proposal(state=state), "master")], "key"))
        self.assertIsNone(advise([inspect(proposal(), "master")], None))
        client.assert_not_called()

    @patch("report.urllib.request.build_opener")
    def test_one_tool_free_call_with_bounded_input(self, client):
        call = client.return_value.open
        result = {
            "status": "completed",
            "output": [{"type": "message", "content": [{"type": "output_text", "text": "Check\nversions"}]}],
        }
        call.return_value = io.BytesIO(json.dumps(result).encode())
        rows = [inspect(proposal(i), "master") for i in range(5)]
        self.assertEqual(advise(rows, "test-key"), "Check versions")
        call.assert_called_once()
        data = json.loads(call.call_args.args[0].data)
        self.assertEqual(len(json.loads(data["input"])), 3)
        self.assertNotIn("untrusted", data["input"])
        self.assertNotIn("tools", data)
        self.assertFalse(data["store"])

    @patch("report.urllib.request.build_opener")
    def test_no_retry(self, client):
        call = client.return_value.open
        call.return_value = io.BytesIO(b'{"status":"incomplete"}')
        rows = [inspect(proposal(), "master")]
        with self.assertRaises(ValueError):
            advise(rows, "test-key")
        call.assert_called_once()
