#!/usr/bin/env bash
set -euo pipefail
: "${SIGNING_KEY:?Configure MEDUSA_SIGNING_KEY in environment signing}"
# The source compiler and package staging never receive signing credentials.
env -u SIGNING_KEY python3 ci/batch-release.py stage
export GNUPGHOME
GNUPGHOME=$(mktemp -d /dev/shm/medusium.XXXXXXXX)
chmod 700 "$GNUPGHOME"
trap 'gpgconf --kill all; rm -rf "$GNUPGHOME"' EXIT
fingerprint=B6E785567D738748313CB2E81B6342F65E523832
gpg --dearmor <ci/medusium-key.asc >"$GNUPGHOME/public.gpg"
gpg --batch --show-keys --with-colons --fingerprint ci/medusium-key.asc |
    awk -F: '$1=="pub"{p=1;next} p&&$1=="fpr"{print $10;p=0}' | grep -qx "$fingerprint"
cd site/x86_64
printf '%s' "$SIGNING_KEY" | gpg --batch --import
unset SIGNING_KEY
for file in ./*.pkg.tar.zst; do
    if [[ ! -f $file.sig ]]; then
        gpg --batch --local-user "$fingerprint!" --detach-sign "$file"
    fi
    gpgv --keyring "$GNUPGHOME/public.gpg" "$file.sig" "$file"
done
docker run --rm --network none -v "$PWD:/repo" -w /repo archlinux:base \
    bash -ec 'repo-add -q medusium.db.tar.gz ./*.pkg.tar.zst'
for file in medusium.db.tar.gz medusium.files.tar.gz lawn-provenance.json; do
    gpg --batch --local-user "$fingerprint!" --detach-sign "$file"
    gpgv --keyring "$GNUPGHOME/public.gpg" "$file.sig" "$file"
done
for name in medusium.db medusium.files; do
    cp --remove-destination "$name.tar.gz" "$name"
    cp --remove-destination "$name.tar.gz.sig" "$name.sig"
done
sha256sum -c SHA256SUMS
