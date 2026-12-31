#!/usr/bin/env python3
"""Decide whether a new upstream stable hc-tui release needs publishing.

This mirrors the tmux-builds auto-release policy: a daily schedule checks
the latest official upstream stable release, publishes a downstream build
when no published downstream release covers it, and otherwise does
nothing. Preview and development builds never trigger a release. The
decision is pure data in, data out; the workflow owns every API call and
every write, so the policy is unit-testable without a live repository.
"""

import argparse
import json
import re
import sys
from pathlib import Path

from build import CHECKSUMS, PROVENANCE, TARGETS, archive_name

ROOT = Path(__file__).resolve().parents[1]
VERSION = re.compile(r"([0-9]+)\.([0-9]+)\.([0-9]+)")
UPSTREAM_TAG = re.compile(r"v([0-9]+\.[0-9]+\.[0-9]+)")
# Downstream tags look like v0.1.59-nav.1: upstream version, a suffix
# naming the carried delta, and a downstream revision.
DOWNSTREAM_TAG = re.compile(r"v([0-9]+\.[0-9]+\.[0-9]+)-([a-z0-9]+(?:[.-][a-z0-9]+)*)")
SHA = re.compile(r"[a-f0-9]{40}")


class PolicyError(Exception):
    """The release state is inconsistent; fail visibly, publish nothing."""


def parse_version(version: str) -> tuple[int, int, int]:
    match = VERSION.fullmatch(version)
    if not match:
        raise PolicyError(f"invalid version: {version!r}")
    return tuple(int(part) for part in match.groups())


def downstream_version(tag: str) -> str | None:
    """Return the upstream version a downstream release tag carries."""
    match = DOWNSTREAM_TAG.fullmatch(tag) or UPSTREAM_TAG.fullmatch(tag)
    return match.group(1) if match else None


DOWNSTREAM_KEY = re.compile(
    r"v([0-9]+)\.([0-9]+)\.([0-9]+)-([a-z0-9]+(?:[.-][a-z0-9]+)*)\.([0-9]+)"
)


def downstream_key(tag: str) -> tuple | None:
    """Parse a downstream tag into (base..., delta, revision).

    The delta name carries no order: a renamed delta on the same base
    is a successor, never an older release, mirroring the consumer
    downgrade guard. Only base, and revision within one delta, order.

    None for a tag consumers cannot float to (plain upstream tag,
    uppercase delta, missing revision): the Dotfiles installer rejects
    those, so they must never count as coverage or latest.
    """
    match = DOWNSTREAM_KEY.fullmatch(tag or "")
    if not match:
        return None
    return (
        int(match.group(1)),
        int(match.group(2)),
        int(match.group(3)),
        match.group(4),
        int(match.group(5)),
    )


def expected_assets(version: str) -> set[str]:
    """Return the exact archive names and manifests for this upstream version."""
    return {
        *(archive_name({"version": version}, platform) for platform in TARGETS),
        PROVENANCE,
        CHECKSUMS,
    }


def release_tag_for(plan: dict, version: str) -> str:
    """Derive the first downstream revision tag for a new upstream base.

    The suffix naming the carried delta comes from the current locked
    release (v0.1.59-nav.1 -> nav), never from a hardcoded string, so
    dropping or changing the delta in build.lock renames future releases
    automatically. A new upstream base restarts the revision at 1.
    """
    current = DOWNSTREAM_TAG.fullmatch(plan["release"])
    if not current or current.group(1) != plan["version"]:
        raise PolicyError("locked release tag does not match the locked version")
    suffix = current.group(2)
    base = re.sub(r"\.[0-9]+$", "", suffix)
    return f"v{version}-{base}.1"


