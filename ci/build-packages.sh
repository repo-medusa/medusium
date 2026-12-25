#!/usr/bin/env bash
# Run inside a disposable Arch Linux container. No signing key or host services.
set -euo pipefail
[[ $(id -u) == 0 ]]
pacman -Syu --needed --noconfirm \
    base-devel git rustup glibc libgcc bubblewrap erofsfuse openssl \
    xdg-desktop-portal xdg-desktop-portal-gtk xdg-dbus-proxy

useradd --create-home --shell /bin/bash builder
install -d -o builder -g builder /build
install -m644 /src/packaging/bundle-portal/PKGBUILD /build/PKGBUILD
chown builder:builder /build/PKGBUILD

# Build the release package without root. Full source tests belong to Bundle CI;
# keep the real archive and entrypoint checks below, without host D-Bus/GPU/FUSE.
runuser -u builder -- bash -ec '
    cd /build
    makepkg --noconfirm --cleanbuild --clean --log --nocheck
    makepkg --printsrcinfo > .SRCINFO
'
mapfile -t packages < <(find /build -maxdepth 1 -type f -name 'bundle-portal-*.pkg.tar.zst')
[[ ${#packages[@]} == 1 ]]
pkg="${packages[0]}"
# Validate actual archive contents and metadata rather than just compilation.
mkdir /unpacked
bsdtar -xf "$pkg" -C /unpacked
grep -qx 'pkgname = bundle-portal' /unpacked/.PKGINFO
grep -qx 'pkgver = 0.4.0rc2-1' /unpacked/.PKGINFO
grep -qx 'arch = x86_64' /unpacked/.PKGINFO
test "$(find /unpacked/usr -type f -printf '%P\n' | sort)" = "$(printf '%s\n' \
    bin/bundle-portal \
    share/dbus-1/services/io.github.fakelog.Bundle.Portal.service \
    share/licenses/bundle-portal/LICENSE | sort)"
test -x /unpacked/usr/bin/bundle-portal
grep -qx 'Name=io.github.fakelog.Bundle.Portal' \
    /unpacked/usr/share/dbus-1/services/io.github.fakelog.Bundle.Portal.service
grep -qx 'Exec=/usr/bin/bundle-portal serve' \
    /unpacked/usr/share/dbus-1/services/io.github.fakelog.Bundle.Portal.service
test "$(runuser -u builder -- /unpacked/usr/bin/bundle-portal --version)" = 'bundle-portal 0.4.0-rc2'
# Exercise the trusted opener's early rejection of a non-regular file.
# No daemon is started, no payload is executed and no FUSE mount is made.
runuser -u builder -- bash -ec '
    mkfifo /build/fifo
    set +e
    timeout 5 /unpacked/usr/bin/bundle-portal open /build/fifo > /build/rejection.log 2>&1
    result=$?
    set -e
    [[ $result != 0 && $result != 124 && $result != 137 ]]
    grep -Fq "expected a regular .bundle file" /build/rejection.log
    rm /build/fifo
'
install -m644 "$pkg" /out/
install -m644 /build/.SRCINFO /out/SRCINFO
printf '%s\n' 49ccf117650d663a9f4588d1abf7e8b7f2d53f12 >/out/bundle-source.txt
(cd /out && sha256sum ./*.pkg.tar.zst > SHA256SUMS)
pacman -Q > /out/build-packages.txt
