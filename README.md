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

The CLI-only label patch reports `hc-tui 0.1.59+cgraf78.nav.1` while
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
`HC_TUI_BUILD_LABEL` to the plan's `build_label`. Tests runs formatting,
Clippy, and normal workspace tests on the four native targets, x86-64
and arm64 on Linux musl and macOS. It packages and smoke-tests each
native executable and verifies a common patched source tree.

The scheduled **Upstream health** workflow verifies the pinned recipe,
reports upstream releases, and independently replays the same patches
on development HEAD. Patch conflicts produce an advisory in the run
summary and `ci-advisory-v1` dashboard artifact. Fetch, validation, and
pinned replay errors fail the workflow. Dispatch with `require_head_replay`
enabled to make a development conflict fail. This workflow never changes
patches, locks, or releases.

## Publish and choose a build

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

Publishing does not install anything. Test the packaged client on an
actual client-to-Core route in a disposable named session, including
editor split, pane edge, and two-viewer regressions, before selecting a
consumer pin from the verified manifest. Keep installation and rollback
in the consumer's established pinned-update workflow.
