#!/usr/bin/env bash
# Single publisher: extend the verified live feed; never reconstruct it from a
# partial build or overwrite an existing package/version.
set -euo pipefail
fingerprint=B6E785567D738748313CB2E81B6342F65E523832
: "${SIGNING_KEY:?Configure MEDUSA_SIGNING_KEY in github environment signing}"
# No credential is exposed to the preparation/verification subprocesses.
env -u SIGNING_KEY python3 ci/promote.py stage
new_files=$(env -u SIGNING_KEY python3 ci/promote.py new-files)
mapfile -t new_packages <<<"$new_files"
[[ ${#new_packages[@]} -gt 0 ]]
export GNUPGHOME
GNUPGHOME=$(mktemp -d)
chmod 700 "$GNUPGHOME"
trap 'gpgconf --kill all; rm -rf "$GNUPGHOME"' EXIT
gpg --batch --dearmor <ci/medusium-key.asc >"$GNUPGHOME/public.gpg"
gpg --batch --show-keys --with-colons --fingerprint ci/medusium-key.asc |
    awk -F: '$1=="pub"{p=1;next} p&&$1=="fpr"{print $10;p=0}' | grep -qx "$fingerprint"
printf '%s' "$SIGNING_KEY" | gpg --batch --import
unset SIGNING_KEY

cd site/x86_64
for pkg in "${new_packages[@]}"; do
    [[ "$pkg" =~ ^lawn-(compositor|dock|panel|settings|launcher)-[a-z0-9.]+-[0-9]+-x86_64\.pkg\.tar\.zst$ ]]
    [[ -f "$pkg" && ! -e "$pkg.sig" ]]
    gpg --batch --local-user "$fingerprint!" --detach-sign "$pkg"
    gpgv --keyring "$GNUPGHOME/public.gpg" "$pkg.sig" "$pkg"
done
# Existing DB and file index were verified, copied and will be extended;
# existing package archives and their signatures are untouched.
docker run --rm --network none -v "$PWD:/repo" -w /repo archlinux:base \
    repo-add -q medusium.db.tar.gz "${new_packages[@]}"
for file in medusium.db.tar.gz medusium.files.tar.gz lawn-provenance.json; do
    gpg --batch --local-user "$fingerprint!" --detach-sign "$file"
    gpgv --keyring "$GNUPGHOME/public.gpg" "$file.sig" "$file"
done
for name in medusium.db medusium.files; do
    cp --remove-destination "$name.tar.gz" "$name"
    cp --remove-destination "$name.tar.gz.sig" "$name.sig"
done
cd ../..
python3 ci/promote.py verify-final
# No symlinks are published; the Pages artifact must contain only the staged
# regular files and directories (database aliases above are ordinary copies).
test -z "$(find site -mindepth 1 ! -type f ! -type d -print -quit)"
