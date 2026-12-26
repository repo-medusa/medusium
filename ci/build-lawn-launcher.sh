#!/usr/bin/env bash
set -euo pipefail
[[ $(id -u) == 0 && -d /out && -z $(find /out -mindepth 1 -print -quit) ]]
pacman -Syu --needed --noconfirm base-devel git rustup pkgconf python clang vulkan-headers glibc libgcc wayland libxkbcommon libxkbcommon-x11 libxcb libx11 fontconfig freetype2 libglvnd vulkan-icd-loader alsa-lib openssl glib2 icu systemd-libs dbus mesa vulkan-swrast
pins=$(python3 /src/ci/launcher-pins.py /src/ci/promotion-plan.json)
mapfile -t values <<<"$pins"
[[ ${#values[@]} == 4 ]]
version=${values[1]}
useradd --create-home --shell /bin/bash builder
install -d -o builder -g builder /build /build/runtime
chmod 700 /build/runtime
install -m644 /src/packaging/lawn-launcher/PKGBUILD /build/PKGBUILD
chown builder:builder /build/PKGBUILD
runuser -u builder -- bash -ec '
  cd /build
  export XDG_RUNTIME_DIR=/build/runtime MEDUSIUM_CI_DIR=/src/ci CARGO_INCREMENTAL=0 CARGO_BUILD_JOBS=3
  unset DISPLAY WAYLAND_DISPLAY WAYLAND_SOCKET DBUS_SESSION_BUS_ADDRESS DBUS_SYSTEM_BUS_ADDRESS
  makepkg --noconfirm --cleanbuild --clean --log --nocheck
  makepkg --printsrcinfo > .SRCINFO
'
mapfile -t pkgs < <(find /build -maxdepth 1 -type f -name 'lawn-launcher-*.pkg.tar.zst')
[[ ${#pkgs[@]} == 1 && $(basename "${pkgs[0]}") == "lawn-launcher-$version-x86_64.pkg.tar.zst" ]]
pkg=${pkgs[0]}
mkdir /unpacked
bsdtar -xf "$pkg" -C /unpacked
for bin in lawn-launcher-classic lawn-launcher-fullscreen; do
    binary=/unpacked/usr/bin/$bin
    test -x "$binary" && test ! -u "$binary" && test ! -g "$binary"
    ldd "$binary" | tee -a /build/shared-libraries.txt
done
! grep -Fq 'not found' /build/shared-libraries.txt
PYTHONPATH=/src/ci python3 - "$pkg" <<'PY'
from pathlib import Path
import sys
import promote
promote.verify_package(Path(sys.argv[1]),'lawn-launcher')
PY
install -m644 "$pkg" /out/
install -m644 /build/.SRCINFO /out/SRCINFO
install -m644 /build/shared-libraries.txt /out/shared-libraries.txt
install -m644 /unpacked/usr/share/lawn-launcher/source-revisions.tsv /out/source-revisions.tsv
printf '%s\n' 'UNSIGNED EXPERIMENTAL CANDIDATE: both native Launcher providers compiled; archive and source receipts checked; no tests or runtime smoke run.' >/out/QUALIFICATION.txt
(cd /out && sha256sum ./*.pkg.tar.zst > SHA256SUMS)
pacman -Q >/out/build-packages.txt
