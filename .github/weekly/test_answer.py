from unittest.mock import patch
import unittest
import answer
from test_weekly import ITEM


class Answer(unittest.TestCase):
    @patch.dict(
        "os.environ",
        GITHUB_REPOSITORY="example/demo",
        GITHUB_SHA="a" * 40,
        GITHUB_RUN_ID="1",
    )
    @patch("answer.Path.is_file", return_value=True)
    @patch("answer.choose.api")
    def test_exact_issue_only(self, api, _):
        item = ITEM | {"labels": [{"name": "question"}]}
        task = answer.choose.choose_issue([item], [])
        msg = {
            "type": "answer_question",
            "message": "Start with the command in the getting started section.",
            "reference": "README.md",
        }
        for change in (
            {"comments": 1},
            {"updated_at": "later"},
            {"body": "human-only"},
            {"assignees": [1]},
        ):
            api.side_effect = [item | change]
            self.assertIsNone(answer.prepare(task, [msg]))
        for data in (
            [msg, msg],
            [msg | {"message": "Visit https://example.com for help"}],
            [msg | {"reference": "../other.md"}],
        ):
            self.assertIsNone(answer.prepare(task, data))
        api.side_effect = [item, []]
        self.assertEqual(answer.prepare(task, [msg])[0], "issues/4/comments")
