# Lawn external shell development previews

The current Dock and Panel are independent native Wayland clients, not a
second in-compositor shell. This recipe intentionally packages their real
GUI-enabled binaries at fixed source snapshots; it does not claim that
these clients have adopted all new compositor-side consumer contracts.
The existing native Lawn session decides whether and when to supervise
installed clients. No new systemd service, XDG autostart, second panel or
Cutefish replacement is installed. Calculator stays a Bundle application.

The public source, Toolkit and Framework commits are pinned in PKGBUILD.
The upstream `prepare-deps.sh` checks each actual Git checkout and makes only
its known, ignored Framework manifest adjustment. No source tree is vendored
or copied into this Medusium repository. Toolkit/Framework are linked Rust
source dependencies; they do not become redundant runtime pacman packages.
Each archive includes its original Toolkit/Framework catalogs at a private
compile-time locale prefix, preserving the original gettext domains without
overwriting a C++ Cutefish installation. The pinned Dock's Framework files
feature uses Toolkit's native-locale adapter; its package explicitly links
`icuuc`, the direct resource API library omitted by Arch's `icu-i18n.pc`
public link flags. Panel does not enable that feature.

Local entry point (from repository root, fresh disposable Arch container):

```sh
mkdir shell-preview
docker run --rm \
  -v "$PWD/packaging:/src/packaging:ro" \
  -v "$PWD/ci:/src/ci:ro" \
  -v "$PWD/shell-preview:/out" \
  archlinux:base bash /src/ci/build-lawn-shell-preview.sh dock
(cd shell-preview && sha256sum -c SHA256SUMS)
```

Use `panel` for the other package and an empty output directory. The
artifact-only Actions matrix does the same. It uses `makepkg --nocheck`
for the locked default-GUI release and keeps archive checks plus safe packaged
CLI smoke. Full source tests, including private-bus fixtures, remain in the
client repositories, not duplicated in this package lane. The source CI's
older private-token gates should be adapted to the now-public dependencies
separately. Actual GUI interaction, supervised compositor protocol
consumption and real hardware/service acceptance require independent
validation; successful packaging is not proof of source CI or full session
qualification. The build lane never signs; the separate verified Medusium
publisher can add a successful artifact as experimental.