def candidate_plan(
    plan: dict, upstream_tag: str, upstream_commit: str, ghostty_commit: str
) -> dict:
    """Return the build.lock recipe for a new upstream stable release.

    Only the upstream pin and the derived release identity move. The
    Ghostty gitlink from that source tree is pinned too. Local patches,
    toolchains, and publisher carry over unchanged from the reviewed
    recipe. If the patches no longer replay, the build fails.
    """
    match = UPSTREAM_TAG.fullmatch(upstream_tag)
    if not match:
        raise PolicyError(f"upstream tag is not a stable release tag: {upstream_tag!r}")
    if not SHA.fullmatch(upstream_commit) or not SHA.fullmatch(ghostty_commit):
        raise PolicyError("upstream and Ghostty commits must be full Git commit IDs")
    version = match.group(1)
    candidate = json.loads(json.dumps(plan))
    candidate["version"] = version
    candidate["release"] = release_tag_for(plan, version)
    candidate["upstream"] = {
        "tag": upstream_tag,
        "commit": upstream_commit,
        "ghostty": ghostty_commit,
    }
    return candidate


def decide(plan: dict, upstream_latest: dict | None, downstream: list[dict]) -> dict:
    """Classify the daily check: none, new, or resume.

    ``upstream_latest`` is the GitHub "latest release" object for the
    upstream repository (already stable-only by API semantics) or None
    when upstream has no stable release. ``downstream`` is this
    repository's release list. Downstream releases are full (never
    prerelease) so consumers can float to GitHub's latest release;
    historical prereleases are ignored and never count as coverage.
    """
    locked = parse_version(plan["version"])
    published = [
        release
        for release in downstream
        if release.get("draft") is False
        and release.get("prerelease") is False
        and downstream_key(release.get("tag_name", ""))
    ]
    # Integrity is enforced only on releases that could count as coverage
    # (version at or beyond the lock). Ancient superseded releases are
    # history: a pre-immutable-era or smaller-asset-set release must not
    # block every future decide.
    for release in published:
        version = parse_version(downstream_version(release["tag_name"]))
        if version < locked:
            continue
        assets = [asset.get("name") for asset in release.get("assets", [])]
        expected = expected_assets(downstream_version(release["tag_name"]))
        if len(assets) != len(expected) or set(assets) != expected:
            raise PolicyError(
                f"published downstream release {release['tag_name']} is missing "
                "expected assets; reconcile it manually"
            )
        if release.get("immutable") is not True:
            raise PolicyError(
                f"published downstream release {release['tag_name']} is not "
                "immutable; reconcile it manually"
            )
    covered = max(
        (parse_version(downstream_version(release["tag_name"])) for release in published),
        default=None,
    )
    # GitHub's latest pointer is publication order, and consumers float to
    # it. A delayed older-base publish would regress latest while coverage
    # still reads current, so name that divergence instead of going quiet.
    # The release list arrives newest first, as the API returns it.
    newest_full = [
        release
        for release in downstream
        if release.get("draft") is False and release.get("prerelease") is False
    ]
    if newest_full and downstream_key(newest_full[0].get("tag_name", "")) is None:
        raise PolicyError(
            f"latest downstream release {newest_full[0].get('tag_name')} is not a "
            "delta revision tag; consumers float to latest and cannot install it"
        )
    if published:
        latest_key = downstream_key(published[0]["tag_name"])
        regressed = any(
            (key := downstream_key(release["tag_name"]))[:3] > latest_key[:3]
            or (
                key[:3] == latest_key[:3]
                and key[3] == latest_key[3]
                and key[4] > latest_key[4]
            )
            for release in published
        )
        if regressed:
            raise PolicyError(
                f"latest downstream release {published[0]['tag_name']} is older "
                "than the newest published revision; consumers float to latest, "
                "so publish a newer revision to move them forward"
            )
    # A prerelease at or past the locked frontier is invisible to
    # consumers. Fail visibly rather than letting it strand as a silent
    # resume/no-op. Historical prereleases stay quiet: superseded
    # revisions below the lock, anything a same-delta full release
    # covers, and anything a newer full release has moved past.
    locked_key = downstream_key(plan["release"])
    for index, release in enumerate(downstream):
        key = downstream_key(release.get("tag_name", ""))
        if (
            release.get("draft") is not False
            or release.get("prerelease") is not True
            or key is None
            or key[:3] < locked
            or (
                locked_key is not None
                and key[:4] == locked_key[:4]
                and key[4] < locked_key[4]
            )
        ):
            continue
        covered_by_full = any(
            (full := downstream_key(other["tag_name"]))[:4] == key[:4]
            and full[4] >= key[4]
            for other in published
        )
        superseded = any(
            other.get("draft") is False
            and other.get("prerelease") is False
            and downstream_key(other.get("tag_name", ""))
            and downstream_key(other["tag_name"])[:3] >= key[:3]
            for other in downstream[:index]
        )
        if not covered_by_full and not superseded:
            raise PolicyError(
                f"downstream release {release['tag_name']} is a prerelease; "
                "consumers float to the latest full release and cannot see it"
            )

    upstream = None
    upstream_tag = None
    upstream_version = None
    if (
        upstream_latest is not None
        and upstream_latest.get("draft") is False
        and upstream_latest.get("prerelease") is False
    ):
        match = UPSTREAM_TAG.fullmatch(upstream_latest.get("tag_name", ""))
        if not match:
            raise PolicyError(
                f"unexpected upstream stable release tag: {upstream_latest.get('tag_name')!r}"
            )
        upstream_tag = upstream_latest["tag_name"]
        upstream_version = match.group(1)
        upstream = parse_version(upstream_version)

    # The lock is satisfied only by its own revision (or a newer
    # same-delta revision, or any newer base) published full. An older
    # revision covering the base does not publish a manual revision
    # bump, so that state resumes instead of going quiet.
    locked_published = locked_key is not None and any(
        (key := downstream_key(release["tag_name"]))[:3] > locked
        or (key[:4] == locked_key[:4] and key[4] >= locked_key[4])
        for release in published
    )
    if locked_published and (upstream is None or covered >= upstream):
        return {"action": "none", "reason": "locked version already published downstream"}
    if not locked_published:
        # The pin already moved but no published release covers it: an
        # interrupted auto-release (or a manual pin bump) left the locked
        # release unpublished. Resume the locked version first, even if
        # upstream has since shipped a newer stable or yanked its stable
        # releases, so the pin never strands without its release. The
        # workflow verifies auto-release provenance before publishing; a
        # manual pin bump follows the publish procedure in README.md.
        return {
            "action": "resume",
            "reason": f"{plan['release']} is locked but not published",
            "release_tag": plan["release"],
            "upstream_tag": plan["upstream"]["tag"],
            "upstream_version": plan["version"],
        }
    if upstream is None:
        return {"action": "none", "reason": "upstream has no stable release"}
    if upstream <= locked:
        return {
            "action": "none",
            "reason": f"upstream stable {upstream_tag} is not newer than the locked pin",
        }
    return {
        "action": "new",
        "reason": f"upstream stable {upstream_tag} is newer than the locked pin",
        "release_tag": release_tag_for(plan, upstream_version),
        "upstream_tag": upstream_tag,
        "upstream_version": upstream_version,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    cmds = parser.add_subparsers(dest="command", required=True)
    decide_cmd = cmds.add_parser("decide")
    decide_cmd.add_argument("--upstream-json", type=Path, required=True)
    decide_cmd.add_argument("--downstream-json", type=Path, required=True)
    lock_cmd = cmds.add_parser("candidate-lock")
    lock_cmd.add_argument("--upstream-tag", required=True)
    lock_cmd.add_argument("--upstream-commit", required=True)
    lock_cmd.add_argument("--upstream-ghostty", required=True)
    lock_cmd.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        plan = json.loads((ROOT / "build.lock").read_text(encoding="utf-8"))
        if args.command == "decide":
            upstream = json.loads(args.upstream_json.read_text(encoding="utf-8"))
            downstream = json.loads(args.downstream_json.read_text(encoding="utf-8"))
            if not isinstance(downstream, list):
                raise PolicyError("downstream releases must be a JSON list")
            print(json.dumps(decide(plan, upstream, downstream), sort_keys=True))
        else:
            candidate = candidate_plan(
                plan,
                args.upstream_tag,
                args.upstream_commit,
                args.upstream_ghostty,
            )
            args.out.write_text(json.dumps(candidate, indent=2) + "\n", encoding="utf-8")
            print(json.dumps({"release_tag": candidate["release"]}, sort_keys=True))
    except (PolicyError, OSError, ValueError, KeyError, TypeError) as error:
        print(f"hc-tui-builds: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
