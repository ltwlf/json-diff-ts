from unittest.mock import patch
import unittest
import check_patch as checker


class Verification(unittest.TestCase):
    @patch("check_patch.git")
    def test_fail_closed(self, git):
        paths = ["src/*.ts", "tests/*.test.ts"]
        for path in (".github/a.ts", "src/../etc/a.ts", "src/inner/a.ts", "src/a.ts"):
            git.side_effect = [
                b"M\0" + path.encode() + b"\0",
                b"100644 blob x",
                b"100644 blob x",
                b"data",
            ]
            with self.assertRaises(ValueError):
                checker.changes("base", "head", paths)
        for status, mode in ((b"D", b"100644"), (b"A", b"120000")):
            git.side_effect = [status + b"\0tests/a.test.ts\0", mode + b" blob x"]
            with self.assertRaises(ValueError):
                checker.changes("base", "head", paths)

    @patch("check_patch.git")
    def test_patch(self, git):
        git.side_effect = [
            b"M\0src/add.ts\0A\0tests/add.test.ts\0",
            b"100644 blob a",
            b"100644 blob a",
            b"source",
            b"100644 blob b",
            b"test",
        ]
        self.assertEqual(
            checker.changes("base", "head", ["src/*.ts", "tests/*.test.ts"]),
            {"src/add.ts": (b"source", False), "tests/add.test.ts": (b"test", False)},
        )

    @patch.dict(
        "os.environ", GITHUB_SHA="base", HAS_PATCH="true", SUBJECT="feature abc"
    )
    @patch("check_patch.git", return_value=b"base")
    def test_missing_commit(self, git):
        with (
            patch("check_patch.Path.read_text", return_value="{}"),
            self.assertRaises(ValueError),
        ):
            checker.main()

    def test_collection(self):
        self.assertFalse(checker.test_path("src/json_atom/test_foo.py", "python"))
        self.assertFalse(
            checker.test_path("packages/web-voice/src/adapter/foo.spec.ts", "ui")
        )
        self.assertTrue(
            checker.test_path("packages/web-voice/src/__tests__/a.test.tsx", "ui")
        )

    @patch("check_patch.git")
    def test_preserve_mode(self, git):
        git.side_effect = [
            b"M\0scripts/a.py\0A\0tests/test_a.py\0",
            b"100755 blob a",
            b"100755 blob b",
            b"script",
            b"100644 blob c",
            b"test",
        ]
        self.assertEqual(
            checker.changes("base", "head", ["scripts/*.py", "tests/*.py"], "stdlib")[
                "scripts/a.py"
            ],
            (b"script", True),
        )

    def test_real_transport_pair(self):
        import tempfile
        from pathlib import Path
        from contextlib import chdir

        with tempfile.TemporaryDirectory() as folder, chdir(folder):
            root = Path.cwd()
            bundle = root / "aw-repo-feature.bundle"
            companion = bundle.with_suffix(".patch")
            git = checker.git
            git("init", "-q", "-b", "proposal")

            def commit(text):
                Path("sample.txt").write_text(text)
                git("add", "sample.txt")
                git(
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=test@example.invalid",
                    "-c",
                    "commit.gpgsign=false",
                    "commit",
                    "-qm",
                    "test",
                )
                return git("rev-parse", "HEAD").decode().strip()

            base = commit("before\n")
            head = commit("after\n")
            git("bundle", "create", str(bundle), base + "..proposal")
            bundle.chmod(0o644)
            with self.assertRaises(ValueError):
                checker.bind_bundle(root, base, head)
            proposal = git("format-patch", "--stdout", base + ".." + head)
            proposal = proposal.replace(
                b"\n", b"\nX-GH-AW-Base-Commit: " + base.encode() + b"\n", 1
            )
            companion.write_bytes(proposal)
            companion.chmod(0o644)
            checker.bind_bundle(root, base, head)
            companion.write_bytes(proposal.replace(b"+after", b"+other"))
            with self.assertRaisesRegex(ValueError, "Policy patch differs"):
                checker.bind_bundle(root, base, head)
            companion.rename(root / "aw-other.patch")
            with self.assertRaises(ValueError):
                checker.bind_bundle(root, base, head)
            self.assertEqual(git("diff", "--cached"), b"")

    @patch.dict(
        "os.environ", GITHUB_SHA="base", HAS_PATCH="true", SUBJECT="feature abc"
    )
    @patch("check_patch.verify")
    @patch(
        "check_patch.subprocess.run",
        side_effect=checker.subprocess.CalledProcessError(1, "scan"),
    )
    @patch("check_patch.changes", return_value={})
    @patch("check_patch.bind_bundle")
    @patch("check_patch.git", side_effect=[b"head", b""])
    def test_ui_rejects_restricted_commit_before_testing(
        self, git, bind, changes, run, verify
    ):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "gh-aw").mkdir()
            with (
                patch("check_patch.tempfile.gettempdir", return_value=folder),
                patch(
                    "check_patch.Path.read_text",
                    return_value='{"suite":"ui","paths":[]}',
                ),
                self.assertRaises(checker.subprocess.CalledProcessError),
            ):
                checker.main()
            self.assertEqual(
                run.call_args.args[0],
                ["node", "scripts/check-sensitive-terms.mjs", "--range", "base..head"],
            )
            verify.assert_not_called()
