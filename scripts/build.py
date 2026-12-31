#!/usr/bin/env python3
"""Prepare an independent, pinned hc-tui recipe and verify its release archives."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = "https://github.com/followcat/hc-tui.git"
TARGETS = {
    "linux-x86_64": ("x86_64-unknown-linux-musl", "ubuntu-24.04"),
    "linux-aarch64": ("aarch64-unknown-linux-musl", "ubuntu-24.04-arm"),
    "macos-x86_64": ("x86_64-apple-darwin", "macos-15-intel"),
    "macos-aarch64": ("aarch64-apple-darwin", "macos-15"),
}
SHA = re.compile(r"[a-f0-9]{40}")
SHA256 = re.compile(r"[a-f0-9]{64}")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
PUBLISHER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?")
PATCH_NAME = re.compile(r"hc-tui-[a-z0-9]+(?:-[a-z0-9]+)*\.patch")
GIT_PATH = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*")
GHOSTTY = "vendor/ghostty"
ARCHIVE_MEMBERS = {
    "./LICENSE": "LICENSE",
    "./NOTICE": "NOTICE",
    "./README.md": "dist/README.md",
    "./GHOSTTY-LICENSE": f"{GHOSTTY}/LICENSE",
}
PROVENANCE = "snapshot.lock"
CHECKSUMS = "SHA256SUMS"
CANDIDATE_DRIFT = 3


class BuildError(Exception):
    """Expected failure in source or artifact validation."""


class GitFailure(BuildError):
    """A Git command failed with an observable exit status."""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


class ReplayConflict(BuildError):
    """A reviewed delta did not apply to the checked-out tree."""


@dataclass(frozen=True)
class DevelopmentOverride:
    """Replacement hunks for a reviewed subset of an existing release patch."""

    paths: tuple[str, ...]
    delta: bytes


def git(cwd: Path, *args: str, stdin: bytes | None = None) -> bytes:
    """Run Git in an isolated checkout without hooks or custom diff drivers."""
    command = ["git", "-C", str(cwd), "-c", "core.hooksPath=/dev/null", *args]
    result = subprocess.run(command, input=stdin, capture_output=True, check=False, timeout=300)
    if result.returncode:
        details = result.stderr.decode(errors="replace").strip()
        raise GitFailure(f"git {args[0]} failed: {details}", result.returncode)
    return result.stdout


def remote_tag(repo: Path, remote: str, ref: str) -> str | None:
    """Resolve an exact remote tag, returning None only for a successful empty lookup."""
    peeled = f"{ref}^{{}}"
    # Git's default successful empty response distinguishes a missing
    # ref from network/authentication failures. The GitHub commits API
    # can report a missing tag as HTTP 422 rather than HTTP 404.
    rows = git(repo, "ls-remote", "--tags", remote, ref, peeled).decode().splitlines()
    if not rows:
        return None
    refs = {}
    for row in rows:
        fields = row.split("\t")
        if len(fields) != 2:
            raise BuildError(f"malformed remote tag response for {ref}")
        oid, name = fields
        if not SHA.fullmatch(oid) or name not in (ref, peeled) or name in refs:
            raise BuildError(f"malformed remote tag response for {ref}")
        refs[name] = oid
    if ref not in refs:
        raise BuildError(f"remote tag response lacks its direct ref for {ref}")
    return refs.get(peeled, refs[ref])


def require_tag(repo: Path, remote: str, ref: str, expected: str) -> None:
    """Verify the remote tag, peeling it when annotated."""
    if remote_tag(repo, remote, ref) != expected:
        raise BuildError(f"remote {ref} is not at the verified recipe commit {expected}")


def apply_delta(
    src: Path, delta: bytes, label: str, *, exclude: tuple[str, ...] = ()
) -> None:
    """Separate non-applicability from Git and recipe failures for health checks."""
    args = ("--index", "--whitespace=nowarn", *(f"--exclude={path}" for path in exclude), "-")
    try:
        git(src, "apply", "--check", *args, stdin=delta)
    except GitFailure as error:
        if error.status == 1:
            raise ReplayConflict(f"{label} cannot be replayed: {error}") from error
        raise
    git(src, "apply", *args, stdin=delta)


def read_patch(path: Path, sha256: str) -> bytes:
    """Require a regular patch whose bytes match the reviewed lock."""
    if path.is_symlink() or not path.is_file():
        raise BuildError(f"missing regular local patch: {path.name}")
    delta = path.read_bytes()
    if hashlib.sha256(delta).hexdigest() != sha256:
        raise BuildError(f"local patch {path.name} does not match the locked SHA-256")
    return delta


def digest(path: Path) -> str:
    """Hash exact binary bytes without loading a complete binary into memory."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_json(path: Path, value: dict) -> None:
    """Write a stable machine-readable artifact."""
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def load_plan(path: Path) -> dict:
    """Read the hc-tui lock, with exact source, toolchain and patch pins."""
    plan = json.loads(path.read_text(encoding="utf-8"))
    if (
        plan.keys()
        != {"schema", "release", "version", "publisher", "rust", "zig", "upstream", "local_patches"}
        or plan["schema"] != 1
    ):
        raise BuildError("unsupported build.lock schema")
    for field in ("version", "rust", "zig"):
        if not VERSION.fullmatch(plan[field]):
            raise BuildError(f"invalid {field} pin")
    if not PUBLISHER.fullmatch(plan["publisher"]):
        raise BuildError("publisher must be one GitHub-owner label component")
    tag_prefix = f"v{plan['version']}-"
    if not re.fullmatch(rf"{re.escape(tag_prefix)}[a-z0-9]+(?:[.-][a-z0-9]+)*", plan["release"]):
        raise BuildError("hc-tui release tag and upstream version do not agree")
    upstream = plan["upstream"]
    if (
        upstream.keys() != {"tag", "commit", "ghostty"}
        or upstream["tag"] != f"v{plan['version']}"
        or not all(SHA.fullmatch(upstream[key]) for key in ("commit", "ghostty"))
    ):
        raise BuildError("upstream source and Ghostty submodule require full Git commit pins")
    patches = plan["local_patches"]
    if not isinstance(patches, list) or not patches:
        raise BuildError("local_patches must be a nonempty ordered list")
    seen = set()
    for entry in patches:
        if (
            not isinstance(entry, dict)
            or entry.keys() != {"file", "sha256"}
            or not PATCH_NAME.fullmatch(entry["file"])
            or not SHA256.fullmatch(entry["sha256"])
            or entry["file"] in seen
        ):
            raise BuildError("local patches must have unique hc-tui filenames and full SHA-256")
        seen.add(entry["file"])
    return plan


