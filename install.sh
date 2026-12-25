#!/usr/bin/env bash
# Medusium for Arch Linux / CachyOS x86_64.
# SPDX-License-Identifier: MIT
# Download and inspect before running as root, or:
# curl -fsSL https://repo-medusa.github.io/medusium/install.sh | sudo bash
set -euo pipefail
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
export LC_ALL=C
umask 077

readonly REPO_URL='https://repo-medusa.github.io/medusium'
readonly REPO_SERVER="$REPO_URL/x86_64"
readonly KEY_FPR='B6E785567D738748313CB2E81B6342F65E523832'
readonly PACMAN_CONF='/etc/pacman.conf'
readonly TTY='/dev/tty'
work=''
candidate=''

die() { printf 'Medusium: %s\n' "$*" >&2; exit 1; }
say() { printf '==> %s\n' "$*"; }
cleanup() {
    [[ -z "$candidate" ]] || rm -f -- "$candidate"
    [[ -z "$work" ]] || rm -rf -- "$work"
}
help_message() {
    cat <<'HELP'
Usage: sudo bash install.sh [--repo-only | --install-bundle-portal]

Default: configure the signed [medusium] repository, then perform a full
pacman -Syu and install medusium/bundle-portal after interactive confirmation.
--repo-only: add the verified key and repository; do not refresh databases,
             upgrade the system or install packages.
--help: display this help.

Experimental Lawn preview artifacts are NOT installed by this script.
HELP
}
download() {
    curl -fsSL --proto '=https' --proto-redir '=https' --tlsv1.2 \
        --connect-timeout 10 --max-time 60 --retry 2 --output "$2" "$1" ||
        die "Cannot download $1. Check that signed Medusium is published and reachable."
    [[ -s "$2" ]] || die "Empty download: $1"
}

# Ask pacman's own configuration parser about effective settings, including
# Include files and inherited signature policy; do not rewrite other sections.
repo_count() {
    local repositories
    repositories=$(pacman-conf --config "$1" --repo-list) || die "Cannot parse $1"
    awk '$0 == "medusium" { n++ } END { print n+0 }' <<< "$repositories"
}

verify_repo() {
    local conf=$1 server cache sig usage token package_required=0 database_required=0
    [[ $(repo_count "$conf") == 1 ]] || return 1
    server=$(pacman-conf --config "$conf" --repo medusium Server) || return 1
    [[ "$server" == "$REPO_SERVER" ]] || return 1
    cache=$(pacman-conf --config "$conf" --repo medusium CacheServer) || return 1
    [[ -z "$cache" ]] || return 1
    sig=$(pacman-conf --config "$conf" --repo medusium SigLevel) || return 1
    # pacman-conf normalizes SigLevel to package/database tokens. Accept also
    # the unprefixed equivalent. Reject any optional, disabled, unknown or
    # TrustAll signature policy, even if an earlier token said Required.
    local -a sig_tokens
    read -r -a sig_tokens <<< "${sig//$'\n'/ }"
    for token in "${sig_tokens[@]}"; do
        case "$token" in
            Required) package_required=1; database_required=1 ;;
            PackageRequired) package_required=1 ;;
            DatabaseRequired) database_required=1 ;;
            TrustedOnly|PackageTrustedOnly|DatabaseTrustedOnly) ;;
            *) return 1 ;;
        esac
    done
    (( package_required && database_required )) || return 1
    usage=$(pacman-conf --config "$conf" --repo medusium Usage) || return 1
    # The standard All usage is emitted either as All or as the expanded list.
    local -a usage_tokens
    local sync=0 search=0 install=0 upgrade=0
    read -r -a usage_tokens <<< "${usage//$'\n'/ }"
    for token in "${usage_tokens[@]}"; do
        case "$token" in
            All) sync=1; search=1; install=1; upgrade=1 ;;
            Sync) sync=1 ;;
            Search) search=1 ;;
            Install) install=1 ;;
            Upgrade) upgrade=1 ;;
            *) return 1 ;;
        esac
    done
    (( sync && search && install && upgrade ))
}

