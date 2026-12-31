# hc-tui builds

This repository builds reviewed, exceptional hc-tui snapshots. Official
stable hc-tui is the normal install. Try stock configuration, a supported
adapter, or an official release first. Remove a patch once upstream
supports its behavior.

Revision 1 enables conditional directional-focus commands using
`[[keys.command]]` entries of type `navigate`. A helper on the focused
terminal's exact Core machine can handle an editor split, decline to native
pane focus, or request forwarding the original key. The client uses its
own layout and attachment identity. This supports opt-in seamless pane
navigation without changing default keys or the Core server protocol.
Drop the patch when upstream supports equivalent source-conditional
frontend-local routing.

Revision 2 adds a managed live restart. A package manager may opt its
launcher in by setting `HC_TUI_MANAGED_RESTART` to the absolute installed
`hc-tui` path and atomically publishing a hard link to the verified
executable at `active/hc-tui` beside it. Idle clients check every ten
seconds, require the approved link to match the current installed bytes,
and compare the full patched version before using the native graceful
detach and exec path. The parent terminal connection and Core sessions
survive. This patch follows navigation in the recipe to wait for buffered
navigation input as well as other outstanding actions. Drop it when
upstream supports an equivalent package-manager-controlled restart.

Revision 3 carries the same patches as revision 2. It exists so the
first full (non-prerelease) release is the one consumers float to:
Dotfiles installs the latest release through Shdeps' native GitHub
release installer, which follows GitHub's latest-release semantics and
therefore excludes prereleases. Earlier immutable prereleases stay
published as history and are never mutated.

The CLI-only label patch reports `hc-tui 0.1.67+cgraf78.nav.3` while
protocol and update comparisons continue to use the upstream version.

## Check a change

`build.lock` owns the upstream tag and commit, Ghostty gitlink, toolchains,
ordered patch digests, and candidate release tag. Replay remaining patches
on a clean source tree whenever refreshing the upstream pin.

```sh
python3 -m unittest discover -s tests -v
python3 scripts/build.py plan
python3 scripts/build.py prepare .source
```

Use Python 3.11 or newer and Git. Install the Rust and Zig versions named
in the lock and the native build target. The reviewed source includes
a verified Zig installer and a Ghostty package-prefetch script under
`.source/tools/`. Build with Cargo's `--locked` flag and set
`HC_TUI_BUILD_LABEL` to the plan's `build_label`. All four native targets,
x86-64 and arm64 on Linux musl and macOS, run the release-mode conditional
navigation and managed restart regressions and CLI integration suite. They must discover all
reviewed navigation and managed restart tests and the CLI version regression. Linux x86-64
also runs full workspace tests and all-target Clippy. The original locked
patch was verified with the full suite and Clippy on all four platforms.
This keeps the native coverage of the carried changes on every release,
while avoiding duplicated unrelated suite builds on slower runners.
Each platform packages and smoke-tests its native executable and the
verified package set requires a common patched source tree.

The native build jobs cache only the content-addressed Ghostty Zig
packages, keyed by the locked Ghostty gitlink, Zig version, and the
reviewed dependency-fetch scripts. The packages are cached before Cargo
builds to survive unrelated build failures and reduce mirror retries.

The scheduled **Upstream health** workflow verifies the pinned recipe,
reports upstream releases, and independently replays the same patches
on development HEAD. Patch conflicts produce an advisory in the run
summary and `ci-advisory-v1` dashboard artifact. Fetch, validation, and
pinned replay errors fail the workflow. Dispatch with `require_head_replay`
enabled to make a development conflict fail.

### Development overrides and drift self-heal

`development.lock` records the exact upstream commit the required
development test replays, plus compatibility hunks in
`patches/development/` for the subset of release-patch paths that no
longer replay on development HEAD. Overrides are candidate-only: the
exact release patches still replay on the pinned stable, and each
override ties to its release patch by `release_sha256`. An empty
override means upstream now supplies that behavior; drop the patch at
the next stable pin move.

When health finds drift, it rebases mechanically itself
(`scripts/rebase-drift.py`): a clean cherry-pick of the local patches
onto development HEAD becomes updated overrides in an
`auto/drift-rebase-<candidate>` PR touching only `development.lock` and
`patches/development/`, never `build.lock`. The PR merges itself when
Tests pass, then health is dispatched again so the advisory clears. A
true conflict leaves the advisory standing for a judgment fixup. Clean
health also prunes overrides upstream no longer needs. When a stable
cut makes the exact release patch conflict, promote the override hunks
into the release patch, update its `build.lock` digest, and remove or
retie the override in the same change as the pin move.

