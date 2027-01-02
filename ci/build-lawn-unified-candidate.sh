#!/usr/bin/env bash
# Isolated unsigned Arch build only. No companion install or session launch.
set -euo pipefail
[[ $(id -u) == 0 && -d /out && -z $(find /out -mindepth 1 -print -quit) ]]
pacman -Syu --needed --noconfirm \
    base-devel git rustup pkgconf gettext desktop-file-utils wayland-protocols python \
    libdrm mesa libglvnd wayland libxkbcommon libinput seatd libxcb icu \
    fontconfig freetype2 harfbuzz pam systemd-libs xorg-xwayland dbus \
    noto-fonts noto-fonts-cjk noto-fonts-emoji wayland-utils xorg-xkbcomp xkeyboard-config
pkg-config --atleast-version=1.23 wayland-server
pkg-config --atleast-version=1.23 libinput
pkg-config --exists icu-uc
fc-list ':charset=4e2d' family | grep -F 'Noto Sans CJK'
fc-list ':charset=1f600' family | grep -F 'Noto Color Emoji'
useradd --create-home --shell /bin/bash builder
install -d -o builder -g builder /build /build/recipe /build/runtime
chmod 700 /build/runtime
install -m644 -o builder -g builder /src/packaging/compositor-unified-candidate/PKGBUILD /build/recipe/PKGBUILD
runuser -u builder -- bash -ec '
    export RUSTUP_HOME=/build/rustup CARGO_HOME=/build/cargo RUSTUP_TOOLCHAIN=1.101.0
    rustup toolchain install 1.101.0 --profile minimal --no-self-update
    [[ $(rustc --version) == rustc\ 1.101.0\ * ]]
    cd /build/recipe
    export MEDUSIUM_CI_DIR=/src/ci
    export MEDUSIUM_CANDIDATE_PLAN=/src/packaging/compositor-unified-candidate/source-selection.json
    export XDG_RUNTIME_DIR=/build/runtime CARGO_INCREMENTAL=0 CARGO_BUILD_JOBS=3
    export CARGO_PROFILE_DEV_DEBUG=0 CARGO_PROFILE_TEST_DEBUG=0
    unset DISPLAY WAYLAND_DISPLAY WAYLAND_SOCKET DBUS_SESSION_BUS_ADDRESS DBUS_SYSTEM_BUS_ADDRESS
    makepkg --noconfirm --cleanbuild --clean --log --nocheck
'
expected=$(PYTHONPATH=/src/ci python3 -B -c 'import json,lawn_unified_candidate as c; print(c.filename(json.load(open("/src/packaging/compositor-unified-candidate/source-selection.json"))))')
mapfile -t packages < <(find /build/recipe -maxdepth 1 -type f -name '*.pkg.tar.zst')
[[ ${#packages[@]} == 1 && $(basename "${packages[0]}") == "$expected" ]]
install -m644 "${packages[0]}" /out/
install -m644 /build/recipe/candidate-build.jsonl /out/
install -m644 /build/recipe/candidate-linked-elf.sha256 /out/
