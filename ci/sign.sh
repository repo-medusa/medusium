#!/usr/bin/env bash
set -euo pipefail
fingerprint=B6E785567D738748313CB2E81B6342F65E523832
: "${SIGNING_KEY:?Configure MEDUSA_SIGNING_KEY in github environment signing}"
export GNUPGHOME
GNUPGHOME=$(mktemp -d)
chmod 700 "$GNUPGHOME"
trap 'gpgconf --kill all; rm -rf "$GNUPGHOME"' EXIT
gpg --batch --dearmor <ci/medusium-key.asc >"$GNUPGHOME/public.gpg"
gpg --batch --show-keys --with-colons --fingerprint ci/medusium-key.asc |
    awk -F: '$1=="fpr" {print $10; exit}' | grep -qx "$fingerprint"

(cd incoming && sha256sum -c SHA256SUMS)
mapfile -t packages < <(find incoming -maxdepth 1 -type f -name 'bundle-portal-*.pkg.tar.zst')
[[ ${#packages[@]} == 1 ]]
pkg="${packages[0]}"
[[ "$(basename "$pkg")" == bundle-portal-0.4.0rc2-1-x86_64.pkg.tar.zst ]]
mkdir -p site/x86_64
cp ci/medusium-key.asc site/medusium-key.asc
cp ci/index.html site/index.html
install -m755 install.sh site/install.sh
cp "$pkg" site/x86_64/
cp incoming/{bundle-source.txt,SHA256SUMS,build-packages.txt} site/x86_64/
git rev-parse HEAD >site/revision

# Sign the package, then include its signature in the repository database.
printf '%s' "$SIGNING_KEY" | gpg --batch --import
unset SIGNING_KEY
cd site/x86_64
for file in ./*.pkg.tar.zst; do
    gpg --batch --local-user "$fingerprint!" --detach-sign "$file"
    gpgv --keyring "$GNUPGHOME/public.gpg" "$file.sig" "$file"
done

# Same Arch repo-add mechanism as repo-medusa/cutefish; no secrets forwarded.
docker run --rm --network none -v "$PWD:/repo" -w /repo archlinux:base \
    bash -ec 'repo-add -q medusium.db.tar.gz ./*.pkg.tar.zst'
for file in medusium.db.tar.gz medusium.files.tar.gz; do
    gpg --batch --local-user "$fingerprint!" --detach-sign "$file"
    gpgv --keyring "$GNUPGHOME/public.gpg" "$file.sig" "$file"
done
for name in medusium.db medusium.files; do
    cp --remove-destination "$name.tar.gz" "$name"
    cp "$name.tar.gz.sig" "$name.sig"
done
