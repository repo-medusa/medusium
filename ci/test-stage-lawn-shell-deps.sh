#!/usr/bin/env bash
# Offline verification: frozen source identity, independent checkout, and fail-closed staging.
set -euo pipefail
script=$(realpath "$(dirname "$0")/stage-lawn-shell-deps.sh")
root=$(mktemp -d)
trap 'rm -rf -- "$root"' EXIT
mkdir -p "$root"/{source,work,bad,linked}
for repo in lawn-toolkit lawn-framework; do
    git init -q "$root/source/$repo"
    printf '%s\n' "$repo" >"$root/source/$repo/Cargo.toml"
    git -C "$root/source/$repo" add Cargo.toml
    git -C "$root/source/$repo" -c user.name=Fixture -c user.email=fixture@example.invalid commit -qm initial
    git -C "$root/source/$repo" checkout --quiet --detach HEAD
done
toolkit=$(git -C "$root/source/lawn-toolkit" rev-parse HEAD)
framework=$(git -C "$root/source/lawn-framework" rev-parse HEAD)
cd "$root/work"
bash "$script" "$root/source" "$toolkit" "$framework"
for repo in lawn-toolkit lawn-framework; do
    [[ ! -L deps/$repo && $(git -C "deps/$repo" rev-parse HEAD) == $(git -C "$root/source/$repo" rev-parse HEAD) ]]
    [[ $(git -C "deps/$repo" remote get-url origin) == "https://github.com/os-medusa/$repo.git" ]]
    ! git -C "deps/$repo" symbolic-ref --quiet HEAD
done
printf 'local substitution\n' >deps/lawn-framework/Cargo.toml
[[ $(cat "$root/source/lawn-framework/Cargo.toml") == lawn-framework ]]
[[ -z $(git -C "$root/source/lawn-framework" status --porcelain=v1) ]]
if bash "$script" "$root/source" "$toolkit" "$framework"; then exit 1; fi
[[ $(cat deps/lawn-framework/Cargo.toml) == 'local substitution' ]]
cd "$root/bad"
if bash "$script" "$root/source" "${toolkit%?}z" "$framework"; then exit 1; fi
[[ ! -e deps ]]
cd "$root/linked"
mkdir deps; ln -s "$root/source/lawn-toolkit" deps/lawn-toolkit
if bash "$script" "$root/source" "$toolkit" "$framework"; then exit 1; fi
[[ -L deps/lawn-toolkit && ! -e deps/lawn-framework ]]
printf 'exact independent checkouts, origin, immutable inputs, and refusal tests passed\n'
