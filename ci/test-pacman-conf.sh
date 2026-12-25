#!/usr/bin/env bash
# Called inside a disposable Arch container with no network. Test the actual
# pacman-conf parser, never pacman transactions, keyrings or host config.
set -euo pipefail
[[ $# == 1 ]]
fixture_dir=$(mktemp -d)
trap 'rm -rf -- "$fixture_dir"' EXIT
# Load production pure configuration routines without executing main.
# The installed script's final line is deliberately its only entry point.
[[ $(tail -n1 "$1") == 'main "$@"' ]]
source <(sed '$d' "$1")
conf="$fixture_dir/pacman.conf"
cat >"$conf" <<'CONF'
[options]
Architecture = auto
SigLevel = Required DatabaseOptional TrustAll
[core]
Server = https://example.invalid/core
[medusium]
SigLevel = Required TrustedOnly
Server = https://repo-medusa.github.io/medusium/x86_64
CONF
verify_repo "$conf"
[[ $(repo_count "$conf") == 1 ]]
[[ $(pacman-conf --config "$conf" RootDir) == / ]]
cp "$conf" "$fixture_dir/good"
sed -i 's/Required TrustedOnly/Required DatabaseOptional/' "$conf"
if verify_repo "$conf"; then echo 'Accepted optional database signature' >&2; exit 1; fi
cp "$fixture_dir/good" "$conf"
sed -i 's/Required TrustedOnly/Required TrustAll/' "$conf"
if verify_repo "$conf"; then echo 'Accepted TrustAll' >&2; exit 1; fi
cp "$fixture_dir/good" "$conf"
printf 'Server = https://example.invalid/extra\n' >> "$conf"
if verify_repo "$conf"; then echo 'Accepted extra mirror' >&2; exit 1; fi
cp "$fixture_dir/good" "$conf"
printf 'CacheServer = https://example.invalid/cache\n' >> "$conf"
if verify_repo "$conf"; then echo 'Accepted alternate cache' >&2; exit 1; fi
sed -n '/^\[medusium\]/,$p' "$fixture_dir/good" > "$fixture_dir/include"
sed '/^\[medusium\]/,$d' "$fixture_dir/good" > "$conf"
printf 'Include = %s\n' "$fixture_dir/include" >> "$conf"
verify_repo "$conf"
echo 'Arch pacman-conf installer configuration checks passed.'
