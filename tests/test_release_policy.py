"""Exercise the auto-release decision without reaching a live repository."""

import copy
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import release_policy  # noqa: E402


def upstream(tag, *, draft=False, prerelease=False):
    return {"tag_name": tag, "draft": draft, "prerelease": prerelease}


def downstream(tag, *, draft=False, prerelease=False, immutable=True, assets=None):
    # Published downstream releases are full releases consumers float to.
    names = (
        assets
        if assets is not None
        else sorted(
            release_policy.expected_assets(release_policy.downstream_version(tag)),
        )
    )
    return {
        "tag_name": tag,
        "draft": draft,
        "prerelease": prerelease,
        "immutable": immutable,
        "assets": [{"name": name} for name in names],
    }


class ReleasePolicyTests(unittest.TestCase):
    def setUp(self):
        lock = Path(__file__).resolve().parents[1] / "build.lock"
        self.plan = json.loads(lock.read_text(encoding="utf-8"))
        # Pin the fixture baseline so the tests still pass on a candidate
        # branch whose build.lock already carries the next upstream pin.
        self.plan["version"] = "0.9.5"
        self.plan["release"] = "v0.9.5-pr5457.4"
        self.plan["upstream"] = {"tag": "v0.9.5", "commit": "c" * 40, "ghostty": "d" * 40}

    def test_current_state_is_a_no_op(self):
        decision = release_policy.decide(
            self.plan,
            upstream("v0.9.5"),
            [downstream("v0.9.5-pr5457.4"), downstream("v0.9.5-pr5457.3")],
        )
        self.assertEqual(decision["action"], "none")

    def test_new_stable_release_starts_a_candidate(self):
        decision = release_policy.decide(
            self.plan,
            upstream("v0.9.6"),
            [downstream("v0.9.5-pr5457.4")],
        )
        self.assertEqual(decision["action"], "new")
        self.assertEqual(decision["release_tag"], "v0.9.6-pr5457.1")
        self.assertEqual(decision["upstream_version"], "0.9.6")

    def test_preview_never_triggers(self):
        for latest in (
            upstream("preview-2026-12-05-47171967debc", prerelease=True),
            upstream("v0.9.6", prerelease=True),
            upstream("v0.9.6", draft=True),
            None,
        ):
            with self.subTest(latest=latest):
                decision = release_policy.decide(self.plan, latest, [downstream("v0.9.5-pr5457.4")])
                self.assertEqual(decision["action"], "none")

    def test_malformed_stable_tag_fails_visibly(self):
        with self.assertRaises(release_policy.PolicyError):
            release_policy.decide(self.plan, upstream("release-0.9.6"), [])

    def test_prerelease_downstream_release_does_not_cover(self):
        # Historical prereleases are ignored: consumers float to the
        # latest full release, so only that counts as coverage.
        with self.assertRaises(release_policy.PolicyError):
            release_policy.decide(
                self.plan,
                upstream("v0.9.6"),
                [downstream("v0.9.5-pr5457.4", prerelease=True)],
            )
        decision = release_policy.decide(
            self.plan,
            upstream("v0.9.5"),
            [
                downstream("v0.9.5-pr5457.4", prerelease=True),
                downstream("v0.9.5-pr5457.5"),
            ],
        )
        self.assertEqual(decision["action"], "none")

    def test_latest_regression_fails_visibly(self):
        with self.assertRaises(release_policy.PolicyError):
            release_policy.decide(
                self.plan,
                upstream("v0.9.6"),
                [downstream("v0.9.5-pr5457.5"), downstream("v0.9.6-pr5457.1")],
            )

    def test_stranded_prerelease_fails_visibly(self):
        with self.assertRaises(release_policy.PolicyError):
            release_policy.decide(
                self.plan,
                upstream("v0.9.5"),
                [downstream("v0.9.5-pr5457.4", prerelease=True)],
            )

    def test_latest_revision_regression_fails_visibly(self):
        with self.assertRaises(release_policy.PolicyError):
            release_policy.decide(
                self.plan,
                upstream("v0.9.5"),
                [downstream("v0.9.5-pr5457.3"), downstream("v0.9.5-pr5457.4")],
            )

    def test_stranded_revision_prerelease_fails_visibly(self):
        plan = copy.deepcopy(self.plan)
        plan["release"] = "v0.9.5-pr5457.5"
        with self.assertRaises(release_policy.PolicyError):
            release_policy.decide(
                plan,
                upstream("v0.9.5"),
                [
                    downstream("v0.9.5-pr5457.5", prerelease=True),
                    downstream("v0.9.5-pr5457.4"),
                ],
            )

    def test_unparseable_latest_fails_visibly(self):
        with self.assertRaises(release_policy.PolicyError):
            release_policy.decide(
                self.plan,
                upstream("v0.9.5"),
                [downstream("v0.9.5"), downstream("v0.9.5-pr5457.4")],
            )

    def test_stranded_prerelease_ahead_of_lock_fails_visibly(self):
        # Manual revision published as a prerelease before the lock
        # bump: same base, revision past the published full release.
        with self.assertRaises(release_policy.PolicyError):
            release_policy.decide(
                self.plan,
                upstream("v0.9.5"),
                [
                    downstream("v0.9.5-pr5457.5", prerelease=True),
                    downstream("v0.9.5-pr5457.4"),
                ],
            )

    def test_locked_revision_unpublished_resumes(self):
        plan = copy.deepcopy(self.plan)
        plan["release"] = "v0.9.5-pr5457.5"
        for latest in (upstream("v0.9.5"), upstream("v0.9.6")):
            decision = release_policy.decide(
                plan, latest, [downstream("v0.9.5-pr5457.4")]
            )
            self.assertEqual(decision["action"], "resume")
            self.assertEqual(decision["release_tag"], "v0.9.5-pr5457.5")

    def test_same_base_delta_rename_is_not_a_regression(self):
        plan = copy.deepcopy(self.plan)
        plan["release"] = "v0.9.5-aaa.1"
        decision = release_policy.decide(
            plan,
            upstream("v0.9.5"),
            [downstream("v0.9.5-aaa.1"), downstream("v0.9.5-pr5457.4")],
        )
        self.assertEqual(decision["action"], "none")

    def test_draft_downstream_release_does_not_cover(self):
        decision = release_policy.decide(
            self.plan,
            upstream("v0.9.6"),
            [downstream("v0.9.5-pr5457.4"), downstream("v0.9.6-pr5457.1", draft=True)],
        )
        self.assertEqual(decision["action"], "new")

    def test_locked_but_unpublished_resumes(self):
        plan = copy.deepcopy(self.plan)
        plan["version"] = "0.9.6"
        plan["release"] = "v0.9.6-pr5457.1"
        plan["upstream"] = {"tag": "v0.9.6", "commit": "a" * 40, "ghostty": "e" * 40}
        decision = release_policy.decide(plan, upstream("v0.9.6"), [downstream("v0.9.5-pr5457.4")])
        self.assertEqual(decision["action"], "resume")
        self.assertEqual(decision["release_tag"], "v0.9.6-pr5457.1")

    def test_older_upstream_stable_is_not_backfilled(self):
        decision = release_policy.decide(
            self.plan, upstream("v0.9.4"), [downstream("v0.9.5-pr5457.4")]
        )
        self.assertEqual(decision["action"], "none")

    def test_published_downstream_ahead_of_lock_is_a_no_op(self):
        # Already published is a no-op even when build.lock lags it; the
        # next upstream stable still starts a candidate from the recipe.
        decision = release_policy.decide(
            self.plan, upstream("v0.10.0"), [downstream("v0.10.0-pr5457.1")]
        )
        self.assertEqual(decision["action"], "none")
        decision = release_policy.decide(
            self.plan, upstream("v0.10.1"), [downstream("v0.10.0-pr5457.1")]
        )
        self.assertEqual(decision["action"], "new")

    def test_locked_unpublished_resumes_before_newer_upstream(self):
        plan = copy.deepcopy(self.plan)
        plan["version"] = "0.9.6"
        plan["release"] = "v0.9.6-pr5457.1"
        plan["upstream"] = {"tag": "v0.9.6", "commit": "a" * 40, "ghostty": "e" * 40}
        decision = release_policy.decide(plan, upstream("v0.9.7"), [downstream("v0.9.5-pr5457.4")])
        self.assertEqual(decision["action"], "resume")
        self.assertEqual(decision["release_tag"], "v0.9.6-pr5457.1")

    def test_incomplete_or_mutable_published_release_fails_visibly(self):
        with self.assertRaises(release_policy.PolicyError):
            release_policy.decide(
                self.plan,
                upstream("v0.9.5"),
                [downstream("v0.9.5-pr5457.4", assets=["snapshot.lock"])],
            )
        with self.assertRaises(release_policy.PolicyError):
            release_policy.decide(
                self.plan,
                upstream("v0.9.5"),
                [downstream("v0.9.5-pr5457.4", immutable=False)],
            )

    def test_version_ordering_is_numeric(self):
        decision = release_policy.decide(
            self.plan, upstream("v0.10.0"), [downstream("v0.9.5-pr5457.4")]
        )
        self.assertEqual(decision["action"], "new")
        self.assertEqual(decision["release_tag"], "v0.10.0-pr5457.1")

    def test_candidate_lock_moves_only_the_upstream_pin(self):
        candidate = release_policy.candidate_plan(self.plan, "v0.9.6", "b" * 40, "e" * 40)
        self.assertEqual(candidate["version"], "0.9.6")
        self.assertEqual(candidate["release"], "v0.9.6-pr5457.1")
        self.assertEqual(
            candidate["upstream"], {"tag": "v0.9.6", "commit": "b" * 40, "ghostty": "e" * 40}
        )
        for key in ("publisher", "local_patches", "rust", "zig", "schema"):
            self.assertEqual(candidate[key], self.plan[key])

    def test_candidate_lock_rejects_preview_and_short_commits(self):
        with self.assertRaises(release_policy.PolicyError):
            release_policy.candidate_plan(
                self.plan, "preview-2026-12-05-47171967debc", "b" * 40, "e" * 40
            )
        with self.assertRaises(release_policy.PolicyError):
            release_policy.candidate_plan(self.plan, "v0.9.6", "abc123", "e" * 40)
        with self.assertRaises(release_policy.PolicyError):
            release_policy.candidate_plan(self.plan, "v0.9.6", "b" * 40, "main")

    def test_release_suffix_comes_from_the_locked_recipe(self):
        plan = copy.deepcopy(self.plan)
        plan["release"] = "v0.9.5-command-copy.2"
        self.assertEqual(
            release_policy.release_tag_for(plan, "0.9.6"),
            "v0.9.6-command-copy.1",
        )


