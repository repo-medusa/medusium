#!/usr/bin/env bash
# Isolated Arch build lane. No signing key, no host seat, no installation,
# no publication. Use the selected compositor's actual upstream PKGBUILD.
set -euo pipefail
[[ $(id -u) == 0 && -d /out && -z $(find /out -mindepth 1 -print -quit) ]]
read -r source_commit </src/packaging/lawn-compositor/source-revision
[[ "$source_commit" =~ ^[0-9a-f]{40}$ ]]
source_url=https://github.com/os-medusa/lawn-compositor.git
export LAWN_SOURCE_COMMIT="$source_commit"
# Runtime/build dependencies of the source recipe, plus its executable-level
# smoke test and genuine font data. All from official Arch repositories.
pacman -Syu --needed --noconfirm \
    base-devel git rustup pkgconf gettext desktop-file-utils wayland-protocols python \
    libdrm mesa libglvnd wayland libxkbcommon libinput seatd libxcb icu \
    fontconfig freetype2 harfbuzz pam systemd-libs xorg-xwayland xorg-xauth dbus \
    noto-fonts noto-fonts-cjk noto-fonts-emoji wayland-utils xorg-xkbcomp xkeyboard-config
pkg-config --atleast-version=1.23 wayland-server
pkg-config --atleast-version=1.23 libinput
pkg-config --exists icu-uc
fc-list ':charset=4e2d' family | grep -F 'Noto Sans CJK'
fc-list ':charset=1f600' family | grep -F 'Noto Color Emoji'
useradd --create-home --shell /bin/bash builder
install -d -o builder -g builder /build /build/recipe /build/runtime
chmod 700 /build/runtime
# Fetch exactly the revision and check the real packaging/source identity.
runuser -u builder -- bash -ec '
    git init /build/upstream
    git -C /build/upstream remote add origin "$1"
    git -C /build/upstream fetch --depth=1 origin "$2"
    git -C /build/upstream checkout --detach FETCH_HEAD
    [[ $(git -C /build/upstream rev-parse HEAD) == "$2" ]]
    cp /build/upstream/packaging/arch/PKGBUILD /build/recipe/PKGBUILD
    # Arch Extra currently ships Rust 1.100; the upstream validation and
    # source recipe require >=1.101. Install the exact validated rustup
    # toolchain, and declare its actual Arch build dependency. Do not bypass
    # pacman/makepkg dependency checks or use the testing repositories.
    python3 - <<"PYRECIPE"
from pathlib import Path
p = Path("/build/recipe/PKGBUILD")
s = p.read_text()
old = "\x27rust>=1.101\x27"
assert s.count(old) == 1, "Unexpected upstream Rust requirement"
s = s.replace(old, "\x27rustup\x27")
# ICU4C common resource functions are in icuuc. The pinned Toolkit
# only probes icu-i18n, whose Arch pc file lists icu-uc privately.
# Add the actual direct native dependency at final Rust link time in
# both recipe functions, without editing any upstream source checkout.
anchor = "  source packaging/build-env.sh\n"
assert s.count(anchor) == 2, "Unexpected upstream build/check functions"
s = s.replace(anchor, anchor + "  export RUSTFLAGS=\"${RUSTFLAGS:-} -l dylib=icuuc\"\n")
p.write_text(s)
PYRECIPE
    export RUSTUP_HOME=/build/rustup CARGO_HOME=/build/cargo RUSTUP_TOOLCHAIN=1.101.0
    rustup toolchain install 1.101.0 --profile minimal --no-self-update
    [[ $(rustc --version) == rustc\ 1.101.0\ * ]]
    rustc --version > /build/rust-version.txt
    # The upstream stage contains hashes of its real built payload. Arch
    # makepkg stripping/debug splitting would invalidate those hashes after
    # package(); do not let postprocessing rewrite the verified contents.
    printf "\noptions+=(\047!strip\047 \047!debug\047 \047!lto\047)\n" >> /build/recipe/PKGBUILD
    cd /build/recipe
    export LAWN_SOURCE_COMMIT="$2"
    export XDG_RUNTIME_DIR=/build/runtime CARGO_INCREMENTAL=0 CARGO_BUILD_JOBS=3
    export CARGO_PROFILE_DEV_DEBUG=0 CARGO_PROFILE_TEST_DEBUG=0
    # Source-owned Cargo checks run in the compositor CI, not again here.
    # Keep the real build and archive/native-negative/headless smoke below.
    makepkg --noconfirm --cleanbuild --clean --log --nocheck
    makepkg --printsrcinfo > .SRCINFO
' -- "$source_url" "$source_commit"
mapfile -t packages < <(find /build/recipe -maxdepth 1 -type f -name 'lawn-compositor-*.pkg.tar.zst')
[[ ${#packages[@]} == 1 ]]
pkg=${packages[0]}
expected="lawn-compositor-0.1.0.r${source_commit:0:12}-1-x86_64.pkg.tar.zst"
[[ $(basename "$pkg") == "$expected" ]]
# Verify the finished pacman archive, not only the upstream stage.
mkdir /unpacked
bsdtar -xf "$pkg" -C /unpacked
grep -qx 'pkgname = lawn-compositor' /unpacked/.PKGINFO
grep -qx "pkgver = 0.1.0.r${source_commit:0:12}-1" /unpacked/.PKGINFO
grep -qx 'arch = x86_64' /unpacked/.PKGINFO
bash /build/upstream/packaging/verify-stage.sh /unpacked
# No privileged auth helper or host session is exercised. This tests
# the archive's actual executable with a private Wayland socket and
# ensures invalid native startup fails closed, never falling back.
runuser -u builder -- python3 /build/upstream/ci/smoke-entry.py /unpacked/usr/bin/lawn-compositor
install -m644 "$pkg" /out/
install -m644 /build/recipe/.SRCINFO /out/SRCINFO
printf '%s\n' "$source_commit" >/out/lawn-compositor-source.txt
printf '%s\n' '6e6d8d84eb244cd2f2b67abc627f556a378a10b1' >/out/lawn-toolkit-source.txt
printf '%s\n' 'UNSIGNED EXPERIMENTAL CANDIDATE: locked Arch release build, archive validation and executable smoke; full source tests are not repeated here. Native VM/physical session qualification is separate. Signing requires the verified additive Medusium publisher.' >/out/QUALIFICATION.txt
(cd /out && sha256sum ./*.pkg.tar.zst > SHA256SUMS)
pacman -Q > /out/build-packages.txt
install -m644 /build/rust-version.txt /out/rust-version.txt
