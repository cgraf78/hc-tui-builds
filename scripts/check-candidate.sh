#!/usr/bin/env bash
# Verify that a candidate branch contains exactly one bot-owned lock commit.
set -euo pipefail
base=${1:?provide the base commit}
candidate=${2:?provide the candidate commit}
allow_empty=${3:-false}
[[ $base =~ ^[a-f0-9]{40}$ && $candidate =~ ^[a-f0-9]{40}$ ]]
[[ $allow_empty == true || $allow_empty == false ]]
parents=$(git rev-list --parents -n 1 "$candidate")
read -r commit parent extra <<<"$parents"
[[ $commit == "$candidate" && $parent == "$base" && -z $extra ]]
bot_email='41898282+github-actions[bot]@users.noreply.github.com'
[[ $(git log -1 --format=%ae "$candidate") == "$bot_email" ]]
[[ $(git log -1 --format=%ce "$candidate") == "$bot_email" ]]
changed=$(git diff --name-only "$base" "$candidate")
[[ $changed == build.lock || ($allow_empty == true && -z $changed) ]]
