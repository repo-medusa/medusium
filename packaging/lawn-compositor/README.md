# Lawn compositor (preview package)

The authoritative Arch recipe is `packaging/arch/PKGBUILD` in the exact
compositor commit named by `source-revision`. The preview builder retrieves
that recipe from Git, verifies the commit, and changes only build-host details: it declares `rustup` and selects the
exact upstream-validated Rust 1.101.0 toolchain (rather than enabling Arch
Extra-Testing), and disables stripping/debug splitting, which would otherwise
invalidate the source package's verified payload hashes. It additionally
applies a package-only monotonic version, `0.1.1.r4.689c7e536433-1`,
because the historical raw Git hash version is not ordered correctly by
pacman. The compositor executable's upstream version is unchanged.
The exact source pin is the [Vulkan SHM composition and native promotion safety update](https://github.com/os-medusa/lawn-compositor/commit/689c7e536433823f687887406fcf3ca707e5b523),
successor to the r3 experimental native SDR package with the minimize and Overview corrections. Its packaging profile and
locked Vulkan feature graph are unchanged. The build explicitly selects `LAWN_BUILD_VULKAN=1`
and compiles the optional `vulkan` feature alongside ordinary GLES. The default
`Lawn (Wayland)` session is unchanged; select **Lawn (Vulkan)** at login for
the opt-in path. The entry executes only `lawn-session --renderer=vulkan`.
The installed loader and matching hardware ICD are optional package
dependencies; do not force a particular vendor or install lavapipe as a
runtime fallback. The build worker uses the software ICD for isolated smoke
only. Vulkan has not been qualified on the user's physical DRM device.
The recipe retains XWayland and does not reintroduce xorg-xauth.
On Arch ICU4C 78,
`icu-i18n.pc` exposes only `-licui18n` and marks `icu-uc` private, while the
pinned Toolkit locale adapter directly calls resource functions in `icuuc`.
The package recipe explicitly links `-l dylib=icuuc` for its build/check functions.
This is a build-host adaptation; a future Toolkit revision should probe
`icu-uc` itself and the package adaptation can then be removed. No upstream
source tree or declared runtime dependencies are replaced. The builder and
publisher check the exact source receipt, package layout, executable modes,
PAM/desktop paths, notices, fixed assets, protocol XML and complete stage
payload digest coverage.

Run from this repository's root in a disposable Arch build container:

```sh
mkdir lawn-preview
docker run --rm \
  -v "$PWD/packaging:/src/packaging:ro" \
  -v "$PWD/ci:/src/ci:ro" \
  -v "$PWD/lawn-preview:/out" \
  archlinux:base bash /src/ci/build-lawn-preview.sh
(cd lawn-preview && sha256sum -c SHA256SUMS)
```

The artifact is an unsigned, separately named **development preview**.
Medusium uses `makepkg --nocheck` to build the locked release without repeating
source Cargo tests/checks; those remain in the compositor source repository's
CI. It verifies the exact feature graph, both session entries, all twelve license
texts, the package contents and actual compiled binary profiles. The package
smoke checks default GLES-selected native-negative admission and a real named
headless registry with an invalid Vulkan ICD, then the actual Vulkan GPU
initial frame and configured Wayland SHM layer frame under the isolated
software ICD, plus absent-device, login and missing-ICD refusal. This is not
a physical native GLES/Vulkan GPU, KMS, HDR, multi-GPU or authentication
qualification. The upstream recipe retains its
check() for developers who explicitly run makepkg with checks enabled.

Before uploading the unsigned artifact, the workflow waits for the exact
approved public source ordinary and Vulkan qualification runs and the exact
reviewed matching native VM run with actual virtual-session evidence (not
merely a skipped successful VM workflow). It appends the successful run/artifact IDs to the signed build
qualification evidence; no source test is repeated in the packaging lane.

The build lane never has a signing key. The separate existing
`Build and publish Medusium` publisher remains the **only** publisher of
`[medusium]`. It can promote a verified successful package as experimental
on current main, preserving each already signed archive (including the
exact existing Bundle bytes). Do not imply stable native-session readiness:
full source qualification, native VM/hardware and installation/rollback
are separate release gates. Changing a published archive requires a new
version/pkgrel that increases under pacman `vercmp` (the original preview
Git hash alone is not monotonic). Do not overwrite an existing version's
archive or deploy a partial feed.