def version_stamp(plan: dict) -> dict[str, str]:
    """Derive a CLI-only build label from the reviewed release identity."""
    revision = plan["release"].removeprefix(f"v{plan['version']}-")
    label = f"{plan['publisher']}.{revision}"
    return {"build_label": label, "reported_version": f"{plan['version']}+{label}"}


def source_tree(plan: dict, src: Path, *, candidate_base: str | None = None) -> str:
    """Confirm the checked-out commit, staged tree, and vendored dependency agree."""
    if git(src, "rev-parse", "HEAD").decode().strip() != (
        plan["upstream"]["commit"] if candidate_base is None else candidate_base
    ):
        raise BuildError("source checkout does not match the upstream commit")
    staged_ghostty = git(src, "ls-files", "--stage", GHOSTTY).decode().split()
    # Candidate replays keep the gitlink supplied by that exact upstream
    # tree. Release builds additionally require the reviewed lock pin.
    upstream_ghostty = git(src, "rev-parse", f"HEAD:{GHOSTTY}").decode().strip()
    if (
        not SHA.fullmatch(upstream_ghostty)
        or staged_ghostty != ["160000", upstream_ghostty, "0", GHOSTTY]
        or (candidate_base is None and upstream_ghostty != plan["upstream"]["ghostty"])
    ):
        raise BuildError("source Git index does not match the locked Ghostty gitlink")
    if git(src / GHOSTTY, "rev-parse", "HEAD").decode().strip() != upstream_ghostty:
        raise BuildError("checked-out Ghostty source does not match the gitlink")
    git(src, "diff", "--quiet", "--ignore-submodules=untracked")
    cargo = tomllib.loads((src / "Cargo.toml").read_text(encoding="utf-8"))
    client = tomllib.loads((src / "crates/hc-tui/Cargo.toml").read_text(encoding="utf-8"))
    if client["package"]["version"] != {"workspace": True} or (
        candidate_base is None and cargo["workspace"]["package"]["version"] != plan["version"]
    ):
        raise BuildError("prepared source does not report the locked Cargo version")
    return git(src, "write-tree").decode().strip()