validate_conf_file() {
    [[ -f "$PACMAN_CONF" && ! -L "$PACMAN_CONF" ]] ||
        die "Expected an ordinary file at $PACMAN_CONF; edit your custom config manually."
    [[ $(stat -c '%u:%h' -- "$PACMAN_CONF") == 0:1 ]] ||
        die "Expected a root-owned configuration file without hard links."
    local mode
    mode=$(stat -c '%a' -- "$PACMAN_CONF")
    [[ "$mode" =~ ^[0-7]{3,4}$ ]] && (( (8#$mode & 022) == 0 )) ||
        die "$PACMAN_CONF is writable by group/other; refusing to modify it."
}

verify_key_and_database() {
    local fingerprints
    mkdir -m700 "$work/gnupg"
    download "$REPO_URL/medusium-key.asc" "$work/medusium-key.asc"
    fingerprints=$(
        gpg --no-options --batch --homedir "$work/gnupg" --with-colons \
            --show-keys --fingerprint "$work/medusium-key.asc" |
            awk -F: '$1 == "pub" { primary=1; next }
                     primary && $1 == "fpr" { print $10; primary=0 }'
    ) || die 'Cannot parse repository public key.'
    [[ "$fingerprints" == "$KEY_FPR" ]] ||
        die "Unexpected public key(s). Required full fingerprint: $KEY_FPR"

    # The only key in this isolated keyring is the pinned primary key and its
    # authenticated subkeys. Verify the published DB before changing the host.
    gpg --no-options --batch --homedir "$work/gnupg" --dearmor \
        --output "$work/verified-key.gpg" "$work/medusium-key.asc" ||
        die 'Cannot prepare the verified key.'
    download "$REPO_SERVER/medusium.db" "$work/medusium.db"
    download "$REPO_SERVER/medusium.db.sig" "$work/medusium.db.sig"
    gpgv --homedir "$work/gnupg" --keyring "$work/verified-key.gpg" \
        "$work/medusium.db.sig" "$work/medusium.db" ||
        die 'Signed repository database verification failed. No host changes made.'
    say "Repository key and database signature verified ($KEY_FPR)."
}

verify_bundle_available() {
    local listing entry desc
    listing=$(tar -tzf "$work/medusium.db") || die 'Invalid signed repository database.'
    while IFS= read -r entry; do
        [[ "$entry" == bundle-portal-*/desc ]] || continue
        desc=$(tar -xOzf "$work/medusium.db" -- "$entry") ||
            die 'Cannot read signed package metadata.'
        if awk '$0 == "%NAME%" { getline; found=($0 == "bundle-portal") }
                END { exit !found }' <<< "$desc"; then
            return 0
        fi
    done <<< "$listing"
    die 'The signed repository does not contain bundle-portal. Use --repo-only or try again after publication.'
}

main() {
    local repo_only=0 count backup='' tty_fd lock_fd
    case "${1:-}" in
        '') ;;
        --repo-only) repo_only=1 ;;
        --install-bundle-portal) ;;
        -h|--help) help_message; return ;;
        *) help_message >&2; exit 2 ;;
    esac
    (( $# <= 1 )) || { help_message >&2; exit 2; }
    [[ $(id -u) == 0 ]] || die 'Run as root using sudo from an interactive terminal.'
    [[ $(uname -m) == x86_64 ]] || die 'Only x86_64 Arch-based distributions are supported.'
    for cmd in pacman pacman-conf pacman-key curl gpg gpgv tar flock stat awk cmp; do
        command -v "$cmd" >/dev/null || die "Required command not found: $cmd"
    done
    validate_conf_file
    # An advisory lock on the configuration guards concurrent installer runs
    # before atomic publication. Also compare original bytes before replacing.
    exec {lock_fd}<"$PACMAN_CONF"
    flock -n "$lock_fd" || die 'Another Medusium installer is running.'
    [[ $(pacman-conf --config "$PACMAN_CONF" RootDir) == / ]] ||
        die 'Custom pacman installation root is not supported.'
    count=$(repo_count "$PACMAN_CONF")
    if [[ "$count" != 0 ]]; then
        verify_repo "$PACMAN_CONF" ||
            die 'Existing [medusium] configuration is conflicting or unsafe. Review it manually; nothing was changed.'
        say '[medusium] is already configured correctly; its configuration will not be rewritten.'
    fi

    work=$(mktemp -d)
    trap cleanup EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    cp -- "$PACMAN_CONF" "$work/original"
    if [[ "$count" == 0 ]]; then
        # Keep the proposed file beside the real one so relative Includes
        # resolve exactly as they do in the original.
        candidate=$(mktemp "${PACMAN_CONF}.medusium-new.XXXXXXXX")
        cp --preserve=all -- "$PACMAN_CONF" "$candidate"
        printf '\n[medusium]\nSigLevel = Required TrustedOnly\nServer = %s\n' "$REPO_SERVER" >> "$candidate"
        verify_repo "$candidate" || die 'The proposed repository configuration could not be validated.'
    fi
    verify_key_and_database
    if (( ! repo_only )); then verify_bundle_available; fi
    say "This will locally trust ONLY Medusium's pinned key and add [medusium] (if absent)."
    if (( repo_only )); then
        say 'Repository only: no package database refresh, upgrade or package installation.'
    else
        say 'It will then run a FULL system upgrade and install medusium/bundle-portal (currently experimental 0.4.0-rc2).'
        say 'No Lawn preview packages will be installed. Review the pacman transaction before confirming it.'
    fi
    # curl | sudo bash supplies the script on stdin. Read consent from the
    # controlling terminal instead, and let pacman keep its normal prompts.
    exec {tty_fd}<"$TTY" || die 'An interactive terminal is required. Run the file from a terminal.'
    printf 'Continue? [y/N] ' >&2
    local reply
    IFS= read -r -u "$tty_fd" reply || die 'No confirmation received.'
    case "$reply" in y|Y|yes|Yes|YES) ;; *) die 'Cancelled. No host changes made.' ;; esac

    validate_conf_file
    cmp -s "$work/original" "$PACMAN_CONF" || die 'pacman.conf changed while verifying; retry.'
    if [[ "$count" == 0 ]]; then
        [[ $(repo_count "$PACMAN_CONF") == 0 ]] ||
            die 'Repository configuration changed while verifying; retry.'
        verify_repo "$candidate" || die 'Proposed repository configuration changed; retry.'
        backup=$(mktemp "${PACMAN_CONF}.medusium-backup.XXXXXXXX")
        cp --preserve=all -- "$PACMAN_CONF" "$backup"
        say "Configuration backup: $backup"
    else
        verify_repo "$PACMAN_CONF" || die 'Repository configuration changed while verifying; retry.'
    fi
    pacman-key --config "$PACMAN_CONF" --add "$work/verified-key.gpg" ||
        die 'Could not import Medusium public key.'
    pacman-key --config "$PACMAN_CONF" --lsign-key "$KEY_FPR" ||
        die 'Could not locally sign Medusium public key.'

    if [[ "$count" == 0 ]]; then
        cmp -s "$work/original" "$PACMAN_CONF" || die 'Configuration changed during key import; repository not added.'
        [[ $(repo_count "$PACMAN_CONF") == 0 ]] ||
            die 'Repository configuration changed during key import; repository not added.'
        verify_repo "$candidate" || die 'Proposed repository configuration changed; repository not added.'
        mv -T -- "$candidate" "$PACMAN_CONF"
        candidate=''
        say 'Added [medusium]. The backup can restore the original configuration.'
    fi
    verify_repo "$PACMAN_CONF" || die 'Effective repository configuration is unsafe; do not proceed.'
    if (( repo_only )); then
        say 'Repository configured. Install later with: sudo pacman -Syu medusium/bundle-portal'
        return
    fi
    # Never run a standalone -Sy or pass --noconfirm. A rolling-release
    # distribution cannot safely install against a partially refreshed system.
    pacman --config "$PACMAN_CONF" -Syu --needed medusium/bundle-portal <&"$tty_fd" ||
        die 'Installation failed or was cancelled. The repository stays configured; retry a full pacman -Syu, never a partial upgrade.'
    say 'Done. Check: bundle-portal --version'
}

# A truncated download cannot execute main before all functions are read.
main "$@"
