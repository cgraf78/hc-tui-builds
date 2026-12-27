#!/usr/bin/env bash
# Resolve a stable tag to both immutable source coordinates with GitHub's API.
set -euo pipefail
tag=${1:?provide a stable tag}
[[ $tag =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]
script_dir=${BASH_SOURCE[0]%/*}
upstream_url=$(python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import build; print(build.UPSTREAM)' "$script_dir")
upstream_repo=${upstream_url#https://github.com/}
upstream_repo=${upstream_repo%.git}
commit=$(gh api "repos/$upstream_repo/commits/refs%2Ftags%2F$tag" --jq .sha)
[[ $commit =~ ^[a-f0-9]{40}$ ]]
# A gitlink is a commit entry in the exact resolved source tree, not the
# moving head of the Ghostty repository.
tree=$(gh api "repos/$upstream_repo/git/trees/$commit?recursive=1")
ghostty=$(jq -er '
  select(.truncated == false)
  | [.tree[] | select(.path == "vendor/ghostty" and .mode == "160000" and .type == "commit")]
  | select(length == 1)
  | .[0].sha
' <<<"$tree")
[[ $ghostty =~ ^[a-f0-9]{40}$ ]]
printf '%s %s\n' "$commit" "$ghostty"
