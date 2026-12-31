#!/usr/bin/env bash
# Stage independent, exact checkouts from makepkg's already fetched sources.
# The downstream preparation scripts reject symlinks and validate the real
# Toolkit origin; Framework's sanctioned manifest rewrite must stay local.
set -euo pipefail
[[ $# == 3 ]]
source_root=$1
toolkit=$2
framework=$3
[[ $toolkit =~ ^[0-9a-f]{40}$ && $framework =~ ^[0-9a-f]{40}$ ]]
[[ $(git -C "$source_root/lawn-toolkit" rev-parse HEAD) == "$toolkit" ]]
[[ $(git -C "$source_root/lawn-framework" rev-parse HEAD) == "$framework" ]]
mkdir -p deps
[[ ! -e deps/lawn-toolkit && ! -L deps/lawn-toolkit && ! -e deps/lawn-framework && ! -L deps/lawn-framework ]]
prepare_one() {
    local repo=$1 revision=$2 destination="deps/$1"
    git clone --quiet --no-hardlinks --no-checkout -- "$source_root/$repo" "$destination"
    git -C "$destination" checkout --quiet --detach "$revision"
    git -C "$destination" remote set-url origin "https://github.com/os-medusa/$repo.git"
    [[ $(git -C "$destination" rev-parse HEAD) == "$revision" ]]
    [[ ! -L "$destination" && -z $(git -C "$destination" status --porcelain=v1 --untracked-files=all) ]]
}
prepare_one lawn-toolkit "$toolkit"
prepare_one lawn-framework "$framework"
