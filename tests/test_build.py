"""Verify the independent hc-tui lock, source replay, and package set."""

import copy
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build  # noqa: E402


class HcTuiTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.plan = build.load_plan(build.ROOT / "build.lock")

    def load(self, plan):
        path = self.root / "build.lock"
        path.write_text(json.dumps(plan), encoding="utf-8")
        return build.load_plan(path)

    def test_release_identity_uses_locked_version_and_publisher(self):
        stamp = build.version_stamp(self.plan)
        self.assertTrue(stamp["reported_version"].startswith(self.plan["version"] + "+"))
        self.assertTrue(stamp["build_label"].startswith(self.plan["publisher"] + "."))

    def test_patch_path_cannot_escape_recipe(self):
        self.plan["local_patches"][0]["file"] = "../hc-tui-escaped.patch"
        with self.assertRaises(build.BuildError):
            self.load(self.plan)

    def test_release_tag_must_carry_the_upstream_version(self):
        self.plan["release"] = "v0.0.0-nav.1"
        with self.assertRaises(build.BuildError):
            self.load(self.plan)

    def test_rejects_moving_ghostty_ref(self):
        self.plan["upstream"]["ghostty"] = "main"
        with self.assertRaises(build.BuildError):
            self.load(self.plan)

    def test_remote_tag_absence_is_successful_empty_lookup(self):
        source = self.source_fixture()
        self.assertIsNone(build.remote_tag(source, source.as_uri(), "refs/tags/v0.0.0-missing.1"))

    def test_remote_tag_lightweight_ref(self):
        source = self.source_fixture()
        ref = f"refs/tags/{self.plan['upstream']['tag']}"
        self.assertEqual(
            build.remote_tag(source, source.as_uri(), ref),
            self.plan["upstream"]["commit"],
        )

    def test_remote_tag_peels_annotated_tag(self):
        source = self.source_fixture()
        self.git(source, "tag", "-a", "v0.0.0-fixture.1", "-m", "annotated")
        self.assertEqual(
            build.remote_tag(source, source.as_uri(), "refs/tags/v0.0.0-fixture.1"),
            self.plan["upstream"]["commit"],
        )

    def test_remote_tag_lookup_failure_is_not_absence(self):
        source = self.source_fixture()
        with self.assertRaises(build.GitFailure):
            build.remote_tag(source, (self.root / "missing-remote").as_uri(), "refs/tags/v0.0.0")

    def test_remote_tag_malformed_oid_is_rejected(self):
        ref = "refs/tags/v0.0.0"
        with patch.object(build, "git", return_value=f"short\t{ref}\n".encode()):
            with self.assertRaisesRegex(build.BuildError, "malformed remote tag"):
                build.remote_tag(self.root, "origin", ref)

    def test_remote_tag_duplicate_ref_is_rejected(self):
        ref = "refs/tags/v0.0.0"
        rows = f"{'a' * 40}\t{ref}\n" * 2
        with patch.object(build, "git", return_value=rows.encode()):
            with self.assertRaisesRegex(build.BuildError, "malformed remote tag"):
                build.remote_tag(self.root, "origin", ref)

    def test_remote_tag_peeled_without_direct_ref_is_rejected(self):
        ref = "refs/tags/v0.0.0"
        with patch.object(build, "git", return_value=f"{'a' * 40}\t{ref}^{{}}\n".encode()):
            with self.assertRaisesRegex(build.BuildError, "lacks its direct ref"):
                build.remote_tag(self.root, "origin", ref)

    def test_remote_tag_unrelated_ref_is_rejected(self):
        ref = "refs/tags/v0.0.0"
        with patch.object(build, "git", return_value=f"{'a' * 40}\trefs/tags/v0.0.1\n".encode()):
            with self.assertRaisesRegex(build.BuildError, "malformed remote tag"):
                build.remote_tag(self.root, "origin", ref)

    def test_resolver_runs_from_trusted_policy_worktree_with_own_origin(self):
        remote = self.source_fixture()
        tag = "v0.0.0-fixture.1"
        self.git(remote, "tag", "-a", tag, "-m", "fixture tag")
        policy = self.root / "policy-source"
        self.create_repo(policy)
        (policy / "scripts").mkdir()
        (policy / "scripts/build.py").write_bytes(Path(build.__file__).read_bytes())
        (policy / "build.lock").write_bytes((build.ROOT / "build.lock").read_bytes())
        self.git(policy, "add", ".")
        self.git(policy, "commit", "-qm", "policy source")
        self.git(policy, "remote", "add", "origin", remote.as_uri())
        trusted = self.root / "trusted-policy"
        self.git(policy, "worktree", "add", "-q", "--detach", str(trusted), "HEAD")
        result = subprocess.check_output(
            [sys.executable, str(trusted / "scripts/build.py"), "resolve-tag", tag],
            cwd=self.root,
            text=True,
            timeout=10,
        ).strip()
        self.assertEqual(result, self.plan["upstream"]["commit"])

    def git(self, repo, *args):
        return subprocess.check_output(
            ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", *args],
            text=True,
        ).strip()

    def create_repo(self, path):
        path.mkdir(parents=True)
        self.git(path, "init", "-q", "--initial-branch=main")
        self.git(path, "config", "user.name", "Fixture")
        self.git(path, "config", "user.email", "fixture@example.invalid")

    def source_fixture(self):
        """Construct a tagged source with a genuine, pinned local gitlink and patch."""
        ghostty = self.root / "ghostty"
        self.create_repo(ghostty)
        (ghostty / "LICENSE").write_text("fixture license", encoding="utf-8")
        self.git(ghostty, "add", ".")
        self.git(ghostty, "commit", "-qm", "ghostty fixture")
        source = self.root / "source"
        self.create_repo(source)
        version = self.plan["version"]
        (source / "Cargo.toml").write_text(
            f'[workspace.package]\nversion = "{version}"\n', encoding="utf-8"
        )
        client = source / "crates/hc-tui"
        client.mkdir(parents=True)
        (client / "Cargo.toml").write_text(
            "[package]\nversion.workspace = true\n", encoding="utf-8"
        )
        file = source / "fixture"
        file.write_text("upstream\n", encoding="utf-8")
        self.git(
            source,
            "-c",
            "protocol.file.allow=always",
            "submodule",
            "add",
            "-q",
            ghostty.as_uri(),
            build.GHOSTTY,
        )
        self.git(source, "add", ".")
        self.git(source, "commit", "-qm", "source fixture")
        self.git(source, "tag", self.plan["upstream"]["tag"])
        self.plan["upstream"]["commit"] = self.git(source, "rev-parse", "HEAD")
        self.plan["upstream"]["ghostty"] = self.git(ghostty, "rev-parse", "HEAD")
        file.write_text("patched\n", encoding="utf-8")
        delta = build.git(source, "diff", "--binary")
        directory = self.root / "patches"
        directory.mkdir()
        file_name = "hc-tui-fixture.patch"
        (directory / file_name).write_bytes(delta)
        self.plan["local_patches"] = [
            {"file": file_name, "sha256": hashlib.sha256(delta).hexdigest()},
        ]
        return source

    def test_replays_exact_source_and_submodule_in_a_disposable_checkout(self):
        source = self.source_fixture()
        target = self.root / "prepared"
        with (
            patch.object(build, "ROOT", self.root),
            patch.dict(os.environ, {"GIT_ALLOW_PROTOCOL": "file"}),
        ):
            tree = build.prepare(self.plan, target, source.as_uri())
        self.assertEqual((target / "fixture").read_text(encoding="utf-8"), "patched\n")
        self.assertEqual(tree, build.source_tree(self.plan, target))

    def test_moved_upstream_tag_cannot_prepare(self):
        source = self.source_fixture()
        self.plan["upstream"]["commit"] = "f" * 40
        target = self.root / "prepared"
        with (
            patch.object(build, "ROOT", self.root),
            patch.dict(os.environ, {"GIT_ALLOW_PROTOCOL": "file"}),
            self.assertRaisesRegex(build.BuildError, "not at the verified recipe commit"),
        ):
            build.prepare(self.plan, target, source.as_uri())
        self.assertFalse(target.exists())

    def test_wrong_ghostty_gitlink_cannot_prepare(self):
        source = self.source_fixture()
        self.plan["upstream"]["ghostty"] = "f" * 40
        target = self.root / "prepared"
        with (
            patch.object(build, "ROOT", self.root),
            patch.dict(os.environ, {"GIT_ALLOW_PROTOCOL": "file"}),
            self.assertRaisesRegex(build.BuildError, "locked Ghostty gitlink"),
        ):
            build.prepare(self.plan, target, source.as_uri())
        self.assertFalse(target.exists())

    def test_changed_patch_cannot_prepare(self):
        source = self.source_fixture()
        self.plan["local_patches"][0]["sha256"] = "f" * 64
        with (
            patch.object(build, "ROOT", self.root),
            self.assertRaisesRegex(build.BuildError, "locked SHA-256"),
        ):
            build.prepare(self.plan, self.root / "prepared", source.as_uri())

    def test_candidate_drift_does_not_publish_partial_source(self):
        source = self.source_fixture()
        (source / "fixture").write_text("development change\n", encoding="utf-8")
        self.git(source, "add", ".")
        self.git(source, "commit", "-qm", "candidate changes the patched line")
        candidate = self.git(source, "rev-parse", "HEAD")
        target = self.root / "candidate"
        with (
            patch.object(build, "ROOT", self.root),
            patch.dict(os.environ, {"GIT_ALLOW_PROTOCOL": "file"}),
            self.assertRaises(build.ReplayConflict),
        ):
            build.prepare(self.plan, target, source.as_uri(), candidate_base=candidate)
        self.assertFalse(target.exists())

    def test_malformed_candidate_patch_is_not_advisory_drift(self):
        source = self.source_fixture()
        entry = self.plan["local_patches"][0]
        delta = b"not a patch\n"
        (self.root / "patches" / entry["file"]).write_bytes(delta)
        entry["sha256"] = hashlib.sha256(delta).hexdigest()
        with (
            patch.object(build, "ROOT", self.root),
            patch.dict(os.environ, {"GIT_ALLOW_PROTOCOL": "file"}),
            self.assertRaises(build.GitFailure),
        ):
            build.prepare(
                self.plan,
                self.root / "candidate",
                source.as_uri(),
                candidate_base=self.plan["upstream"]["commit"],
            )

    def package_fixture(self):
        """Create flat native-format archive fixtures with distinct executable hashes."""
        src = self.root / "src"
        dist = self.root / "dist"
        for path in build.ARCHIVE_MEMBERS.values():
            file = src / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("fixture\n", encoding="utf-8")
        for platform, (target, _) in build.TARGETS.items():
            binary = src / "target" / target / "release" / "hc-tui"
            binary.parent.mkdir(parents=True)
            version = build.version_stamp(self.plan)["reported_version"]
            binary.write_text(f"#!/bin/sh\n# {target}\nprintf 'hc-tui {version}\\n'\n")
            binary.chmod(0o755)
            with patch.object(build, "source_tree", return_value="b" * 40):
                build.package(self.plan, src, dist, platform)
        build.manifest(self.plan, dist)
        return dist

    def test_manifest_has_four_archive_and_executable_digests(self):
        dist = self.package_fixture()
        data = json.loads((dist / build.PROVENANCE).read_text(encoding="utf-8"))
        self.assertEqual(set(build.TARGETS), {asset["platform"] for asset in data["assets"]})
        for kind in ("archive_sha256", "binary_sha256"):
            self.assertEqual(4, len({asset[kind] for asset in data["assets"]}))

    def test_archive_digest_change_is_rejected(self):
        dist = self.package_fixture()
        archive = dist / build.archive_name(self.plan, "linux-x86_64")
        data = archive.read_bytes()
        archive.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        # A changed archive must fail even when its internal member is unchanged.
        with self.assertRaises((build.BuildError, tarfile.TarError, OSError, EOFError)):
            build.manifest(self.plan, dist)

    def test_binary_digest_change_is_rejected(self):
        dist = self.package_fixture()
        metadata = dist / "metadata-linux-x86_64.json"
        data = json.loads(metadata.read_text(encoding="utf-8"))
        data["binary_sha256"] = "f" * 64
        build.write_json(metadata, data)
        with self.assertRaisesRegex(build.BuildError, "differs from the native job record"):
            build.manifest(self.plan, dist)

    def test_non_file_archive_member_is_rejected(self):
        archive = self.root / "fake.tar.gz"
        with tarfile.open(archive, "w:gz") as package:
            for name in build.ARCHIVE_MEMBERS:
                member = tarfile.TarInfo(name)
                member.size = 1
                package.addfile(member, io.BytesIO(b"x"))
            executable = tarfile.TarInfo("./hc-tui")
            executable.type = tarfile.SYMTYPE
            executable.linkname = "/bin/sh"
            package.addfile(executable)
        with self.assertRaisesRegex(build.BuildError, "non-file member"):
            build.archive_binary_digest(archive)

    def test_mixed_source_trees_are_rejected(self):
        dist = self.package_fixture()
        metadata = dist / "metadata-macos-aarch64.json"
        data = json.loads(metadata.read_text(encoding="utf-8"))
        data["tree"] = "c" * 40
        build.write_json(metadata, data)
        with self.assertRaisesRegex(build.BuildError, "different patched source trees"):
            build.manifest(self.plan, dist)

    def test_hosted_release_must_match_exactly(self):
        dist = self.package_fixture()
        names = [build.archive_name(self.plan, platform) for platform in build.TARGETS]
        names.extend([build.PROVENANCE, build.CHECKSUMS])
        draft = {
            "tagName": self.plan["release"],
            "isDraft": True,
            "isPrerelease": False,
            "isImmutable": False,
            "assets": [
                {"name": name, "digest": f"sha256:{build.digest(dist / name)}"} for name in names
            ],
        }
        build.verify_upload(self.plan, dist, draft)
        tampered = copy.deepcopy(draft)
        tampered["assets"][0]["digest"] = "sha256:" + "f" * 64
        with self.assertRaises(build.BuildError):
            build.verify_upload(self.plan, dist, tampered)
        published = {**draft, "isDraft": False}
        with self.assertRaises(build.BuildError):
            build.verify_upload(self.plan, dist, published, published=True)
        build.verify_upload(self.plan, dist, {**published, "isImmutable": True}, published=True)
        with self.assertRaises(build.BuildError):
            build.verify_upload(
                self.plan, dist, {**published, "isImmutable": True, "isPrerelease": True},
                published=True,
            )
