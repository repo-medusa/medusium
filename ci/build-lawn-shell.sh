#!/usr/bin/env bash
# Isolated unsigned build, no host services, no signing environment.
set -euo pipefail
[[ $# == 1 && $(id -u) == 0 && -d /out && -z $(find /out -mindepth 1 -print -quit) ]]
case "$1" in
    dock) component=dock ;;
    panel) component=panel ;;
    *) exit 2 ;;
esac
name="lawn-$component"
pacman -Syu --needed --noconfirm base-devel git rustup pkgconf python clang gettext vulkan-headers \
    glibc libgcc wayland libxkbcommon libxkbcommon-x11 libxcb libx11 fontconfig freetype2 \
    libglvnd vulkan-icd-loader alsa-lib openssl glib2 icu systemd-libs dbus \
    mesa vulkan-swrast libpipewire noto-fonts noto-fonts-cjk noto-fonts-emoji patch curl
pkg-config --exists icu-uc
pins=$(python3 /src/ci/shell-pins.py /src/ci/promotion-plan.json "$component")
mapfile -t values <<<"$pins"
[[ ${#values[@]} == 6 ]]
commit=${values[0]}; version=${values[1]}; legacy=${values[4]}; gpui_base=${values[5]}
[[ $commit =~ ^[0-9a-f]{40}$ ]]
if [[ $legacy != - ]]; then [[ $(vercmp "$version" "$legacy") == 1 ]]; fi
useradd --create-home --shell /bin/bash builder
install -d -o builder -g builder /build /build/runtime
chmod 700 /build/runtime
install -m644 /src/packaging/"$name"/PKGBUILD /build/PKGBUILD
chown builder:builder /build/PKGBUILD
runuser -u builder -- bash -ec '
    cd /build
    export XDG_RUNTIME_DIR=/build/runtime MEDUSIUM_CI_DIR=/src/ci
    unset DISPLAY WAYLAND_DISPLAY WAYLAND_SOCKET DBUS_SESSION_BUS_ADDRESS DBUS_SYSTEM_BUS_ADDRESS
    export CARGO_INCREMENTAL=0 CARGO_BUILD_JOBS=3 CARGO_PROFILE_DEV_DEBUG=0 CARGO_PROFILE_TEST_DEBUG=0
    # Build the release package without source tests.
    makepkg --noconfirm --cleanbuild --clean --log --nocheck
    makepkg --printsrcinfo > .SRCINFO
' -- "$component"
mapfile -t pkgs < <(find /build -maxdepth 1 -type f -name "$name-*.pkg.tar.zst")
[[ ${#pkgs[@]} == 1 ]]
pkg=${pkgs[0]}
[[ $(basename "$pkg") == "$name-$version-x86_64.pkg.tar.zst" ]]
mkdir /unpacked
bsdtar -xf "$pkg" -C /unpacked
grep -qx "pkgname = $name" /unpacked/.PKGINFO
grep -qx "pkgver = $version" /unpacked/.PKGINFO
grep -qx 'arch = x86_64' /unpacked/.PKGINFO
binary="/unpacked/usr/bin/$name"
test -f "$binary" && test -x "$binary" && test ! -u "$binary" && test ! -g "$binary"
# Assert no global Cutefish catalogs, services, autostart entries or files.
[[ $(find /unpacked/usr/bin -type f -printf '%f\n') == "$name" ]]
for path in /unpacked/etc /unpacked/usr/share/locale /unpacked/usr/share/dbus-1 /unpacked/usr/share/applications /unpacked/usr/lib/systemd; do
    test ! -e "$path"
done
for domain in toolkit framework; do
    [[ $(find "/unpacked/usr/share/$name/locale" -name "cutefish-$domain.mo" -type f | wc -l) == 23 ]]
done
ldd "$binary" | tee /build/shared-libraries.txt
! grep -Fq 'not found' /build/shared-libraries.txt
receipts="/unpacked/usr/share/$name/native-deps.tsv"
grep -Fxq $'gpui-fast-linux\t0.1.24\t6cc51a31e5e6ced7a24010af692016d99c3748c5aaa00873e6f9179dd94e24ec' "$receipts"
[[ $(wc -l < "$receipts") == 4 ]]
for key in gpui-patch-sha256 cargo-lock-sha256 artwork-manifest-sha256; do
    grep -Eq "^${key}"$'\t''[0-9a-f]{64}$' "$receipts"
done
notices="/unpacked/usr/share/licenses/$name"
for notice in lawn-framework/LICENSES/Chromium-BSD-3-Clause.txt artwork/source-manifest.tsv gpui-fast-linux/LICENSE; do
    test -s "$notices/$notice"
done
[[ $(sha256sum "$notices/artwork/source-manifest.tsv" | cut -d ' ' -f1) == $(awk -F'\t' '$1=="artwork-manifest-sha256" {print $2}' "$receipts") ]]
if [[ $gpui_base == yes ]]; then
    printf '%s  %s\n' d1b0449e5478c574ba4f686c2656df7fe77d66821a61f8b6ed3378a58ed9a811 "$notices/gpui-base/LICENSE-APACHE" | sha256sum -c -
fi
grep -qx 'license = Apache-2.0' /unpacked/.PKGINFO
if [[ $component == panel ]]; then
    for notice in LICENSES/Cutefish-BSD-3-Clause.txt artwork/NOTICE.md artwork/LICENSE.cutefish artwork/LICENSE.paper-CC-BY-SA-4.0; do
        test -s "$notices/$notice"
    done
    grep -qx 'license = CC-BY-SA-4.0' /unpacked/.PKGINFO
else
    for notice in LICENSES/Cutefish-BSD-3-Clause.txt LICENSES/Cutefish-compositor-BSD-3-Clause.txt LICENSES/Chromium-BSD.txt LICENSES/GPUI-Apache-2.0.txt artwork/README.md; do
        test -s "$notices/$notice"
    done
fi
install -m644 "$pkg" /out/
install -m644 /build/.SRCINFO /out/SRCINFO
install -m644 /build/shared-libraries.txt /out/shared-libraries.txt
install -m644 "/unpacked/usr/share/$name/source-revisions.tsv" /out/source-revisions.tsv
printf '%s\n' 'UNSIGNED EXPERIMENTAL CANDIDATE: locked default-GUI release build, archive and source receipts; no test suite or runtime smoke tests. A qualified native Lawn session requires separate validation. Signing requires the verified Medusium publisher.' >/out/QUALIFICATION.txt
(cd /out && sha256sum ./*.pkg.tar.zst > SHA256SUMS)
pacman -Q >/out/build-packages.txt
