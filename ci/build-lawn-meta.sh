#!/usr/bin/env bash
# Build the empty metapackage; dependency presence is checked at publication.
set -euo pipefail
[[ $# == 0 && $(id -u) == 0 && -d /out && -z $(find /out -mindepth 1 -print -quit) ]]
pacman -Syu --needed --noconfirm base-devel
useradd --create-home --shell /bin/bash builder
install -d -o builder -g builder /build
install -m644 -o builder -g builder /src/packaging/lawn-desktop/PKGBUILD /build/PKGBUILD
runuser -u builder -- bash -ec 'cd /build; makepkg --noconfirm --nodeps --nocheck'
mapfile -t pkgs < <(find /build -maxdepth 1 -type f -name 'lawn-desktop-*.pkg.tar.zst')
[[ ${#pkgs[@]} == 1 ]]
install -m644 "${pkgs[0]}" /out/