def development_overrides(plan: dict) -> dict[str, DevelopmentOverride]:
    """Read optional compatibility hunks that are never part of a release plan.

    Development overrides let the exact release patches keep replaying on
    the pinned stable while a reviewed subset of their paths is replaced
    on a development candidate base (see scripts/rebase-drift.py). They
    are candidate-only: pinned preparation never reads them.
    """
    path = ROOT / "development.lock"
    if not path.exists() and not path.is_symlink():
        return {}
    if path.is_symlink() or not path.is_file():
        raise BuildError("development.lock must be a regular file")
    lock = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(lock, dict)
        or lock.keys() != {"schema", "verified_on", "overrides"}
        or lock["schema"] != 1
        or not isinstance(lock["verified_on"], str)
        or not SHA.fullmatch(lock["verified_on"])
        or not isinstance(lock["overrides"], list)
    ):
        raise BuildError("invalid development.lock schema")
    release_patches = {patch["file"]: patch["sha256"] for patch in plan["local_patches"]}
    overrides = {}
    for entry in lock["overrides"]:
        if (
            not isinstance(entry, dict)
            or entry.keys() != {"file", "sha256", "release_sha256", "replaces"}
            or not isinstance(entry["file"], str)
            or entry["file"] not in release_patches
            or entry["file"] in overrides
            or not isinstance(entry["sha256"], str)
            or not SHA256.fullmatch(entry["sha256"])
            or not isinstance(entry["replaces"], list)
            or not entry["replaces"]
        ):
            raise BuildError("invalid development patch override")
        name = entry["file"]
        if entry["release_sha256"] != release_patches[name]:
            raise BuildError(f"development override for {name}: release patch no longer matches")
        paths = entry["replaces"]
        if any(
            not isinstance(value, str)
            or not GIT_PATH.fullmatch(value)
            or {".", ".."}.intersection(value.split("/"))
            for value in paths
        ) or len(paths) != len(set(paths)):
            raise BuildError(f"development override for {name} needs unique literal Git paths")
        delta = read_patch(ROOT / "patches" / "development" / name, entry["sha256"])
        overrides[name] = DevelopmentOverride(tuple(paths), delta)
    return overrides


def patch_paths(src: Path, delta: bytes) -> set[str]:
    """Read the destinations in Git's NUL-terminated patch summary."""
    if not delta:
        # An empty override means upstream now supplies the replaced
        # paths' behavior; it edits nothing itself.
        return set()
    output = git(src, "apply", "--numstat", "-z", "-", stdin=delta)
    paths = set()
    for record in output.rstrip(b"\0").split(b"\0"):
        fields = record.split(b"\t", 2)
        if len(fields) != 3 or not fields[2]:
            raise BuildError("development overrides require ordinary Git patch paths")
        paths.add(fields[2].decode("utf-8"))
    return paths


def prepare(
    plan: dict, dest: Path, remote: str = UPSTREAM, candidate_base: str | None = None
) -> str:
    """Replay only reviewed patch bytes over pinned source and submodule."""
    if dest.exists() or dest.is_symlink():
        raise BuildError(f"source destination already exists: {dest}")
    patches = [
        (entry["file"], read_patch(ROOT / "patches" / entry["file"], entry["sha256"]))
        for entry in plan["local_patches"]
    ]
    upstream = plan["upstream"]
    base = upstream["commit"] if candidate_base is None else candidate_base
    if not SHA.fullmatch(base):
        raise BuildError("candidate base must be a full Git commit ID")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="hc-tui-source-", dir=dest.parent) as temporary:
        src = Path(temporary) / "src"
        src.mkdir()
        git(src, "init", "-q", "--template=")
        if candidate_base is None:
            require_tag(src, remote, f"refs/tags/{upstream['tag']}", upstream["commit"])
        git(src, "remote", "add", "origin", remote)
        git(src, "fetch", "--no-tags", "--depth=1", "origin", base)
        git(src, "checkout", "-q", "--detach", base)
        # Fetch the declared submodule before applying patches, from its
        # reviewed upstream URL. Verify the gitlink again after replay.
        git(src, "submodule", "update", "--init", "--depth=1", "--", GHOSTTY)
        overrides = development_overrides(plan) if candidate_base is not None else {}
        for name, delta in patches:
            label = f"local patch {name} on {base}"
            if override := overrides.get(name):
                replaced = set(override.paths)
                if not replaced <= patch_paths(src, delta):
                    raise BuildError(
                        f"development override for {name} lists unpatched release paths"
                    )
                if not patch_paths(src, override.delta) <= replaced:
                    raise BuildError(
                        f"development override for {name} has edits outside its replacement paths"
                    )
                apply_delta(src, delta, label, exclude=override.paths)
                before = git(src, "write-tree").decode().strip()
                if override.delta:
                    apply_delta(
                        src, override.delta, f"development override for {name} on {base}"
                    )
                # The patch summary only shows the destination of a rename.
                # Inspect the staged delta without rename detection so a
                # replacement cannot also delete an unlisted source file.
                changed = git(src, "diff", "--cached", "--name-only", "--no-renames", "-z", before)
                if not set(changed.decode().split("\0")[:-1]) <= replaced:
                    raise BuildError(
                        f"development override for {name} has edits outside its replacement paths"
                    )
            else:
                apply_delta(src, delta, label)
        tree = source_tree(plan, src, candidate_base=candidate_base)
        src.rename(dest)
    return tree