class CoverageIntegrityTests(unittest.TestCase):
    def setUp(self):
        lock = Path(__file__).resolve().parents[1] / "build.lock"
        self.plan = json.loads(lock.read_text(encoding="utf-8"))
        self.plan["version"] = "0.9.5"
        self.plan["release"] = "v0.9.5-pr5457.4"
        self.plan["upstream"] = {"tag": "v0.9.5", "commit": "c" * 40, "ghostty": "d" * 40}

    def test_empty_asset_published_release_is_not_coverage(self):
        with self.assertRaises(release_policy.PolicyError):
            release_policy.decide(
                self.plan,
                upstream("v0.9.5"),
                [downstream("v0.9.5-pr5457.4", assets=[])],
            )

    def test_archive_version_must_match_release_tag(self):
        with self.assertRaises(release_policy.PolicyError):
            release_policy.decide(
                self.plan,
                upstream("v0.9.5"),
                [downstream("v0.9.5-pr5457.4", assets=release_policy.expected_assets("0.9.4"))],
            )

    def test_ancient_incomplete_release_does_not_block(self):
        decision = release_policy.decide(
            self.plan,
            upstream("v0.9.5"),
            [
                downstream("v0.9.5-pr5457.4"),
                downstream("v0.9.0-pr5457.1", immutable=False, assets=[]),
            ],
        )
        self.assertEqual(decision["action"], "none")

    def test_locked_unpublished_resumes_without_upstream_stable(self):
        decision = release_policy.decide(self.plan, None, [downstream("v0.9.4-pr5457.1")])
        self.assertEqual(decision["action"], "resume")


if __name__ == "__main__":
    unittest.main()
