# Lawn compositor (preview package)

The authoritative Arch recipe is `packaging/arch/PKGBUILD` in the exact
compositor commit named by `source-revision`. The preview builder retrieves
that recipe from Git, verifies the commit, and changes only build-host details: it declares `rustup` and selects the
exact upstream-validated Rust 1.101.0 toolchain (rather than enabling Arch
Extra-Testing), and disables stripping/debug splitting, which would otherwise
invalidate the source package's verified payload hashes. On Arch ICU4C 78,
`icu-i18n.pc` exposes only `-licui18n` and marks `icu-uc` private, while the
pinned Toolkit locale adapter directly calls resource functions in `icuuc`.
The package recipe explicitly links `-l dylib=icuuc` for its build/check functions.
This is a build-host adaptation; a future Toolkit revision should probe
`icu-uc` itself and the package adaptation can then be removed. No upstream
source tree or runtime package metadata is replaced.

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
CI. It still verifies the package contents and actual executable with
headless and negative-native startup checks. That evidence does not qualify
native VM, physical hardware or display-manager authentication, nor imply
that the source repository's tests passed. The upstream recipe retains its
check() for developers who explicitly run makepkg with checks enabled.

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