def archive_name(plan: dict, platform: str) -> str:
    target, _ = TARGETS[platform]
    return f"hc-tui-{plan['version']}-{target}.tar.gz"


def archive_binary_digest(path: Path) -> str:
    """Verify the exact flat archive inventory and hash the pinned executable member."""
    with tarfile.open(path, "r:gz") as archive:
        members = archive.getmembers()
        expected = {"./hc-tui", *ARCHIVE_MEMBERS}
        if len(members) != len(expected) or {member.name for member in members} != expected:
            raise BuildError(f"unexpected archive inventory: {path.name}")
        if any(not member.isfile() or member.size <= 0 for member in members):
            raise BuildError(f"archive contains an empty or non-file member: {path.name}")
        executable = archive.getmember("./hc-tui")
        if executable.mode & 0o111 != 0o111:
            raise BuildError(f"archive executable has incorrect permissions: {path.name}")
        stream = archive.extractfile(executable)
        if stream is None:
            raise BuildError(f"archive executable is missing: {path.name}")
        with stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()


def package(plan: dict, src: Path, dist: Path, platform: str) -> None:
    """Package and smoke-test the actual native binary, then record both digests."""
    tree = source_tree(plan, src)
    target, _ = TARGETS[platform]
    binary = src / "target" / target / "release" / "hc-tui"
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise BuildError(f"missing executable: {binary}")
    reported = subprocess.check_output([str(binary), "--version"], text=True, timeout=10).strip()
    if reported != f"hc-tui {version_stamp(plan)['reported_version']}":
        raise BuildError(f"unexpected executable version: {reported}")
    dist.mkdir(parents=True, exist_ok=True)
    path = dist / archive_name(plan, platform)
    with tarfile.open(path, "w:gz") as archive:
        files = {"./hc-tui": binary, **{name: src / file for name, file in ARCHIVE_MEMBERS.items()}}
        for name, file in files.items():
            if file.is_symlink() or not file.is_file():
                raise BuildError(f"missing regular package member: {file}")
            archive.add(file, arcname=name, recursive=False)
    binary_sha256 = archive_binary_digest(path)
    if binary_sha256 != digest(binary):
        raise BuildError("packaged executable checksum differs from the built binary")
    write_json(
        dist / f"metadata-{platform}.json",
        {"tree": tree, "archive_sha256": digest(path), "binary_sha256": binary_sha256},
    )


def manifest(plan: dict, dist: Path) -> None:
    """Verify every archive against its native job record and one source tree."""
    assets = []
    trees = set()
    for platform, (target, _) in TARGETS.items():
        name = archive_name(plan, platform)
        data = json.loads((dist / f"metadata-{platform}.json").read_text(encoding="utf-8"))
        if not SHA.fullmatch(data["tree"]):
            raise BuildError(f"invalid source tree for {platform}")
        path = dist / name
        archive_sha256 = digest(path)
        binary_sha256 = archive_binary_digest(path)
        if archive_sha256 != data["archive_sha256"] or binary_sha256 != data["binary_sha256"]:
            raise BuildError(f"uploaded package differs from the native job record: {name}")
        trees.add(data["tree"])
        assets.append(
            {
                "platform": platform,
                "target": target,
                "name": name,
                "archive_sha256": archive_sha256,
                "binary_sha256": binary_sha256,
            }
        )
    if len(trees) != 1:
        raise BuildError("platform builds used different patched source trees")
    write_json(
        dist / PROVENANCE,
        {**plan, **version_stamp(plan), "tree": trees.pop(), "assets": assets},
    )
    (dist / CHECKSUMS).write_text(
        "".join(f"{row['archive_sha256']}  {row['name']}\n" for row in assets),
        encoding="utf-8",
    )