## Publish a build

The daily **Auto-release** workflow follows the existing build-recipe
policy. It checks the latest official upstream stable release and, when no
published downstream release covers it, resolves its exact tagged source
and Ghostty gitlink, commits a candidate lock on its own branch, and runs
the full native build matrix. Only after the candidate passes does it
atomically fast-forward `main` to the reviewed lock, create the protected tag, and
publish the verified immutable release. Preview and development builds
never trigger publication. A moved or unavailable upstream tag is a
failure, since source replay verifies the exact stable tag. Releases are
full releases, never prereleases, so GitHub's latest release is always
the newest published build and Dotfiles floats to it on `dot update`.

A patch conflict or build failure leaves the main pin and releases
untouched. An interruption after promotion resumes from the bot lock
commit or an existing auto-release tag on main; manual revisions stay
behind the explicit publish procedure below. The release workflow
re-verifies an existing immutable release's archives, extracted
executable digests, and source tree before accepting it as completed.
Publishing is the rollout: consumers float to the latest release, so
there is no consumer pin to adopt afterwards.

To exercise the candidate path without publishing, dispatch **Auto-release**
with `dry_run`. It builds a candidate, when one is available, and removes
its temporary branch. When no new stable release is available, provide
`candidate_commit` and optionally `candidate_version` to select an exact
existing upstream stable tag for a dry-run build. Use the Upstream health
workflow to replay onto arbitrary development commits. The dry-run path
never fast-forwards main, pushes tags, or publishes releases.

Keep immutable releases enabled and `v*` tags protected from update
or deletion. After **Tests / Required** is green on the intended `main`
commit, create and push the tag printed by
`python3 scripts/build.py plan | jq -r .release`. The Release workflow
rebuilds all four targets, attests the outputs, and verifies the hosted
digests. It stops at a draft.

To publish, use your repository-admin `gh` login from the tagged checkout.
Verify the draft against artifacts from the successful tag run.
Set `run` to that Release run's ID and run:

```bash
(
  set -euo pipefail
  tag=$(python3 scripts/build.py plan | jq -er .release)
  repo=cgraf78/hc-tui-builds
  stage=$(mktemp -d)
  gh api "repos/$repo/immutable-releases" --jq .enabled | grep -Fx true
  python3 scripts/build.py check-tag
  gh run view "$run" --repo "$repo" --json workflowName,conclusion,headSha |
    jq -e --arg commit "$(git rev-parse HEAD)" \
      '.workflowName == "Release" and .conclusion == "success" and .headSha == $commit'
  gh run download "$run" --repo "$repo" --pattern 'hc-tui-package-*' --dir "$stage/jobs"
  gh run download "$run" --repo "$repo" --name verified-package-set --dir "$stage/dist"
  cp "$stage/jobs"/hc-tui-package-*/* "$stage/dist/"
  gh release view "$tag" --repo "$repo" --json tagName,isDraft,isPrerelease,assets > "$stage/draft.json"
  python3 scripts/build.py verify-upload "$stage/dist" "$stage/draft.json"
  gh release edit "$tag" --repo "$repo" --draft=false
  gh release view "$tag" --repo "$repo" --json tagName,isImmutable,isDraft,isPrerelease,assets > "$stage/published.json"
  python3 scripts/build.py verify-upload --published "$stage/dist" "$stage/published.json"
)
```

Never replace a published tag or asset. The stage workflow retries only
an unpublished workflow draft for the same tag commit. Any other draft
requires human inspection.

The four archives follow upstream's flat archive names and include the
client, LICENSE, NOTICE, README, and the Ghostty license. `snapshot.lock`
records the recipe, resulting Git tree, targets, upstream and reported
CLI versions, archive and extracted-executable SHA-256 checksums.
`SHA256SUMS` records the archive hashes for ordinary verification.

Publishing does not install anything by itself; the next consumer
`dot update` floats to it. Test the packaged client on an actual
client-to-Core route in a disposable named session, including editor
split, pane edge, and two-viewer regressions, before publishing a manual
revision. Rollback is publishing a newer revision on the current base
carrying the reverted recipe, never replacing a published tag and never
an older-base release: GitHub's latest pointer is publication order, so
an older-base publish would regress every floating consumer, and the
auto-release decision fails visibly on that divergence. If a new
upstream stable arrives while a manual revision is still unpublished,
abandon the manual revision; auto-release publishes the new base from
the same recipe and the stranded manual tag must not be published.
