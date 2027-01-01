#!/usr/bin/env bash
# Build only; never start a session, install a package on the worker or sign.
set -euo pipefail
[[ $# == 1 && ( $1 == lawn-shell || $1 == lawn-auth ) ]]
name=$1
[[ $(id -u) == 0 && -d /out && -z $(find /out -mindepth 1 -print -quit) ]]
pacman -Syu --needed --noconfirm base-devel git rustup pkgconf python clang vulkan-headers \
    glibc libgcc wayland libxkbcommon libxkbcommon-x11 libxcb libx11 fontconfig freetype2 \
    libglvnd vulkan-icd-loader icu systemd-libs dbus openssl glib2 mesa vulkan-swrast gettext
pins=$(python3 /src/ci/lawn_optional_app.py pins /src/ci/promotion-plan.json "$name")
mapfile -t values <<<"$pins"
[[ ${#values[@]} == 4 ]]
version=${values[1]}
useradd --create-home --shell /bin/bash builder
install -d -o builder -g builder /build /build/runtime
chmod 700 /build/runtime
install -m644 "/src/packaging/$name/PKGBUILD" /build/PKGBUILD
chown builder:builder /build/PKGBUILD
runuser -u builder -- bash -ec '
  cd /build
  export XDG_RUNTIME_DIR=/build/runtime MEDUSIUM_CI_DIR=/src/ci CARGO_INCREMENTAL=0 CARGO_BUILD_JOBS=3
  unset DISPLAY WAYLAND_DISPLAY WAYLAND_SOCKET DBUS_SESSION_BUS_ADDRESS DBUS_SYSTEM_BUS_ADDRESS
  makepkg --noconfirm --cleanbuild --clean --log --nocheck
'
mapfile -t pkgs < <(find /build -maxdepth 1 -type f -name "$name-*.pkg.tar.zst")
[[ ${#pkgs[@]} == 1 && $(basename "${pkgs[0]}") == "$name-$version-x86_64.pkg.tar.zst" ]]
pkg=${pkgs[0]}
# Independent archive validation without running its executable.
PYTHONPATH=/src/ci python3 - "$pkg" "$name" <<'PY'
from pathlib import Path
import sys
import promote
promote.verify_package(Path(sys.argv[1]),sys.argv[2])
PY
mkdir /unpacked
bsdtar -xf "$pkg" -C /unpacked
readelf -d "/unpacked/usr/bin/$name" > /out/elf-needed.txt
if [[ $name == lawn-auth ]]; then
  # Current Auth CLI deliberately has no GUI/secure transport activation.
  if grep 'NEEDED' /out/elf-needed.txt | grep -Ev '\[(libc\.so\.6|libgcc_s\.so\.1|ld-linux-x86-64\.so\.2)\]'; then
    echo 'Auth runtime dependency set changed; qualify the new contract before publishing.' >&2
    exit 1
  fi
fi
install -m644 "$pkg" /out/
