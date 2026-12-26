# Lawn external shell development previews

The current Dock and Panel are independent native Wayland clients, not a
second in-compositor shell. This recipe intentionally packages their real
GUI-enabled binaries at fixed source snapshots; it does not claim that
all desktop and hardware behavior is qualified. The new Panel consumes the
existing supervised native protocol contracts on its GPUI-owned connection.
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
feature and Panel's desktop feature use Toolkit's native-locale adapter.
Both packages explicitly link `icuuc`, the direct resource API library omitted
by Arch's `icu-i18n.pc` public link flags. Both clients' exact official
`gpui-fast-linux` 0.1.24 `.crate` is a checksummed, non-extracted makepkg
source; each source-owned `prepare-gpui-native.sh` verifies the same SHA-256
and applies only its pinned patch into an ignored dependency directory.
The locked release uses the source default native GUI features. Each package
retains the original Cutefish BSD, Chromium and official GPUI Apache-2.0
notices. Dock also retains the source patch's Apache-2.0 notice at its own
source-license path, independently of the official crate's LICENSE; Panel
preserves the Paper CC-BY-SA-4.0 artwork license. Dock's embedded
original SVGs have a deterministic relative-path SHA-256 manifest, while
Panel retains its exact upstream artwork manifest. Both ship `native-deps.tsv`
with official archive, patch, Cargo.lock and artwork-manifest receipts. The
publisher verifies the complete envelope against the reviewed source pin.

Panel uses `0.1.0.r24.<source-short-SHA>-1`, strictly above signed r23;
Dock uses `0.1.0.r4.<source-short-SHA>-1`, strictly above signed r3.
Both are built from the exact qualified gpui-base consumer commits and the
same Toolkit source pin `2fb00135b617438773b1311426ea1bd83b1b1967`.
The locked `gpui-base` 1.1.0 archive and original Apache license are verified
and the license is retained in both packages. The experimental patched GPUI
and Base prototypes are not used. Each explicit sequence advances
from its own previously signed version. The CLI version remains 0.1.0; raw Git hash order must not
control package ordering. Arch vercmp independently checks strict increase.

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
client repositories, not duplicated in this package lane. Actual GUI interaction, supervised compositor protocol
consumption and real hardware/service acceptance require independent
validation; successful packaging is not proof of source CI or full session
qualification. The build lane never signs; the separate verified Medusium
publisher can add a successful artifact as experimental.
