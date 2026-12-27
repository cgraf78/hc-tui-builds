"""Verify stable-tag and Ghostty gitlink resolution with an isolated API fixture."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "upstream-pins.sh"
COMMIT = "a" * 40
GHOSTTY = "b" * 40


class UpstreamPinsTests(unittest.TestCase):
    def resolve(self, tree, tag="v0.1.59", commit=COMMIT):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            gh = directory / "gh"
            gh.write_text(
                "#!/bin/sh\n"
                'case "$2" in\n'
                "  repos/followcat/hc-tui/commits/refs%2Ftags%2Fv0.1.59) "
                'printf "%s\\n" "$FIXTURE_COMMIT" ;;\n'
                f"  repos/followcat/hc-tui/git/trees/{COMMIT}?recursive=1) "
                'printf "%s\\n" "$FIXTURE_TREE" ;;\n'
                "  *) exit 1 ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            gh.chmod(0o755)
            environment = {
                **os.environ,
                "PATH": f"{directory}:{os.environ['PATH']}",
                "FIXTURE_COMMIT": commit,
                "FIXTURE_TREE": json.dumps(tree),
            }
            return subprocess.run(
                ["bash", str(SCRIPT), tag],
                env=environment,
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )

    @staticmethod
    def tree(*, truncated=False, entry=True):
        record = {
            "path": "vendor/ghostty",
            "mode": "160000",
            "type": "commit",
            "sha": GHOSTTY,
        }
        return {"truncated": truncated, "tree": [record] if entry else []}

    def test_exact_commit_and_gitlink(self):
        result = self.resolve(self.tree())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, f"{COMMIT} {GHOSTTY}\n")

    def test_nonstable_tag_is_rejected(self):
        self.assertNotEqual(self.resolve(self.tree(), tag="main").returncode, 0)

    def test_missing_gitlink_is_rejected(self):
        self.assertNotEqual(self.resolve(self.tree(entry=False)).returncode, 0)

    def test_truncated_tree_is_rejected(self):
        self.assertNotEqual(self.resolve(self.tree(truncated=True)).returncode, 0)

    def test_short_commit_is_rejected(self):
        self.assertNotEqual(self.resolve(self.tree(), commit="a" * 7).returncode, 0)

    def test_duplicate_gitlink_is_rejected(self):
        tree = self.tree()
        tree["tree"].append(tree["tree"][0])
        self.assertNotEqual(self.resolve(tree).returncode, 0)
