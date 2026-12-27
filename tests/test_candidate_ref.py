"""Test the one-lock-commit rule against real disposable Git histories."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check-candidate.sh"
BOT_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"


class CandidateRefTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.repo = Path(directory.name)
        self.environment = {
            **os.environ,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_AUTHOR_NAME": "Fixture",
            "GIT_AUTHOR_EMAIL": BOT_EMAIL,
            "GIT_COMMITTER_NAME": "Fixture",
            "GIT_COMMITTER_EMAIL": BOT_EMAIL,
        }
        self.git("init", "-q", "--initial-branch=main")
        (self.repo / "build.lock").write_text("base", encoding="utf-8")
        self.git("add", "build.lock")
        self.git("commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD")
        (self.repo / "build.lock").write_text("candidate", encoding="utf-8")
        self.git("add", "build.lock")
        self.git("commit", "-qm", "candidate")
        self.candidate = self.git("rev-parse", "HEAD")

    def git(self, *args, environment=None):
        return subprocess.check_output(
            ["git", "-c", "core.hooksPath=/dev/null", "-C", str(self.repo), *args],
            env=self.environment if environment is None else environment,
            text=True,
        ).strip()

    def verify(self, candidate, allow_empty=False):
        result = subprocess.run(
            ["bash", str(SCRIPT), self.base, candidate, str(allow_empty).lower()],
            cwd=self.repo,
            env=self.environment,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return result.returncode

    def test_single_lock_commit(self):
        self.assertEqual(self.verify(self.candidate), 0)

    def test_merge_commit_with_identical_lock_is_rejected(self):
        # A first-parent-only check would accept this tree, accidentally
        # incorporating the unrelated second parent's commits into main.
        tree = self.git("rev-parse", "HEAD^{tree}")
        extra = self.git("commit-tree", tree, "-m", "unrelated history")
        merge = self.git("commit-tree", tree, "-p", self.base, "-p", extra, "-m", "merge")
        self.assertEqual(self.git("diff", "--name-only", self.base, merge), "build.lock")
        self.assertNotEqual(self.verify(merge), 0)

    def test_human_owned_commit_is_rejected(self):
        tree = self.git("rev-parse", "HEAD^{tree}")
        environment = {**self.environment, "GIT_AUTHOR_EMAIL": "fixture@example.invalid"}
        candidate = self.git(
            "commit-tree",
            tree,
            "-p",
            self.base,
            "-m",
            "human",
            environment=environment,
        )
        self.assertNotEqual(self.verify(candidate), 0)

    def test_empty_commit_is_only_allowed_for_dry_run(self):
        tree = self.git("rev-parse", f"{self.base}^{{tree}}")
        candidate = self.git("commit-tree", tree, "-p", self.base, "-m", "dry run")
        self.assertNotEqual(self.verify(candidate), 0)
        self.assertEqual(self.verify(candidate, allow_empty=True), 0)

    def test_other_changed_files_are_rejected(self):
        (self.repo / "extra").write_text("not part of the lock", encoding="utf-8")
        self.git("add", "extra")
        tree = self.git("write-tree")
        candidate = self.git("commit-tree", tree, "-p", self.base, "-m", "extra change")
        self.assertNotEqual(self.verify(candidate), 0)