def verify_upload(plan: dict, dist: Path, release: dict, *, published: bool = False) -> None:
    """Require the release's exact verified archive inventory and hosted digests."""
    if (
        release["tagName"] != plan["release"]
        or release["isDraft"] is not (not published)
        or release["isPrerelease"] is not False
        or (published and release.get("isImmutable") is not True)
    ):
        raise BuildError("release state differs from the reviewed recipe")
    names = [*(archive_name(plan, platform) for platform in TARGETS), PROVENANCE, CHECKSUMS]
    expected = {name: f"sha256:{digest(dist / name)}" for name in names}
    actual = {row["name"]: row["digest"] for row in release["assets"]}
    if len(release["assets"]) != len(names) or actual != expected:
        raise BuildError("hosted release digests differ from the verified package set")
    snapshot = json.loads((dist / PROVENANCE).read_text(encoding="utf-8"))
    if any(
        snapshot.get(key) != value for key, value in {**plan, **version_stamp(plan)}.items()
    ) or not SHA.fullmatch(snapshot["tree"]):
        raise BuildError("published snapshot recipe differs from build.lock")
    assets = []
    for platform, (target, _) in TARGETS.items():
        name = archive_name(plan, platform)
        assets.append(
            {
                "platform": platform,
                "target": target,
                "name": name,
                "archive_sha256": digest(dist / name),
                "binary_sha256": archive_binary_digest(dist / name),
            }
        )
    checksums = "".join(f"{row['archive_sha256']}  {row['name']}\n" for row in assets)
    if snapshot["assets"] != assets or (dist / CHECKSUMS).read_text(encoding="utf-8") != checksums:
        raise BuildError("snapshot archive and inner executable checksums differ from package set")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("plan")
    commands.add_parser("check-tag")
    tag = commands.add_parser("resolve-tag")
    tag.add_argument("tag")
    preparation = commands.add_parser("prepare")
    preparation.add_argument("dest", type=Path)
    preparation.add_argument("--candidate-base")
    packaging = commands.add_parser("package")
    packaging.add_argument("src", type=Path)
    packaging.add_argument("dist", type=Path)
    packaging.add_argument("platform", choices=TARGETS)
    verification = commands.add_parser("manifest")
    verification.add_argument("dist", type=Path)
    upload = commands.add_parser("verify-upload")
    upload.add_argument("dist", type=Path)
    upload.add_argument("release", type=Path)
    upload.add_argument("--published", action="store_true")
    args = parser.parse_args()
    try:
        plan = load_plan(ROOT / "build.lock")
        if args.command == "plan":
            matrix = [
                {
                    "platform": platform,
                    "target": target,
                    "runner": runner,
                    "zig_target": target.replace("-unknown-", "-")
                    if platform.startswith("linux")
                    else "",
                }
                for platform, (target, runner) in TARGETS.items()
            ]
            print(json.dumps({**plan, **version_stamp(plan), "matrix": {"include": matrix}}))
        elif args.command == "check-tag":
            head = git(ROOT, "rev-parse", "HEAD").decode().strip()
            require_tag(ROOT, "origin", f"refs/tags/{plan['release']}", head)
        elif args.command == "resolve-tag":
            if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+-[a-z0-9]+(?:[.-][a-z0-9]+)*", args.tag):
                raise BuildError("invalid downstream release tag")
            print(remote_tag(ROOT, "origin", f"refs/tags/{args.tag}") or "")
        elif args.command == "prepare":
            print(prepare(plan, args.dest.absolute(), candidate_base=args.candidate_base))
        elif args.command == "package":
            package(plan, args.src.absolute(), args.dist, args.platform)
        elif args.command == "manifest":
            manifest(plan, args.dist)
        else:
            release = json.loads(args.release.read_text(encoding="utf-8"))
            verify_upload(plan, args.dist, release, published=args.published)
    except ReplayConflict as error:
        print(f"hc-tui-builds: {error}", file=sys.stderr)
        return CANDIDATE_DRIFT if args.command == "prepare" and args.candidate_base else 1
    except (
        BuildError,
        KeyError,
        OSError,
        TypeError,
        ValueError,
        tarfile.TarError,
        subprocess.SubprocessError,
    ) as error:
        print(f"hc-tui-builds: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
