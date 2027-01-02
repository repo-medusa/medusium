#!/usr/bin/env bash
set -euo pipefail
: "${SIGNING_KEY:?Configure MEDUSA_SIGNING_KEY in environment signing}"
# The source compiler and package staging never receive signing credentials.
# Only these two reviewed, fixed admission paths can reach the existing signer.
case "${1:-default}:$#" in
    default:0)
        env -u SIGNING_KEY python3 ci/batch-release.py stage
        repository=site/x86_64
        database=medusium
        ;;
    unified-candidate:1)
        env -u SIGNING_KEY python3 ci/release-unified-candidate.py stage
        repository=candidate-release
        database=medusium-unified-candidate
        ;;
    *) echo "Unknown signing admission path" >&2; exit 2 ;;
esac
export GNUPGHOME
GNUPGHOME=$(mktemp -d /dev/shm/medusium.XXXXXXXX)
chmod 700 "$GNUPGHOME"
trap 'gpgconf --kill all; rm -rf "$GNUPGHOME"' EXIT
fingerprint=B6E785567D738748313CB2E81B6342F65E523832
gpg --dearmor <ci/medusium-key.asc >"$GNUPGHOME/public.gpg"
gpg --batch --show-keys --with-colons --fingerprint ci/medusium-key.asc |
    awk -F: '$1=="pub"{p=1;next} p&&$1=="fpr"{print $10;p=0}' | grep -qx "$fingerprint"
cd "$repository"
printf '%s' "$SIGNING_KEY" | gpg --batch --import
unset SIGNING_KEY
for file in ./*.pkg.tar.zst; do
    if [[ ! -f $file.sig ]]; then
        gpg --batch --local-user "$fingerprint!" --detach-sign "$file"
    fi
    gpgv --keyring "$GNUPGHOME/public.gpg" "$file.sig" "$file"
done
case "$database" in
    medusium)
        docker run --rm --network none -v "$PWD:/repo" -w /repo archlinux:base \
            bash -ec 'repo-add -q medusium.db.tar.gz ./*.pkg.tar.zst'
        ;;
    medusium-unified-candidate)
        docker run --rm --network none -v "$PWD:/repo" -w /repo archlinux:base \
            bash -ec 'repo-add -q medusium-unified-candidate.db.tar.gz ./*.pkg.tar.zst'
        ;;
    *) exit 2 ;;
esac
for file in "$database.db.tar.gz" "$database.files.tar.gz" lawn-provenance.json; do
    gpg --batch --local-user "$fingerprint!" --detach-sign "$file"
    gpgv --keyring "$GNUPGHOME/public.gpg" "$file.sig" "$file"
done
for name in "$database.db" "$database.files"; do
    cp --remove-destination "$name.tar.gz" "$name"
    cp --remove-destination "$name.tar.gz.sig" "$name.sig"
done
sha256sum -c SHA256SUMS
