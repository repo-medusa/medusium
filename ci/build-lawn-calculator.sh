#!/usr/bin/env bash
set -euo pipefail
[[ $(id -u) == 0 && -d /out && -z $(find /out -mindepth 1 -print -quit) ]]
pacman -Syu --needed --noconfirm base-devel git rustup pkgconf python clang vulkan-headers patch curl \
    glibc libgcc wayland libxkbcommon libxkbcommon-x11 libxcb libx11 fontconfig freetype2 \
    libglvnd vulkan-icd-loader openssl glib2 icu systemd-libs dbus alsa-lib mesa vulkan-swrast
pins=$(python3 /src/ci/lawn_calculator.py pins /src/ci/promotion-plan.json)
mapfile -t values <<<"$pins"
[[ ${#values[@]} == 6 ]]
version=${values[1]}
useradd --create-home --shell /bin/bash builder
install -d -o builder -g builder /build /build/runtime
chmod 700 /build/runtime
install -m644 /src/packaging/lawn-calculator/PKGBUILD /build/PKGBUILD
chown builder:builder /build/PKGBUILD
runuser -u builder -- bash -ec '
  cd /build
  export XDG_RUNTIME_DIR=/build/runtime MEDUSIUM_CI_DIR=/src/ci CARGO_INCREMENTAL=0 CARGO_BUILD_JOBS=3
  unset DISPLAY WAYLAND_DISPLAY WAYLAND_SOCKET DBUS_SESSION_BUS_ADDRESS DBUS_SYSTEM_BUS_ADDRESS
  makepkg --noconfirm --cleanbuild --clean --log --nocheck
'
mapfile -t pkgs < <(find /build -maxdepth 1 -type f -name 'lawn-calculator-*.pkg.tar.zst')
[[ ${#pkgs[@]} == 1 && $(basename "${pkgs[0]}") == "lawn-calculator-$version-x86_64.pkg.tar.zst" ]]
pkg=${pkgs[0]}
PYTHONPATH=/src/ci python3 - "$pkg" <<'PY'
from pathlib import Path
import sys
import promote as p
p.verify_package(Path(sys.argv[1]),'lawn-calculator')
PY
install -m644 "$pkg" /out/
