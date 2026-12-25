# Lawn compositor (preview package)

The authoritative Arch recipe is `packaging/arch/PKGBUILD` in the exact
compositor commit named by `source-revision`. The preview builder retrieves
that recipe from Git, verifies the commit, and changes only build-host details: it declares `rustup` and selects the
exact upstream-validated Rust 1.101.0 toolchain (rather than enabling Arch
Extra-Testing), and disables stripping/debug splitting, which would otherwise
invalidate the source package's verified payload hashes. On Arch ICU4C 78,
`icu-i18n.pc` exposes only `-licui18n` and marks `icu-uc` private, while the
pinned Toolkit locale adapter directly calls resource functions in `icuuc`.
The package recipe explicitly links `-l dylib=icuuc` during build and check.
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
It includes the real upstream check suite, package contents and executable
headless/negative-native startup checks; it does not qualify native VM,
physical hardware or display-manager authentication. It cannot reach Pages
or signing through this workflow.

Promotion is a separate maintainer decision after the exact source commit's
upstream validation and native VM qualification, plus package evidence for
Arch installation/rollback. The existing `Build and publish Medusium` publisher
must remain the **only** publisher of `[medusium]`. At promotion, extend its
strict package allowlist and build inputs to include the exact approved Lawn
archive alongside (never instead of) `bundle-portal`, verify both SHA-256 and
package identities, use a release-version sequence that increases under pacman `vercmp`
(the current preview Git hash is not monotonic), and regenerate/sign the complete database in one run with
the existing Medusium key. Never deploy this preview artifact by itself to the
stable Pages location or publish a new key. No dependency or client is added
to the signed feed by this preview lane.
