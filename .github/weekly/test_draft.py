import os
import unittest
from unittest.mock import patch

import draft

HEAD = "a" * 40
CFG = dict(
    suite="npm", repo="example/demo", branch="main", existing_drafts={"43": HEAD}
)
PR = dict(
    number=43,
    head=dict(sha=HEAD, ref="copilot/feature", repo=dict(full_name=CFG["repo"])),
    base=dict(ref="main"),
    user=dict(id=965766),
    assignees=[],
    requested_reviewers=[],
    requested_teams=[],
    labels=[],
    draft=True,
    locked=False,
    state="open",
    commits=1,
    mergeable=True,
    mergeable_state="behind",
    title="[weekly] Demo",
)
COMMIT = dict(
    author=PR["user"],
    sha=HEAD,
    commit=dict(verification=dict(verified=True), message="Feature"),
    parents=[dict(sha="b" * 40)],
)
CLEAN = dict(
    user=dict(id=draft.CODEX, type="Bot"),
    body="Codex Review: Didn't find any major issues.\n**Reviewed commit:** `aaaaaaaaaa`",
)
CHECK = dict(name="build (22)", app=dict(id=15368), conclusion="success")


class DraftTests(unittest.TestCase):
    def test_scope(self):
        self.assertTrue(draft.eligible(PR, CFG))
        for field in [
            dict(draft=False),
            dict(locked=True),
            dict(assignees=[{}]),
            dict(requested_teams=[{}]),
            dict(labels=[dict(name="No-AI")]),
            dict(auto_merge={"enabled": True}),
            dict(user=dict(id=7)),
            dict(head=PR["head"] | dict(repo=None)),
            dict(base=dict(ref="release")),
        ]:
            self.assertFalse(draft.eligible(PR | field, CFG))
        bot = PR | dict(
            user=dict(id=draft.ACTIONS),
            head=PR["head"] | dict(ref="weekly/a"),
            number=50,
        )
        self.assertTrue(draft.eligible(bot, CFG))
        self.assertFalse(draft.eligible(bot | dict(title="Other"), CFG))

    def test_identity(self):
        self.assertTrue(draft.lineage([COMMIT], PR, CFG))
        self.assertFalse(draft.lineage([COMMIT], PR, CFG | dict(existing_drafts={})))
        self.assertFalse(
            draft.lineage(
                [COMMIT | dict(commit=dict(verification=dict(verified=False)))], PR, CFG
            )
        )
        second = COMMIT | dict(
            sha="c" * 40,
            parents=[dict(sha=HEAD)],
            commit=COMMIT["commit"] | dict(message=draft.FIX),
        )
        pr = PR | dict(commits=2, head=PR["head"] | dict(sha=second["sha"]))
        self.assertFalse(draft.lineage([COMMIT, second], pr, CFG))
        self.assertTrue(
            draft.lineage(
                [COMMIT, second | dict(author=dict(id=draft.ACTIONS))], pr, CFG
            )
        )

    def test_private_cloud_draft(self):
        p = PR | dict(
            assignees=[PR["user"], dict(id=draft.COPILOT)],
            author_association="MEMBER",
            head=PR["head"] | dict(ref="copilot/task-id"),
        )
        conf = CFG | dict(suite="native")
        self.assertTrue(draft.eligible(p, conf))
        self.assertFalse(draft.eligible(p | dict(assignees=[dict(id=11)]), conf))
        self.assertFalse(draft.lineage([COMMIT], p, conf))

    @patch("draft.api")
    def test_evidence(self, api):
        def inspect(check=CHECK, notes=None, reviews=None, native=False):
            api.side_effect = [
                dict(total_count=1, check_runs=[check]),
                dict(total_count=0, statuses=[]),
                [CLEAN] if notes is None else notes,
                reviews or [],
                [],
                {"sha": HEAD},
            ]
            return draft.evidence(PR, native)[0]

        self.assertEqual(inspect(), "refresh")
        self.assertEqual(inspect(notes=[]), "review")
        self.assertEqual(
            inspect(
                notes=[
                    CLEAN | dict(body=CLEAN["body"].replace("aaaaaaaaaa", "bbbbbbbbbb"))
                ]
            ),
            "review",
        )
        self.assertEqual(
            inspect(notes=[CLEAN | dict(user=dict(id=7, type="Bot"))]), "review"
        )
        self.assertEqual(inspect(reviews=[dict(user=dict(id=11))]), "hold")
        self.assertEqual(inspect(CHECK | dict(conclusion=None)), "hold")
        self.assertEqual(inspect(CHECK | dict(conclusion="failure")), "repair")
        self.assertEqual(
            inspect(CHECK | dict(conclusion="failure", app=dict(id=99))), "hold"
        )
        self.assertEqual(
            inspect(CHECK | dict(conclusion="failure", name="CI"), native=True),
            "validate",
        )

        review = dict(
            user=dict(id=draft.CODEX),
            state="COMMENTED",
            id=7,
            commit_id=HEAD,
            body="### 💡 Codex Review",
        )
        self.assertEqual(inspect(notes=[], reviews=[review]), "verified")
        self.assertEqual(
            inspect(notes=[], reviews=[review | dict(commit_id="b" * 40)]), "review"
        )
        self.assertEqual(
            inspect(notes=[], reviews=[review | dict(body="### Codex Review Summary")]),
            "review",
        )
        for name in ("unit", "graph", "change-stream"):
            self.assertEqual(
                inspect(
                    CHECK
                    | dict(
                        name=f"hosted / SPACES {name} tests (1)", conclusion="failure"
                    ),
                    native=True,
                ),
                "repair",
            )

    @patch("draft.api")
    def test_receipt_formats(self, api):
        receipt = CLEAN | dict(
            body="Codex Review: Didn't find any major issues.\nReviewed commit: " + HEAD
        )
        self.assertTrue(draft.verdict([receipt], HEAD))
        self.assertFalse(
            draft.verdict(
                [receipt | dict(body=receipt["body"] + "\nReviewed commit: " + HEAD)],
                HEAD,
            )
        )
        api.return_value = {"sha": "b" * 40}
        self.assertFalse(draft.verdict([CLEAN], HEAD))

    @patch.dict(os.environ, MAINTAINER_APP_BOT_ID="12345")
    def test_scoped_app_refresh(self):
        def merged(parent, sha, user):
            return dict(
                sha=sha,
                author=user,
                parents=[dict(sha=parent["sha"]), dict(sha="b" * 40)],
                commit=dict(verification=dict(verified=True), message="Merge branch"),
            )

        def allowed(*changes, cfg=CFG):
            p = PR | dict(
                commits=len(changes) + 1, head=PR["head"] | dict(sha=changes[-1]["sha"])
            )
            return draft.lineage([COMMIT, *changes], p, cfg)

        bot = dict(id=12345, type="Bot")
        app = merged(COMMIT, "c" * 40, bot)
        self.assertTrue(allowed(app))
        for user in [dict(id=12345, type="User"), dict(id=7, type="Bot"), None]:
            self.assertFalse(allowed(app | dict(author=user)))
        with patch.dict(os.environ, MAINTAINER_APP_BOT_ID=""):
            self.assertFalse(allowed(app))
        correction = app | dict(
            sha="e" * 40,
            parents=[dict(sha=app["sha"])],
            commit=app["commit"] | dict(message=draft.FIX),
        )
        self.assertFalse(allowed(app, correction))
        self.assertTrue(allowed(app, correction | dict(author=dict(id=draft.ACTIONS))))
        prior = merged(COMMIT, "d" * 40, dict(id=draft.ACTIONS))
        current = merged(prior, "f" * 40, bot)
        self.assertFalse(allowed(prior, current))
        pilot = CFG | dict(prior_actions_refreshes={"43": prior["sha"]})
        self.assertTrue(allowed(prior, current, cfg=pilot))
        self.assertFalse(
            allowed(prior, current | dict(author=prior["author"]), cfg=pilot)
        )
        self.assertFalse(allowed(prior | dict(author=bot), current, cfg=pilot))
