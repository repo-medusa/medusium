#!/usr/bin/env bash
# Build the split Bundle suite; never install or start the built portal/apps.
set -euo pipefail
[[ $# == 0 && $(id -u) == 0 && -d /out && -z $(find /out -mindepth 1 -print -quit) ]]
pacman -Syu --needed --noconfirm base-devel git rustup python pkgconf \
    glibc libgcc bubblewrap erofsfuse openssl xdg-desktop-portal xdg-desktop-portal-gtk \
    xdg-dbus-proxy qt6-base qt6-wayland shared-mime-info desktop-file-utils
pins=$(python3 /src/ci/bundle_full.py pins /src/ci/promotion-plan.json)
mapfile -t pins <<<"$pins"
[[ ${#pins[@]} == 6 ]]
package_version=${pins[1]}
upstream_version=${pins[5]}
useradd --create-home --shell /bin/bash builder
install -d -o builder -g builder /build
install -m644 -o builder -g builder /src/packaging/bundle/PKGBUILD /build/PKGBUILD
runuser -u builder -- bash -ec '
    cd /build
    export MEDUSIUM_CI_DIR=/src/ci CARGO_INCREMENTAL=0
    unset DISPLAY WAYLAND_DISPLAY WAYLAND_SOCKET DBUS_SESSION_BUS_ADDRESS DBUS_SYSTEM_BUS_ADDRESS
    makepkg --noconfirm --cleanbuild --log --nodeps --nocheck
'
names=(bundle-cli bundle-runtime bundle-portal bundle-manager bundle)
mapfile -t pkgs < <(find /build -maxdepth 1 -type f -name 'bundle-*.pkg.tar.zst')
[[ ${#pkgs[@]} == ${#names[@]} ]]
# Validate *all* package envelopes before extraction or any binary invocation.
for name in "${names[@]}"; do
    pkg="/build/$name-$package_version-x86_64.pkg.tar.zst"
    [[ -f $pkg && ! -L $pkg ]]
    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/src/ci python3 - "$pkg" "$name" <<'PY'
from pathlib import Path
import importlib,sys
batch=importlib.import_module('batch-release')
batch.verify_package(Path(sys.argv[1]), sys.argv[2])
PY
done
mkdir /unpacked
for name in "${names[@]}"; do
    mkdir "/unpacked/$name"
    bsdtar -xf "/build/$name-$package_version-x86_64.pkg.tar.zst" -C "/unpacked/$name"
done
# Inspect ELF and safe version entrypoints in the isolated build lane, never on signer.
source_dir=/build/src/Bundle
bash "$source_dir/tests/static-elf.sh" \
    /unpacked/bundle-cli/usr/bin/bundle /unpacked/bundle-runtime/usr/bin/bundle-runtime
safe_version() {
    runuser -u builder -- env -u DISPLAY -u WAYLAND_DISPLAY -u WAYLAND_SOCKET \
        -u DBUS_SESSION_BUS_ADDRESS -u DBUS_SYSTEM_BUS_ADDRESS "$1" --version
}
[[ $(safe_version /unpacked/bundle-cli/usr/bin/bundle) == "bundle $upstream_version" ]]
[[ $(safe_version /unpacked/bundle-portal/usr/bin/bundle-portal) == "bundle-portal $upstream_version" ]]
for name in bundle-portal bundle-manager; do
    runuser -u builder -- ldd "/unpacked/$name/usr/bin/$name" | tee "/build/$name-libs.txt"
    ! grep -Fq 'not found' "/build/$name-libs.txt"
done
# No GUI, real bus, FUSE mount, permission prompts or host app execution.
for name in "${names[@]}"; do
    install -m644 "/build/$name-$package_version-x86_64.pkg.tar.zst" /out/
done
