#!/usr/bin/env python3
"""Promote only reviewed Arch build artifacts. No build or GitHub API read
has access to the signing secret; the signer revalidates the received input.
Never overwrite or remove an existing signed archive. One explicitly pinned
active transition may replace only its component's database entry. Earlier
retirements remain immutable, verified history on every subsequent release.
"""
import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zipfile

HERE = Path(__file__).resolve().parent
REPO = "repo-medusa/medusium"
URL = "https://repo-medusa.github.io/medusium/"
PLAN = json.loads((HERE / "promotion-plan.json").read_text())
LAWN = PLAN["lawn"]
PACKAGES = {"bundle-portal": PLAN["bundle"], **LAWN}
HEX = re.compile(r"[0-9a-f]{64}")
LIMIT = 2 * 1024**3


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def sha(path):
    require(path.is_file() and not path.is_symlink(), f"Not a regular file: {path}")
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def check_sha(path, expected):
    require(HEX.fullmatch(expected) and sha(path) == expected, f"Bad SHA256: {path}")


def exact_text(path, expected):
    require(path.is_file() and not path.is_symlink() and path.read_text() == expected,
            f"Unexpected metadata: {path}")


def actual_package_name(name, meta):
    actual = meta.get("package_name", name)
    require(actual == name or (name == "lawn-compositor" and actual == "compositor"),
            "Unexpected actual package identity")
    return actual


def logical_package_name(actual):
    return "lawn-compositor" if actual == "compositor" else actual


def filename(name, catalog=None):
    meta = (PACKAGES if catalog is None else catalog)[name]
    return f"{actual_package_name(name, meta)}-{meta['version']}-x86_64.pkg.tar.zst"


def directory(name, catalog=None):
    meta = (PACKAGES if catalog is None else catalog)[name]
    return f"{actual_package_name(name, meta)}-{meta['version']}"


def component_for(transition):
    # Legacy transition IDs remain unchanged. Every later ID includes the
    # explicitly numbered previous release, not an ambient source or path.
    require(re.fullmatch(r"lawn-(?:panel|dock|compositor|settings|launcher)(?:-r[1-9][0-9]*)?", transition) is not None,
            "Unknown retirement generation")
    return transition.split("-r", 1)[0]


def upgrades():
    # Retain the first Panel/Dock plans as-is; append later generations.
    # Exactly one explicit migration ID may admit its pinned previous feed.
    result = {name: PLAN[key] for name, key in (("lawn-panel", "panel_upgrade"),
              ("lawn-dock", "dock_upgrade"), ("lawn-compositor", "compositor_upgrade")) if key in PLAN}
    for transition, upgrade in PLAN.get("subsequent_upgrades", {}).items():
        component_for(transition)
        match = re.fullmatch(r"lawn-(panel|dock|compositor|settings|launcher)-r([1-9][0-9]*)", transition)
        prefix = "0.1.1" if match is not None and match[1] == "compositor" else "0.1.0"
        require(match is not None and transition not in result
                and upgrade["previous"]["version"].startswith(f"{prefix}.r{match[2]}."),
                "Retirement generation must bind its exact previous release")
        result[transition] = upgrade
    seen, digests = set(), set()
    for transition, upgrade in result.items():
        identity = (component_for(transition), upgrade["previous"]["version"])
        digest = upgrade["base_db_sha256"]
        require(identity not in seen and digest not in digests, "Duplicate retirement generation/base")
        seen.add(identity)
        digests.add(digest)
    return result


def active_upgrade():
    configured = upgrades()
    selected = PLAN.get("active_upgrade")
    if not configured:
        require(selected is None, "No configured active upgrade")
        return None
    if selected is None:
        # Legacy first Panel migration has no selector in its reviewed plan.
        require(set(configured) == {"lawn-panel"}, "Explicit active upgrade required")
        return "lawn-panel"
    require(selected in configured, "Unknown active upgrade")
    return selected


def upgrading_transition(digest):
    transition = active_upgrade()
    if transition and digest == upgrades()[transition]["base_db_sha256"]:
        return transition
    return None


def upgrading_component(digest):
    transition = upgrading_transition(digest)
    return component_for(transition) if transition else None


def adding_component(digest):
    match = []
    for name in ("lawn-settings", "lawn-launcher"):
        base = PLAN.get("initial_" + name.removeprefix("lawn-") + "_base")
        if base is not None:
            require(HEX.fullmatch(base) and name in LAWN, "Invalid initial package base")
            if digest == base:
                match.append(name)
    require(len(match) <= 1, "Cannot add more than one package in a transition")
    if match:
        require(upgrading_transition(digest) is None, "Cannot add and upgrade in one transition")
        return match[0]
    return None

def base_catalog(digest):
    """Only the active migration's exact current signed feed may use a
    previous version. Older historical bases can never be replayed.
    """
    transition = upgrading_transition(digest)
    adding = adding_component(digest)
    if adding:
        return {k:v for k,v in PACKAGES.items() if k != adding}
    return ({**PACKAGES, component_for(transition): upgrades()[transition]["previous"]}
            if transition else PACKAGES)


def validate_transition(transition):
    require(transition == active_upgrade() and transition is not None, "No approved active upgrade")
    name = component_for(transition)
    old, new = upgrades()[transition]["previous"], LAWN[name]
    retired_sources = {upgrade["previous"]["source"] for generation, upgrade in upgrades().items()
                       if component_for(generation) == name}
    require(re.fullmatch(r"[0-9a-f]{40}", new["source"]) and new["source"] not in retired_sources,
            "A distinct source commit must be pinned (no retired-source replay)")
    version_prefix = r"0\.1\.1" if name == "lawn-compositor" else r"0\.1\.0"
    require(re.fullmatch(version_prefix + r"\.r[1-9][0-9]*\.[0-9a-f]{12}-[1-9][0-9]*", new["version"])
            and new["version"].rsplit(".", 1)[-1].split("-")[0] == new["source"][:12],
            "Version must bind the approved source and monotone release sequence")
    require(command("docker", "run", "--rm", "--network", "none", "archlinux:base",
                    "vercmp", new["version"], old["version"]).strip() == "1",
            "Approved version must strictly exceed the previous version")
    # A source hash alone must never admit a generic/unqualified replacement.
    if name == "lawn-compositor":
        compositor_receipt(new)
    else:
        native_receipts(new, name)


def retired_key(transition):
    require(transition in upgrades(), "Unknown retired generation")
    return "retired_" + transition.removeprefix("lawn-").replace("-", "_")


def retired_record(transition):
    name = component_for(transition)
    upgrade = upgrades()[transition]
    old = upgrade["previous"]
    return {"version": old["version"], "source": old["source"],
            "filename": filename(name, {name: old}),
            "sha256": upgrade["archive_sha256"],
            "signature_sha256": upgrade["archive_signature_sha256"],
            "provenance_sha256": upgrade["base_provenance_sha256"],
            "provenance_signature_sha256": upgrade["base_provenance_signature_sha256"]}


def retired_prefix(transition):
    return Path("provenance-retired") / component_for(transition) / upgrades()[transition]["previous"]["version"]


def retired_names(catalog):
    # Every approved previous generation is retired except the one still
    # active in this exact pre-upgrade catalog. Never collapse by component.
    return tuple(transition for transition, upgrade in upgrades().items()
                 if catalog[component_for(transition)]["version"] != upgrade["previous"]["version"])


def retired_fields(catalog):
    return {retired_key(name): retired_record(name) for name in retired_names(catalog)}


def retired_paths(name):
    record, prefix = retired_record(name), retired_prefix(name)
    return (Path(record["filename"]), Path(record["filename"] + ".sig"),
            prefix / "lawn-provenance.json", prefix / "lawn-provenance.json.sig",
            *(prefix / file for file in sorted(archive_names(upgrades()[name]["previous"]))))


# Existing first-migration fixture uses these explicit Panel wrappers.
def validate_panel_transition():
    validate_transition("lawn-panel")


def retired_panel_record():
    return retired_record("lawn-panel")


def retired_panel_prefix():
    return retired_prefix("lawn-panel")


def copy(path, dest):
    require(path.is_file() and not path.is_symlink(), f"Non-regular input: {path}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(path, dest)


def command(*args):
    return subprocess.check_output(args, text=True)


def fetch(relative, target):
    require(not relative.startswith("/") and ".." not in relative.split("/"), "Unsafe URL")
    target.parent.mkdir(parents=True, exist_ok=True)
    # Fixed HTTPS authority; do not inherit a redirect to an unrelated host.
    req = urllib.request.Request(URL + relative, headers={"Cache-Control": "no-cache"})
    # GitHub Pages may transiently return 503 while a preceding deployment
    # propagates. Retry only transport failures, never signature or digest
    # failures. A partial download is not installed as the target.
    for attempt in range(5):
        temporary = None
        try:
            with urllib.request.urlopen(req, timeout=90) as response:
                require(response.geturl() == URL + relative, "Unexpected download redirect")
                count = 0
                with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as out:
                    temporary = Path(out.name)
                    while data := response.read(1024 * 1024):
                        count += len(data)
                        require(count <= LIMIT, "Download too large")
                        out.write(data)
                require(count > 0, f"Empty download: {relative}")
                # Preserve exclusive creation: never overwrite an existing input.
                os.link(temporary, target)
                return
        except urllib.error.HTTPError as error:
            if error.code not in {408, 429, 500, 502, 503, 504} or attempt == 4:
                raise
            print(f"Transient HTTP {error.code} downloading {relative}; retrying", flush=True)
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.IncompleteRead):
            if attempt == 4:
                raise
            print(f"Transient transport error downloading {relative}; retrying", flush=True)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        time.sleep(2 ** (attempt + 1))


def primary_fingerprints(key):
    with tempfile.TemporaryDirectory() as home:
        output = command("gpg", "--no-options", "--batch", "--homedir", home,
                         "--with-colons", "--show-keys", "--fingerprint", str(key))
    result = []
    primary = False
    for line in output.splitlines():
        fields = line.split(":")
        if fields[0] == "pub":
            primary = True
        elif fields[0] == "fpr" and primary:
            result.append(fields[9])
            primary = False
    return result


class Verifier:
    def __init__(self, key):
        check_sha(key, PLAN["key_sha256"])
        require(primary_fingerprints(key) == [PLAN["fingerprint"]], "Unexpected signing key")
        self.temp = tempfile.TemporaryDirectory()
        self.keyring = Path(self.temp.name) / "public.gpg"
        subprocess.run(["gpg", "--no-options", "--batch", "--homedir", self.temp.name,
                        "--dearmor", "--output", str(self.keyring), str(key)], check=True)

    def verify(self, path):
        require(path.is_file() and not path.is_symlink(), f"Missing signed file {path}")
        sig = Path(str(path) + ".sig")
        require(sig.is_file() and not sig.is_symlink(), f"Missing signature {sig}")
        if shutil.which("gpgv"):
            args = ["gpgv", "--homedir", self.temp.name, "--keyring", str(self.keyring)]
        else:
            # Local minimal-cloud verification only. Normal Actions uses gpgv.
            args = ["gpg", "--no-options", "--batch", "--homedir", self.temp.name,
                    "--no-default-keyring", "--keyring", str(self.keyring), "--verify"]
        subprocess.run([*args, str(sig), str(path)], check=True, stdout=subprocess.DEVNULL)

    def close(self):
        self.temp.cleanup()


def parse_desc(data):
    result = {}
    for block in data.decode("utf-8").strip().split("\n\n"):
        header, *values = block.splitlines()
        require(header.startswith("%") and header.endswith("%") and header not in result,
                "Malformed repo metadata")
        result[header] = values
    return result


def entries(path, is_files=False, catalog=None):
    """Read only metadata bytes, never extract attacker-controlled paths."""
    catalog = PACKAGES if catalog is None else catalog
    result = {}
    seen = set()
    with tarfile.open(path, "r:gz") as archive:
        for member in archive:
            normalized = member.name.rstrip("/")
            require(normalized not in seen and not normalized.startswith("/"), "Invalid DB path")
            seen.add(normalized)
            parts = normalized.split("/")
            require(len(parts) in (1, 2) and all(p not in ("", ".", "..") for p in parts),
                    "Invalid DB member")
            name = next((n for n in catalog if directory(n, catalog) == parts[0]), None)
            require(name is not None, f"Unexpected repo package directory {parts[0]}")
            if member.isdir():
                require(len(parts) == 1, "Unexpected DB directory")
                continue
            require(member.isfile() and len(parts) == 2 and member.size < 16 * 1024**2,
                    "Invalid DB entry")
            allowed = ("desc", "files") if is_files else ("desc", "depends")
            require(parts[1] in allowed, f"Unexpected DB member {parts[1]}")
            result.setdefault(name, {})[parts[1]] = archive.extractfile(member).read()
    for name, files in result.items():
        require("desc" in files and (not is_files or "files" in files), "Incomplete DB entry")
        desc = parse_desc(files["desc"])
        for k, v in {"%NAME%": actual_package_name(name, catalog[name]), "%VERSION%": catalog[name]["version"],
                     "%ARCH%": "x86_64", "%FILENAME%": filename(name, catalog)}.items():
            require(desc.get(k) == [v], f"Unexpected {k} for {name}")
        require(len(desc.get("%SHA256SUM%", [])) == 1 and
                HEX.fullmatch(desc["%SHA256SUM%"][0]), "Missing archive checksum")
    require("bundle-portal" in result, "Existing Bundle package absent")
    return result


def db_pair(repo, verifier, catalog=None):
    for name in ("medusium.db", "medusium.files"):
        verifier.verify(repo / name)
    db = entries(repo / "medusium.db", catalog=catalog)
    files = entries(repo / "medusium.files", True, catalog)
    require(db.keys() == files.keys(), "Database/file index mismatch")
    for name in db:
        require(db[name]["desc"] == files[name]["desc"], "Database/file metadata mismatch")
    return db, files


def verify_package(path, name, catalog=None):
    catalog = PACKAGES if catalog is None else catalog
    require(path.name == filename(name, catalog), "Unexpected package filename")
    info = command("tar", "--zstd", "-xOf", str(path), ".PKGINFO")
    for key, val in {"pkgname": actual_package_name(name, catalog[name]), "pkgver": catalog[name]["version"], "arch": "x86_64"}.items():
        require(re.findall(rf"^{key} = (.*)$", info, re.M) == [val], f"Unexpected {key} in {path}")
    listing = command("tar", "--zstd", "-tf", str(path)).splitlines()
    require(len(listing) == len(set(listing)), "Duplicate tar members")
    for item in listing:
        require(not item.startswith("/") and ".." not in item.split("/"), "Unsafe tar path")
    native = catalog[name].get("native")
    if native:
        import lawn_optional_app as optional_apps
        if name in optional_apps.NAMES:
            optional_apps.verify_package(path,info,name,catalog[name],verify_native_elf)
        elif name == 'lawn-calculator':
            import lawn_calculator
            lawn_calculator.verify_package(path,info,catalog[name],verify_native_elf)
        else:
            verify_native_shell(path, info, catalog[name], name)
    if "compositor" in catalog[name]:
        require(name == "lawn-compositor", "Unexpected compositor profile owner")
        verify_compositor_package(path, info, catalog[name])


PANEL_RUNTIME_DEPENDS = frozenset("glibc libgcc wayland libxkbcommon libxkbcommon-x11 libxcb libx11 "
    "fontconfig freetype2 libglvnd vulkan-icd-loader alsa-lib openssl glib2 icu systemd-libs dbus libpipewire".split())
PANEL_LOCALES = "ar cs de es fi fr hu id it ja ko ms nl pl pt_BR ru sv tr uk vi zh_CN zh_HK zh_TW".split()
PANEL_NOTICES = frozenset({"lawn-panel/LICENSE", "lawn-toolkit/LICENSE", "lawn-framework/LICENSE", "lawn-framework/LICENSES/Chromium-BSD-3-Clause.txt",
    "LICENSES/Cutefish-BSD-3-Clause.txt", "artwork/NOTICE.md", "artwork/LICENSE.cutefish",
    "artwork/LICENSE.paper-CC-BY-SA-4.0", "artwork/source-manifest.tsv", "gpui-fast-linux/LICENSE"})
PANEL_NOTICE_PREFIX = "usr/share/licenses/lawn-panel/"
PANEL_EXECUTABLE = "usr/bin/lawn-panel"
PANEL_NATIVE_RECEIPT = "usr/share/lawn-panel/native-deps.tsv"
PANEL_SOURCE_RECEIPT = "usr/share/lawn-panel/source-revisions.tsv"


DOCK_RUNTIME_DEPENDS = PANEL_RUNTIME_DEPENDS - {"libpipewire"}
DOCK_NOTICES = frozenset({"lawn-dock/LICENSE", "lawn-toolkit/LICENSE", "lawn-framework/LICENSE",
    "lawn-framework/LICENSES/Chromium-BSD-3-Clause.txt", "gpui-fast-linux/LICENSE",
    "LICENSES/Cutefish-compositor-BSD-3-Clause.txt", "LICENSES/Cutefish-BSD-3-Clause.txt",
    "LICENSES/Chromium-BSD.txt", "LICENSES/GPUI-Apache-2.0.txt",
    "artwork/README.md", "artwork/source-manifest.tsv"})


GPUI_BASE_NOTICE = "gpui-base/LICENSE-APACHE"
GPUI_BASE_SOURCE_NOTICE = "LICENSES/GPUI-Base-Apache-2.0.txt"
GPUI_BASE_NOTICE_SHA = "d1b0449e5478c574ba4f686c2656df7fe77d66821a61f8b6ed3378a58ed9a811"

SETTINGS_NOTICES = frozenset({"LICENSE", "lawn-toolkit/LICENSE", "lawn-framework/LICENSE",
    "lawn-framework/LICENSES/Chromium-BSD-3-Clause.txt", "gpui-fast/LICENSE", "gpui-fast-platform/LICENSE", "gpui-fast-linux/LICENSE"})
SETTINGS_DESKTOP = "usr/share/applications/ru.medusium.lawn.Settings.desktop"
LAUNCHER_SELECTION_NOTICE = "LICENSES/Lawn-Launcher-BSD-3-Clause.txt"
LAUNCHER_SELECTION_NOTICE_SHA = "1062ee6e15c8b21796e8e966d27579a017be4fd00c7c51c3f9dd1c1402af76ba"
LAUNCHER_NOTICES = frozenset({"LICENSE", "LICENSES/Medusa-MIT.txt", "LICENSES/GPUI-Apache-2.0.txt", "THIRD_PARTY_NOTICES.md", "lawn-toolkit/LICENSE", "gpui-fast/LICENSE", "gpui-fast-platform/LICENSE", "gpui-fast-linux/LICENSE"})
LAUNCHER_EXECUTABLES = frozenset({"usr/bin/lawn-launcher-classic", "usr/bin/lawn-launcher-fullscreen"})
LAUNCHER_FILES = frozenset({
    "usr/share/applications/ru.medusium.lawn.Launcher.Classic.desktop",
    "usr/share/applications/ru.medusium.lawn.Launcher.FullScreen.desktop",
    "usr/share/dbus-1/services/ru.medusium.lawn.Launcher.Classic.service",
    "usr/share/dbus-1/services/ru.medusium.lawn.Launcher.FullScreen.service",
    "usr/share/dbus-1/interfaces/ru.medusium.lawn.Launcher1.xml",
    "usr/share/icons/hicolor/scalable/apps/ru.medusium.lawn.Launcher.svg",
})

def native_policy(name):
    licenses = {"MIT", "BSD-3-Clause", "Apache-2.0"}
    if name == "lawn-settings":
        return PANEL_RUNTIME_DEPENDS, SETTINGS_NOTICES, licenses
    if name == "lawn-launcher":
        return DOCK_RUNTIME_DEPENDS, LAUNCHER_NOTICES, licenses
    if name == "lawn-panel":
        return PANEL_RUNTIME_DEPENDS, PANEL_NOTICES, licenses | {"CC-BY-SA-4.0"}
    if name == "lawn-dock":
        return DOCK_RUNTIME_DEPENDS, DOCK_NOTICES, licenses
    raise RuntimeError("Unexpected native receipt owner")


def native_receipts(meta, name):
    _, notices, _ = native_policy(name)
    native = meta.get("native", {})
    if name in {"lawn-dock", "lawn-settings"} and LAUNCHER_SELECTION_NOTICE in native.get("notices", {}):
        require(native["notices"][LAUNCHER_SELECTION_NOTICE] == LAUNCHER_SELECTION_NOTICE_SHA, "Wrong Launcher selection notice")
        notices = notices | {LAUNCHER_SELECTION_NOTICE}
    if name == "lawn-launcher":
        require(set(native) == {"cargo_lock_sha256", "files", "notices"} and HEX.fullmatch(native["cargo_lock_sha256"]), "Invalid Launcher receipt")
        require(set(native["files"]) == LAUNCHER_FILES and all(HEX.fullmatch(x) for x in native["files"].values()), "Incorrect Launcher provider files")
        require(native["notices"].get(GPUI_BASE_NOTICE) == GPUI_BASE_NOTICE_SHA, "Wrong Launcher gpui-base notice")
        require(set(native["notices"]) == notices | {GPUI_BASE_NOTICE} and all(HEX.fullmatch(x) for x in native["notices"].values()), "Incomplete Launcher notices")
        return {"usr/share/lawn-launcher/native-deps.tsv": (f"cargo-lock-sha256\t{native['cargo_lock_sha256']}\n").encode(),
                "usr/share/lawn-launcher/source-revisions.tsv": (f"lawn-launcher\t{meta['source']}\nlawn-toolkit\t{meta['toolkit']}\n").encode()}
    if name == "lawn-settings":
        require(set(native) == {"cargo_lock_sha256", "desktop_sha256", "notices"} and
                all(HEX.fullmatch(native[k]) for k in ("cargo_lock_sha256", "desktop_sha256")), "Invalid Settings receipt")
        if GPUI_BASE_NOTICE in native["notices"]:
            require(native["notices"][GPUI_BASE_NOTICE] == GPUI_BASE_NOTICE_SHA, "Wrong gpui-base notice")
            notices = notices | {GPUI_BASE_NOTICE}
        require(set(native["notices"]) == notices and all(HEX.fullmatch(v) for v in native["notices"].values()), "Incomplete Settings notices")
        return {"usr/share/lawn-settings/native-deps.tsv": (f"cargo-lock-sha256\t{native['cargo_lock_sha256']}\ndesktop-sha256\t{native['desktop_sha256']}\n").encode(),
                "usr/share/lawn-settings/source-revisions.tsv": (f"lawn-settings\t{meta['source']}\nlawn-toolkit\t{meta['toolkit']}\nlawn-framework\t{meta['framework']}\n").encode()}
    required = {"gpui_archive_sha256", "gpui_patch_sha256", "cargo_lock_sha256", "artwork_manifest_sha256"}
    require(set(native) == required | {"notices"} and all(HEX.fullmatch(native[k]) for k in required),
            f"Incomplete pinned native {name} metadata")
    # Keep historical signed payload envelopes exact; the sole recognized new
    # dependency notice must match the official locked gpui-base archive.
    if GPUI_BASE_NOTICE in native["notices"]:
        require(native["notices"][GPUI_BASE_NOTICE] == GPUI_BASE_NOTICE_SHA, "Wrong gpui-base notice")
        notices = notices | {GPUI_BASE_NOTICE}
    if GPUI_BASE_SOURCE_NOTICE in native["notices"]:
        require(name == "lawn-dock" and GPUI_BASE_NOTICE in native["notices"] and
                native["notices"][GPUI_BASE_SOURCE_NOTICE] == GPUI_BASE_NOTICE_SHA,
                "Wrong source-owned gpui-base notice")
        notices = notices | {GPUI_BASE_SOURCE_NOTICE}
    require(set(native["notices"]) == notices and all(HEX.fullmatch(v) for v in native["notices"].values())
            and native["notices"]["artwork/source-manifest.tsv"] == native["artwork_manifest_sha256"],
            f"Incomplete or inconsistent pinned {name} notice metadata")
    return {f"usr/share/{name}/native-deps.tsv": (f"gpui-fast-linux\t0.1.24\t{native['gpui_archive_sha256']}\n"
                f"gpui-patch-sha256\t{native['gpui_patch_sha256']}\n"
                f"cargo-lock-sha256\t{native['cargo_lock_sha256']}\n"
                f"artwork-manifest-sha256\t{native['artwork_manifest_sha256']}\n").encode(),
            f"usr/share/{name}/source-revisions.tsv": (f"{name}\t{meta['source']}\nlawn-toolkit\t{meta['toolkit']}\n"
                f"lawn-framework\t{meta['framework']}\n").encode()}


def native_payload_files(name, meta=None):
    _, notices, _ = native_policy(name)
    if meta is not None and GPUI_BASE_NOTICE in meta["native"]["notices"]:
        notices = notices | {GPUI_BASE_NOTICE}
    if meta is not None and GPUI_BASE_SOURCE_NOTICE in meta["native"]["notices"]:
        notices = notices | {GPUI_BASE_SOURCE_NOTICE}
    if meta is not None and LAUNCHER_SELECTION_NOTICE in meta["native"]["notices"]:
        notices = notices | {LAUNCHER_SELECTION_NOTICE}
    if name == "lawn-launcher":
        return {".PKGINFO", ".BUILDINFO", ".MTREE", "usr/share/lawn-launcher/native-deps.tsv", "usr/share/lawn-launcher/source-revisions.tsv"} | LAUNCHER_EXECUTABLES | LAUNCHER_FILES | {f"usr/share/licenses/{name}/" + n for n in notices}
    if name == "lawn-settings":
        return {".PKGINFO", ".BUILDINFO", ".MTREE", "usr/bin/lawn-settings", SETTINGS_DESKTOP,
                "usr/share/lawn-settings/native-deps.tsv", "usr/share/lawn-settings/source-revisions.tsv"} | {f"usr/share/licenses/{name}/" + n for n in notices}
    catalogs = {f"usr/share/{name}/locale/{lang}/LC_MESSAGES/cutefish-{domain}.mo"
                for lang in PANEL_LOCALES for domain in ("toolkit", "framework")}
    return ({".PKGINFO", ".BUILDINFO", ".MTREE", f"usr/bin/{name}", f"usr/share/{name}/native-deps.tsv",
             f"usr/share/{name}/source-revisions.tsv"}
            | catalogs | {f"usr/share/licenses/{name}/" + n for n in notices})


def panel_receipts(meta):
    return native_receipts(meta, "lawn-panel")


def panel_payload_files():
    return native_payload_files("lawn-panel")


def verify_native_elf(header, size, name):
    # Never execute/load an artifact on the signing worker. Independently
    # validate ELF64 x86-64 executable header and in-file program header table.
    require(len(header) == 64 and header[:7] == b"\x7fELF\x02\x01\x01", f"{name} binary is not ELF64 little endian")
    kind, machine, version, entry, phoff, _, _, ehsize, phentsize, phnum, *_ = struct.unpack("<HHIQQQIHHHHHH", header[16:])
    require(kind in (2, 3) and machine == 62 and version == 1 and entry != 0 and ehsize == 64
            and phentsize == 56 and phnum > 0 and phoff >= 64 and phoff + phentsize * phnum <= size,
            f"Invalid {name} x86-64 executable header")


def verify_native_shell(path, info, meta, component):
    depends, _, licenses = native_policy(component)
    def exact_fields(key, expected):
        actual = re.findall(rf"^{key} = (.*)$", info, re.M)
        require(len(actual) == len(expected) and set(actual) == expected, f"Unexpected {component} {key} metadata")
    exact_fields("depend", depends)
    exact_fields("license", licenses)
    for key in ("replaces", "conflict", "provides", "backup", "install"):
        require(not re.search(rf"^{key} =", info, re.M), f"Unexpected {component} {key} metadata")
    receipts = native_receipts(meta, component)
    regular = native_payload_files(component, meta)
    executables = LAUNCHER_EXECUTABLES if component == "lawn-launcher" else {f"usr/bin/{component}"}
    notice_prefix = f"usr/share/licenses/{component}/"
    directories = {str(parent) for file in regular for parent in Path(file).parents if str(parent) != "."}
    seen, files, total = set(), set(), 0
    # Stream exact payload paths/modes, receipts and notices; no symlinks,
    # special files, extraction, execution or re-use of any signing secret.
    with subprocess.Popen(["zstd", "-dc", "--", str(path)], stdout=subprocess.PIPE) as process:
        with tarfile.open(fileobj=process.stdout, mode="r|", ignore_zeros=True) as archive:
            for member in archive:
                name = member.name.rstrip("/")
                require(name not in seen and member.uid == member.gid == 0 and not member.pax_headers,
                        f"Duplicate, non-root-owned or extended {component} payload entry")
                seen.add(name)
                if member.isdir():
                    require(name in directories and member.mode == 0o755, f"Unexpected {component} directory or mode")
                    continue
                require(member.type in (tarfile.REGTYPE, tarfile.AREGTYPE) and name in regular,
                        f"Unexpected {component} file or non-regular payload entry: {name}")
                require(member.mode == (0o755 if name in executables else 0o644), f"Unexpected {component} file mode")
                total += member.size
                require(member.size > 0 and total < 256 * 1024**2, f"Empty or excessive {component} payload")
                files.add(name)
                if name in executables:
                    verify_native_elf(archive.extractfile(member).read(64), member.size, component)
                elif name in receipts:
                    expected = receipts[name]
                    require(member.size == len(expected) and archive.extractfile(member).read() == expected,
                            f"{component} compiled source/native receipt mismatch")
                elif component == "lawn-launcher" and name in LAUNCHER_FILES:
                    require(member.size < 1024**2 and hashlib.sha256(archive.extractfile(member).read()).hexdigest() == meta["native"]["files"][name], "Altered Launcher provider file")
                elif component == "lawn-settings" and name == SETTINGS_DESKTOP:
                    require(member.size < 65536 and hashlib.sha256(archive.extractfile(member).read()).hexdigest() == meta["native"]["desktop_sha256"], "Altered Settings desktop entry")
                elif name.startswith(notice_prefix):
                    require(member.size < 4 * 1024**2, f"Excessive {component} notice")
                    expected = meta["native"]["notices"][name.removeprefix(notice_prefix)]
                    require(hashlib.sha256(archive.extractfile(member).read()).hexdigest() == expected,
                            f"Altered {component} license or artwork notice")
        require(process.wait() == 0, f"Invalid {component} compressed payload")
    require(files == regular, f"Incomplete native {component} payload")


COMPOSITOR_RECEIPT_KEYS = frozenset({"recipe_sha256", "cargo_lock_sha256", "stage_script_sha256",
    "verify_stage_sha256", "reference_assets_sha256", "install_manifest_sha256",
    "layout_sha256", "fixed_payload_sha256"})
COMPOSITOR_SOURCE_FILES = {"recipe_sha256": "packaging/arch/PKGBUILD", "cargo_lock_sha256": "Cargo.lock",
    "stage_script_sha256": "packaging/stage-package.sh", "verify_stage_sha256": "packaging/verify-stage.sh",
    "reference_assets_sha256": "packaging/reference-assets.tsv", "install_manifest_sha256": "packaging/install-manifest.tsv"}
COMPOSITOR_VULKAN_PROFILE = "vulkan-compiled-gles-default"
COMPOSITOR_GLES_PROFILE = "gles-only"
COMPOSITOR_GLES_SOURCE_FILES = {
    "cargo_manifest_sha256": "Cargo.toml",
    "session_desktop_sha256": "packaging/lawn.desktop",
    "session_desktop_validator_sha256": "packaging/validate-session-desktop.sh",
    "renderer_profile_verifier_sha256": "packaging/verify-renderer-profile.py",
}
COMPOSITOR_GPL_PROFILE = "GPL-3.0-only"
COMPOSITOR_GPL_NOTICE_SHA = "3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986"
COMPOSITOR_CUTEFISH_NOTICE_SHA = "1062ee6e15c8b21796e8e966d27579a017be4fd00c7c51c3f9dd1c1402af76ba"


def compositor_license_profile(meta):
    # Missing field represents already-published legacy BSD/APSL packages.
    profile = meta.get("license_profile", "BSD-3-Clause")
    require(profile in {"BSD-3-Clause", COMPOSITOR_GPL_PROFILE}, "Unknown compositor license profile")
    return profile


def compositor_license_fields(meta):
    fields = {"BSD-3-Clause", "MIT",
              COMPOSITOR_GPL_PROFILE if compositor_license_profile(meta) == COMPOSITOR_GPL_PROFILE else "APSL-2.0"}
    return fields | ({"Apache-2.0"} if compositor_vulkan(meta) else set())


def verify_compositor_gpl_notices(hashes, meta):
    if compositor_license_profile(meta) != COMPOSITOR_GPL_PROFILE:
        return
    prefix = "usr/share/licenses/lawn-compositor/"
    require(hashes.get(prefix + "LICENSE") == COMPOSITOR_GPL_NOTICE_SHA
            and hashes.get(prefix + "LICENSE.cutefish") == COMPOSITOR_CUTEFISH_NOTICE_SHA
            and prefix + "LICENSE.apsl" not in hashes,
            "Missing GPL text/retained Cutefish notice or obsolete APSL material")

COMPOSITOR_VULKAN_SOURCE_FILES = {
    "cargo_manifest_sha256": "Cargo.toml",
    "vulkan_notices_script_sha256": "packaging/vulkan-notices.py",
    "renderer_profile_verifier_sha256": "packaging/verify-renderer-profile.py",
    "session_desktop_validator_sha256": "packaging/validate-session-desktop.sh",
    "session_desktop_sha256": "packaging/lawn.desktop",
    "vulkan_desktop_sha256": "packaging/lawn-vulkan.desktop",
    "gles_smoke_sha256": "ci/smoke-entry.py",
    "vulkan_entry_sha256": "ci/vulkan-entry.py",
    "vulkan_client_sha256": "ci/vulkan-shm-client.c",
    "vulkan_trace_sha256": "ci/vulkan-layer-trace.py",
    "vulkan_settings_sha256": "ci/vulkan-validation-settings.txt",
}
COMPOSITOR_VULKAN_ARCHIVES = {
    "ash_archive_sha256": "0bb44936d800fea8f016d7f2311c6a4f97aebd5dc86f09906139ec848cf3a46f",
    "scopeguard_archive_sha256": "94143f37725109f92c262ed2cf5e59bce7498c01bcc1502d7b9afe439a4e9f49",
}
COMPOSITOR_VULKAN_NOTICES = {
    "ash_mit_sha256": ("LICENSE.ash-MIT", "c733ccf8ab25df175a63d9d844677b98e3a5ab8f8de1c1616087e6868a7f948e"),
    "ash_apache_sha256": ("LICENSE.ash-APACHE", "0e8a410375e1ee5c75c6198b08b534fec6e5edef766cf971bab4a404542636ab"),
    "scopeguard_mit_sha256": ("LICENSE.scopeguard-MIT", "fb77f0a9c53e473abe5103c8632ef9f0f2874d4fb3f17cb2d8c661aab9cee9d7"),
    "scopeguard_apache_sha256": ("LICENSE.scopeguard-APACHE", "a60eea817514531668d7e00765731449fe14d059d3249e0bc93b36de45f759f2"),
}
COMPOSITOR_VULKAN_OPTDEPENDS = frozenset({
    "vulkan-icd-loader: opt-in Vulkan session loader",
    "vulkan-driver: compatible Vulkan ICD for your GPU",
})
COMPOSITOR_VULKAN_DESKTOP = "usr/share/wayland-sessions/lawn-vulkan.desktop"
COMPOSITOR_VULKAN_SMOKE = ("DEFAULT_GLES_WITH_BAD_ICD_PASS\n"
                           "PACKAGED_VULKAN_REAL_WAYLAND_SHM_PASS\n"
                           "VULKAN_PACKAGE_SMOKE_PASS profile=vulkan-compiled-gles-default\n")


def build_only(meta):
    return meta.get("source_checks") == {"source": meta.get("source"), "result": "not-run", "policy": "build-only"}


def compositor_vulkan(meta):
    return meta.get("compositor", {}).get("profile") == COMPOSITOR_VULKAN_PROFILE


def compositor_gles_only(meta):
    return meta.get("compositor", {}).get("profile") == COMPOSITOR_GLES_PROFILE


def compositor_source_files(meta):
    if compositor_gles_only(meta):
        return {**COMPOSITOR_SOURCE_FILES, **COMPOSITOR_GLES_SOURCE_FILES}
    return ({**COMPOSITOR_SOURCE_FILES, **COMPOSITOR_VULKAN_SOURCE_FILES}
            if compositor_vulkan(meta) else COMPOSITOR_SOURCE_FILES)


def compositor_graph_digest(metadata):
    packages = {package["id"]: package for package in metadata["packages"]}
    rows = sorted([packages[node["id"]]["name"], packages[node["id"]]["version"],
                   packages[node["id"]]["license"], sorted(node["features"])]
                  for node in metadata["resolve"]["nodes"])
    require(any(row in rows for row in (
        ["lawn-compositor", "0.1.0", "BSD-3-Clause", ["vulkan"]],
        ["lawn-compositor", "0.1.0", COMPOSITOR_GPL_PROFILE, ["vulkan"]],
    )), "Wrong compiled compositor feature graph")
    return hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()


COMPOSITOR_DEPENDS = frozenset("libdrm mesa libglvnd wayland libxkbcommon libinput seatd libxcb icu fontconfig freetype2 harfbuzz pam systemd-libs xorg-xwayland dbus noto-fonts noto-fonts-cjk noto-fonts-emoji".split())
COMPOSITOR_ELFS = frozenset({"usr/bin/lawn-compositor", "usr/bin/lawn-session",
    "usr/libexec/lawn-compositor/cutefish-auth-helper", "usr/lib/lawn-compositor/bin/cutefish-displayctl",
    "usr/lib/lawn-compositor/bin/cutefish-screenshot"})
COMPOSITOR_LINKS = {"usr/bin/lawn-displayctl": "../lib/lawn-compositor/bin/cutefish-displayctl",
    "usr/bin/lawn-screenshot": "../lib/lawn-compositor/bin/cutefish-screenshot",
    **{f"usr/share/lawn-compositor/shell/controlcenter/{tone}/network-wired-symbolic.svg":
       f"../../menubar/{tone}/network-wired-symbolic.svg" for tone in ("dark", "light")}}
COMPOSITOR_META = frozenset({".PKGINFO", ".BUILDINFO", ".MTREE"})
COMPOSITOR_FILE_SUMS = "usr/share/lawn-compositor/package-files.sha256"
COMPOSITOR_DESKTOPS = {"usr/share/lawn-compositor/applications/cutefish-overview.desktop":
    "dbus-send --session --type=method_call --dest=org.cutefish.Shortcuts1 /org/cutefish/Shortcuts1 org.cutefish.Shortcuts1.performAction string:toggle-overview",
    "usr/share/lawn-compositor/applications/cutefish-screenshot.desktop":
    "dbus-send --session --type=method_call --dest=org.cutefish.Screenshot /Screenshot org.cutefish.Screenshot.startCaptureMode"}
COMPOSITOR_CATALOGS = frozenset(f"usr/share/lawn-compositor/locale/{lang}/LC_MESSAGES/cutefish-compositor.mo" for lang in PANEL_LOCALES)


def compositor_receipt(meta):
    policy = meta.get("compositor", {})
    keys = COMPOSITOR_RECEIPT_KEYS
    if compositor_vulkan(meta):
        keys = keys | set(COMPOSITOR_VULKAN_SOURCE_FILES) | set(COMPOSITOR_VULKAN_ARCHIVES) | set(COMPOSITOR_VULKAN_NOTICES)
        if not build_only(meta):
            keys = keys | {"feature_graph_sha256"}
        require(set(policy) == keys | {"profile"}, "Incomplete explicit Vulkan compositor profile")
        for key, digest in COMPOSITOR_VULKAN_ARCHIVES.items():
            require(policy[key] == digest, "Wrong locked Vulkan crate identity")
        for key, (_, digest) in COMPOSITOR_VULKAN_NOTICES.items():
            require(policy[key] == digest, "Wrong locked Vulkan notice identity")
    elif compositor_gles_only(meta):
        keys = keys | set(COMPOSITOR_GLES_SOURCE_FILES)
        require(set(policy) == keys | {"profile"}, "Incomplete GLES-only compositor profile")
    else:
        require(set(policy) == keys, "Unexpected historical compositor profile")
    require(all(HEX.fullmatch(policy[key]) for key in keys),
            "Incomplete pinned compositor package qualification")
    require(re.fullmatch(r"[0-9a-f]{40}", meta["source"]) and re.fullmatch(r"[0-9a-f]{40}", meta["toolkit"]),
            "Incomplete compositor source identities")
    license_line = (f"license_profile\t{COMPOSITOR_GPL_PROFILE}\n"
                    if compositor_license_profile(meta) == COMPOSITOR_GPL_PROFILE else "")
    return (f"lawn-compositor\t{meta['source']}\nlawn-toolkit\t{meta['toolkit']}\n"
            + license_line + "".join(f"{key}\t{policy[key]}\n" for key in sorted(policy)))


def compositor_layout_digest(layout):
    return hashlib.sha256("".join(sorted(layout)).encode()).hexdigest()


def compositor_elfs(meta):
    if actual_package_name("lawn-compositor", meta) == "compositor":
        return (COMPOSITOR_ELFS - {"usr/bin/lawn-compositor"}) | {"usr/bin/compositor"}
    return COMPOSITOR_ELFS


def compositor_links(meta):
    if actual_package_name("lawn-compositor", meta) == "compositor":
        return {**COMPOSITOR_LINKS, "usr/bin/lawn-compositor": "compositor"}
    return COMPOSITOR_LINKS


def compositor_static_digest(hashes, meta=None):
    variable = COMPOSITOR_META | compositor_elfs(meta or {}) | COMPOSITOR_CATALOGS | set(COMPOSITOR_DESKTOPS) | {COMPOSITOR_FILE_SUMS}
    return compositor_layout_digest(f"{name}\t{digest}\n" for name, digest in hashes.items() if name not in variable)


def verify_compositor_pkginfo(info, meta):
    actual = actual_package_name("lawn-compositor", meta)
    def exact_fields(key, expected):
        actual = re.findall(rf"^{key} = (.*)$", info, re.M)
        require(len(actual) == len(expected) and set(actual) == expected, f"Unexpected compositor {key} metadata")
    exact_fields("pkgbase", {actual})
    exact_fields("depend", COMPOSITOR_DEPENDS)
    exact_fields("license", compositor_license_fields(meta))
    exact_fields("backup", {"etc/pam.d/lawn-auth"})
    exact_fields("makedepend", {"rustup", "git", "pkgconf", "gettext", "desktop-file-utils", "wayland-protocols", "python"})
    exact_fields("optdepend", {"cutefish-core: existing shared system appearance, AppRuntime, policy agent and recorder",
        "xdg-desktop-portal-cutefish: existing capture portal", "cutefish-icon-theme: original desktop icons",
        "cutefish-wallpapers: default wallpaper", "cutefish-qt-plugins: compatible Qt appearance",
        "cutefish-filemanager: external native desktop/file manager"} |
        (COMPOSITOR_VULKAN_OPTDEPENDS if compositor_vulkan(meta) else set()))
    exact_fields("xdata", {"pkgtype=pkg"})
    if actual == "compositor":
        exact_fields("provides", {"lawn-compositor=" + meta["version"].rsplit("-", 1)[0]})
        exact_fields("conflict", {"lawn-compositor"})
        exact_fields("replaces", {"lawn-compositor"})
        exact_fields("install", set())
    else:
        for key in ("replaces", "conflict", "provides", "install"):
            exact_fields(key, set())


def verify_compositor_package(path, info, meta):
    # Independent signing admission: exact profile and payload, never execute it.
    compositor_receipt(meta)
    verify_compositor_pkginfo(info, meta)
    verify_compositor_payload(path, meta)


def verify_compositor_payload(path, meta):
    # Payload ownership/layout only; caller must first validate its exact
    # package identity, recipe/source receipt, and package metadata.
    policy = meta["compositor"]
    expected_elfs, expected_links = compositor_elfs(meta), compositor_links(meta)
    layout, seen, hashes, links, elfs = [], set(), {}, {}, set()
    manifest = None
    total = 0
    with subprocess.Popen(["zstd", "-dc", "--", str(path)], stdout=subprocess.PIPE) as process:
        with tarfile.open(fileobj=process.stdout, mode="r|", ignore_zeros=True) as archive:
            for member in archive:
                name = member.name.rstrip("/")
                require(re.fullmatch(r"[A-Za-z0-9._/+@-]+", name) and not name.startswith("/")
                        and all(part not in ("", ".", "..") for part in name.split("/"))
                        and name not in seen and member.uid == member.gid == 0 and not member.pax_headers,
                        "Unsafe, duplicate or non-root-owned compositor payload")
                seen.add(name)
                kind = "d" if member.isdir() else "l" if member.issym() else "f"
                target = member.linkname if kind == "l" else ""
                layout.append(f"{name}\t{kind}\t{member.mode:04o}\t{target}\n")
                if kind == "d":
                    require(member.mode == 0o755, "Unexpected compositor directory mode")
                    continue
                if kind == "l":
                    require(expected_links.get(name) == target and member.mode == 0o777, "Unexpected compositor symlink")
                    links[name] = target
                    continue
                require(member.type in (tarfile.REGTYPE, tarfile.AREGTYPE), "Unexpected compositor special payload")
                require(member.mode == (0o755 if name in expected_elfs else 0o644), "Unexpected compositor file mode")
                total += member.size
                require(member.size > 0 and total <= 256 * 1024**2, "Empty or excessive compositor payload")
                stream = archive.extractfile(member)
                hasher = hashlib.sha256()
                if name in expected_elfs:
                    header = stream.read(64)
                    verify_native_elf(header, member.size, name)
                    hasher.update(header)
                    elfs.add(name)
                elif name in COMPOSITOR_DESKTOPS:
                    require(member.size < 1024**2, "Excessive desktop entry")
                    body = stream.read()
                    hasher.update(body)
                    # Localized text is generated by msgfmt; the command and
                    # role cannot be replaced by the generated payload.
                    from configparser import ConfigParser
                    desktop = ConfigParser(interpolation=None, strict=True)
                    desktop.optionxform = str
                    desktop.read_string(body.decode("utf-8"))
                    require(not desktop.defaults() and desktop.sections() == ["Desktop Entry"], "Unexpected desktop sections")
                    entry = desktop["Desktop Entry"]
                    require(entry.get("Type") == "Application" and entry.get("Exec") == COMPOSITOR_DESKTOPS[name]
                            and entry.get("OnlyShowIn") == "Cutefish;" and entry.get("Terminal") == "false"
                            and entry.get("StartupNotify") == "false" and entry.get("Categories") == "Utility;"
                            and entry.get("Icon") == ("cutefish-overview" if name.endswith("overview.desktop") else "accessories-screenshot")
                            and all(re.fullmatch(r"(?:Name|Comment|Keywords)(?:\[[^\]\r\n]+\])?|Type|Icon|Exec|Terminal|StartupNotify|Categories|OnlyShowIn", key)
                                    for key in entry), "Unexpected private desktop action")
                elif name == COMPOSITOR_FILE_SUMS:
                    require(member.size < 1024**2, "Excessive compositor stage manifest")
                    body = stream.read()
                    hasher.update(body)
                    manifest = {}
                    for line in body.decode("utf-8").splitlines():
                        match = re.fullmatch(r"([0-9a-f]{64})  \./(.+)", line)
                        require(match is not None and match[2] not in manifest, "Malformed compositor stage manifest")
                        manifest[match[2]] = match[1]
                while data := stream.read(1024 * 1024):
                    hasher.update(data)
                hashes[name] = hasher.hexdigest()
        require(process.wait() == 0, "Invalid compositor compressed payload")
    require(elfs == expected_elfs and links == expected_links and COMPOSITOR_META <= hashes.keys()
            and COMPOSITOR_CATALOGS <= hashes.keys() and set(COMPOSITOR_DESKTOPS) <= hashes.keys()
            and {"etc/pam.d/lawn-auth", "usr/share/wayland-sessions/lawn.desktop"} <= hashes.keys(),
            "Missing mandatory compositor binaries/metadata/catalogues")
    # The new native profile pins both actual session entries and every
    # optional notice in addition to aggregate static source/layout hashes.
    # Old signed compositor metadata retains its original strict envelope.
    if compositor_vulkan(meta):
        require(hashes.get("usr/share/wayland-sessions/lawn.desktop") == policy["session_desktop_sha256"]
                and hashes.get(COMPOSITOR_VULKAN_DESKTOP) == policy["vulkan_desktop_sha256"],
                "Wrong compiled Vulkan/GLES session desktop entries")
        for key, (name, _) in COMPOSITOR_VULKAN_NOTICES.items():
            require(hashes.get("usr/share/licenses/lawn-compositor/" + name) == policy[key],
                    "Wrong native Vulkan notice bytes")
    else:
        require(COMPOSITOR_VULKAN_DESKTOP not in hashes, "Unexpected Vulkan session in GLES profile")
        if compositor_gles_only(meta):
            require(hashes.get("usr/share/wayland-sessions/lawn.desktop") == policy["session_desktop_sha256"],
                    "Wrong GLES session entry")
            for _, (name, _) in COMPOSITOR_VULKAN_NOTICES.items():
                require("usr/share/licenses/lawn-compositor/" + name not in hashes,
                        "Obsolete Vulkan notice in GLES-only payload")
    verify_compositor_gpl_notices(hashes, meta)
    require(compositor_layout_digest(layout) == policy["layout_sha256"], "Unexpected compositor package layout")
    require(compositor_static_digest(hashes, meta) == policy["fixed_payload_sha256"], "Altered fixed compositor assets/notices/PAM/desktop")
    require(manifest == {name: digest for name, digest in hashes.items()
                        if name not in COMPOSITOR_META and name != COMPOSITOR_FILE_SUMS},
            "Incomplete or altered compositor stage manifest")


def verify_repo_packages(repo, db, verifier, catalog=None):
    for name, metadata in db.items():
        pkg = repo / filename(name, catalog)
        digest = parse_desc(metadata["desc"])["%SHA256SUM%"][0]
        check_sha(pkg, digest)
        verifier.verify(pkg)
        verify_package(pkg, name, catalog)
        if name == "bundle-portal":
            check_sha(pkg, PLAN["bundle"]["sha256"])
            check_sha(Path(str(pkg) + ".sig"), PLAN["bundle"]["signature_sha256"])


def archive_names(meta):
    integrated = {"build-head.txt"} if meta.get("integrated") else set()
    if "framework" in meta or "native" in meta:
        return {"SRCINFO", "SHA256SUMS", "source-revisions.tsv", "shared-libraries.txt",
                "QUALIFICATION.txt", "build-packages.txt"} | integrated
    return ({"SRCINFO", "SHA256SUMS", "lawn-compositor-source.txt", "lawn-toolkit-source.txt",
             "QUALIFICATION.txt", "build-packages.txt", "rust-version.txt"}
            | ({"compositor-build-receipt.tsv"} if "compositor" in meta else set())
            | ({"vulkan-package-smoke.txt"} if compositor_vulkan(meta) and not build_only(meta) else set()) | integrated)


def package_sums(repo, db, catalog=None):
    expected = {filename(name, catalog): parse_desc(meta["desc"])["%SHA256SUM%"][0]
                for name, meta in db.items()}
    actual = {}
    for line in (repo / "SHA256SUMS").read_text().splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  (?:\./)?([^/]+)", line)
        require(match is not None and match[2] not in actual, "Unexpected SHA256SUMS")
        actual[match[2]] = match[1]
    require(actual == expected, "Archive checksums differ from signed database")


def verify_prior_provenance(repo, db, verifier, obtain=None, catalog=None):
    catalog = PACKAGES if catalog is None else catalog
    names = set(db) - {"bundle-portal"}
    if not names:
        require(not (repo / "lawn-provenance.json").exists(), "Unexpected Lawn provenance")
        return {}
    if obtain:
        for f in ("lawn-provenance.json", "lawn-provenance.json.sig"):
            obtain(f)
    verifier.verify(repo / "lawn-provenance.json")
    previous = json.loads((repo / "lawn-provenance.json").read_text())
    require(previous.get("qualification") == "experimental" and set(previous["packages"]) == names,
            "Prior Lawn provenance does not match signed feed")
    for name, info in previous["packages"].items():
        require(info["sha256"] == parse_desc(db[name]["desc"])["%SHA256SUM%"][0],
                "Prior artifact provenance does not match signed DB")
        require(info["source"] == catalog[name]["source"] and info["toolkit"] == catalog[name]["toolkit"]
                and info.get("framework") == catalog[name].get("framework")
                and info.get("native") == catalog[name].get("native")
                and info.get("compositor") == catalog[name].get("compositor")
                and info["filename"] == filename(name, catalog)
                and actual_package_name(name, info) == actual_package_name(name, catalog[name]), "Unexpected prior source")
        require(set(info["evidence"]) == archive_names(catalog[name]), "Unexpected provenance files")
        for file, digest in info["evidence"].items():
            rel = f"provenance/{name}/{file}"
            if obtain:
                obtain(rel)
            check_sha(repo / rel, digest)
    expected_retired = retired_fields(catalog)
    found_retired = {key: value for key, value in previous.items() if key.startswith("retired_")}
    require(found_retired == expected_retired, "Missing, changed or unexpected retired history")
    for name in retired_names(catalog):
        verify_retired_component(name, repo, verifier, obtain)
    return previous["packages"]


def verify_retired_component(transition, repo, verifier, obtain=None):
    """The original archive URL, signature, signed prior manifest and evidence
    remain immutable. A later component update may not replace this history.
    """
    name = component_for(transition)
    previous = upgrades()[transition]["previous"]
    record, prefix = retired_record(transition), retired_prefix(transition)
    archive = repo / record["filename"]
    manifest = repo / prefix / "lawn-provenance.json"
    if obtain:
        for rel in retired_paths(transition):
            obtain(rel.as_posix())
    check_sha(archive, record["sha256"])
    check_sha(Path(str(archive) + ".sig"), record["signature_sha256"])
    verifier.verify(archive)
    verify_package(archive, name, {name: previous})
    check_sha(manifest, record["provenance_sha256"])
    check_sha(Path(str(manifest) + ".sig"), record["provenance_signature_sha256"])
    verifier.verify(manifest)
    info = json.loads(manifest.read_text())["packages"][name]
    require(info["source"] == record["source"] and info["filename"] == record["filename"]
            and info["sha256"] == record["sha256"] and info["toolkit"] == previous["toolkit"]
            and info.get("framework") == previous.get("framework")
            and info.get("native") == previous.get("native")
            and info.get("compositor") == previous.get("compositor"), "Retired provenance mismatch")
    require(set(info["evidence"]) == archive_names(previous), "Unexpected retired evidence files")
    for file, digest in info["evidence"].items():
        check_sha(repo / prefix / file, digest)


def verify_base(base, digest, obtain=None):
    repo = base / "x86_64"
    check_sha(base / "install.sh", PLAN["installer_sha256"])
    check_sha(repo / "medusium.db", digest)
    exact_text(repo / "bundle-source.txt", PLAN["bundle"]["source"] + "\n")
    catalog = base_catalog(digest)
    upgrading = upgrading_transition(digest)
    if upgrading:
        validate_transition(upgrading)
        check_sha(repo / "medusium.files", upgrades()[upgrading]["base_files_sha256"])
    verifier = Verifier(base / "medusium-key.asc")
    try:
        db, files = db_pair(repo, verifier, catalog)
        if upgrades() or PLAN.get("initial_settings_base") or PLAN.get("initial_launcher_base"):
            require(set(db) == set(catalog), "An upgrade must retain the complete signed feed")
        if obtain:
            for name in db:
                obtain(filename(name, catalog))
                obtain(filename(name, catalog) + ".sig")
        verify_repo_packages(repo, db, verifier, catalog)
        package_sums(repo, db, catalog)
        prior = verify_prior_provenance(repo, db, verifier, obtain, catalog)
        if upgrading:
            record = retired_record(upgrading)
            check_sha(repo / "lawn-provenance.json", record["provenance_sha256"])
            check_sha(repo / "lawn-provenance.json.sig", record["provenance_signature_sha256"])
            check_sha(repo / record["filename"], record["sha256"])
            check_sha(repo / (record["filename"] + ".sig"), record["signature_sha256"])
        return db, files, prior
    finally:
        verifier.close()


def run_info(name, run_id, current_head=None):
    require(re.fullmatch(r"[1-9][0-9]{0,19}", run_id), "Invalid Actions run ID")
    meta = LAWN[name]
    run = json.loads(command("gh", "api", f"repos/{REPO}/actions/runs/{run_id}"))
    require(run["id"] == int(run_id) and run["head_repository"]["full_name"] == REPO
            and run["head_branch"] == "main" and run["head_sha"] == (current_head or meta["build_head"])
            and run["path"] == meta["workflow"] and run["event"] in ("push", "workflow_dispatch")
            and run["status"] == "completed" and run["conclusion"] in (("success",) if current_head else ("success", "failure")),
            f"Run {run_id} is not an approved completed build")
    jobs = json.loads(command("gh", "api", f"repos/{REPO}/actions/runs/{run_id}/jobs?per_page=100"))["jobs"]
    matches = [j for j in jobs if j["name"] == meta["job"]]
    require(len(matches) == 1 and matches[0]["conclusion"] == "success",
            f"Approved build job failed/missing for {name}")
    require(all(step["conclusion"] in ("success", "skipped") for step in matches[0]["steps"])
            and any("upload-artifact" in step["name"] and step["conclusion"] == "success"
                    for step in matches[0]["steps"]), "Artifact build/upload not successful")
    artifacts = json.loads(command("gh", "api",
                         f"repos/{REPO}/actions/runs/{run_id}/artifacts?per_page=100"))["artifacts"]
    artifacts = [a for a in artifacts if a["name"] == meta["artifact"]
                 and not a["expired"] and a["size_in_bytes"] > 0]
    require(len(artifacts) == 1, f"Missing/expired/ambiguous artifact {name}")
    digest = artifacts[0].get("digest", "")
    require(re.fullmatch(r"sha256:[0-9a-f]{64}", digest), "Missing immutable GitHub artifact digest")
    return {"run_id": int(run_id), "job_id": matches[0]["id"],
            "artifact_id": artifacts[0]["id"], "build_head": run["head_sha"],
            "artifact": meta["artifact"], "artifact_digest": digest}


def integrated_info(name, artifact_id, artifact_digest, head):
    # Build and admission run in the same trusted main workflow. A successful
    # build job is a dependency of the separate signing job. The artifact
    # identity comes from the upload step, and the API/contents are rechecked.
    run_id = os.environ["GITHUB_RUN_ID"]
    require(re.fullmatch(r"[1-9][0-9]{0,19}", run_id) and re.fullmatch(r"[1-9][0-9]{0,19}", artifact_id), "Invalid integrated run/artifact")
    require(re.fullmatch(r"sha256:[0-9a-f]{64}", artifact_digest), "Invalid integrated digest")
    meta = LAWN[name]
    require(meta.get("integrated") and meta["workflow"] == ".github/workflows/build-packages.yml" and
            head == os.environ["MEDUSIUM_PLAN_HEAD"] == github_main(), "Invalid integrated main plan")
    run = json.loads(command("gh","api",f"repos/{REPO}/actions/runs/{run_id}"))
    require(run["id"] == int(run_id) and run["head_repository"]["full_name"] == REPO
            and run["head_branch"] == "main" and run["head_sha"] == os.environ["GITHUB_SHA"]
            and run["path"] == meta["workflow"] and run["event"] in ("push","workflow_dispatch","schedule"),
            "Unexpected integrated workflow identity")
    jobs = json.loads(command("gh","api",f"repos/{REPO}/actions/runs/{run_id}/jobs?per_page=100"))["jobs"]
    matches = [j for j in jobs if j["name"] == meta["job"] and j["status"] in ("in_progress","completed")]
    require(len(matches)==1,"Missing integrated build job")
    artifacts = json.loads(command("gh","api",f"repos/{REPO}/actions/runs/{run_id}/artifacts?per_page=100"))["artifacts"]
    found = [a for a in artifacts if a["id"] == int(artifact_id) and a["name"] == meta["artifact"] and a.get("digest") == artifact_digest
             and not a["expired"] and a["size_in_bytes"] > 0]
    require(len(found)==1,"Unexpected integrated artifact")
    return {"run_id":int(run_id),"job_id":matches[0]["id"],"artifact_id":int(artifact_id),"build_head":head,
            "artifact":meta["artifact"],"artifact_digest":artifact_digest}


def download_artifact(info, name, folder):
    # Fetch immutable ZIP by artifact ID, compare GitHub's digest, and extract
    # only the exact flat allowlist rather than arbitrary ZIP paths.
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "artifact.zip"
        with archive.open("wb") as f:
            subprocess.run(["gh", "api", f"repos/{REPO}/actions/artifacts/{info['artifact_id']}/zip"],
                           stdout=f, check=True)
        check_sha(archive, info["artifact_digest"].removeprefix("sha256:"))
        expected = archive_names(LAWN[name]) | {filename(name)}
        with zipfile.ZipFile(archive) as z:
            entries = z.infolist()
            require(len(entries) == len(expected) and {e.filename for e in entries} == expected,
                    "Unexpected artifact ZIP members")
            for e in entries:
                require(not e.is_dir() and e.file_size <= LIMIT, "Unsafe artifact member")
                with z.open(e) as source, (folder / e.filename).open("xb") as out:
                    shutil.copyfileobj(source, out)


def validate_artifact(folder, name, info, current_head=None):
    meta = LAWN[name]
    evidence = archive_names(meta)
    actual = list(folder.iterdir())
    require(all(f.is_file() and not f.is_symlink() for f in actual)
            and {f.name for f in actual} == evidence | {filename(name)}, f"Unexpected artifact files for {name}")
    pkg = folder / filename(name)
    digest = sha(pkg)
    sums = (folder / "SHA256SUMS").read_text().splitlines()
    require(sums in ([f"{digest}  ./{pkg.name}"], [f"{digest}  {pkg.name}"]), "Artifact checksum mismatch")
    verify_package(pkg, name)
    require("UNSIGNED" in (folder / "QUALIFICATION.txt").read_text(), "Missing preview qualification")
    if "framework" in meta or "native" in meta:
        tsv = f"{name}\t{meta['source']}\nlawn-toolkit\t{meta['toolkit']}\n"
        if "framework" in meta:
            tsv += f"lawn-framework\t{meta['framework']}\n"
        exact_text(folder / "source-revisions.tsv", tsv)
        content = command("tar", "--zstd", "-xOf", str(pkg), f"usr/share/{name}/source-revisions.tsv")
        require(content == tsv, "Package embedded source pin mismatch")
    else:
        exact_text(folder / "lawn-compositor-source.txt", meta["source"] + "\n")
        exact_text(folder / "lawn-toolkit-source.txt", meta["toolkit"] + "\n")
        require((folder / "rust-version.txt").read_text().startswith("rustc 1.101.0 "), "Unexpected Rust")
        if "compositor" in meta:
            exact_text(folder / "compositor-build-receipt.tsv", compositor_receipt(meta))
            if compositor_vulkan(meta) and not build_only(meta):
                exact_text(folder / "vulkan-package-smoke.txt", COMPOSITOR_VULKAN_SMOKE)
    if meta.get("integrated"):
        exact_text(folder / "build-head.txt", info["build_head"] + "\n")
    if "source_checks" in meta:
        expected = "SOURCE_QUALIFICATION " + json.dumps(meta["source_checks"], sort_keys=True)
        require(expected in (folder / "QUALIFICATION.txt").read_text().splitlines(),
                "Exact source qualification evidence absent")
    require(info["build_head"] == (current_head or meta["build_head"]) and info["artifact"] == meta["artifact"],
            "Wrong build identity")
    return {**info, "source": meta["source"], "toolkit": meta["toolkit"],
            **({"framework": meta["framework"]} if "framework" in meta else {}),
            **({"native": meta["native"]} if "native" in meta else {}),
            **({"compositor": meta["compositor"]} if "compositor" in meta else {}),
            "filename": filename(name), "sha256": digest,
            "evidence": {f: sha(folder / f) for f in sorted(evidence)}}


def github_main():
    return json.loads(command("gh", "api", f"repos/{REPO}/git/ref/heads/main"))["object"]["sha"]


def automatic_selection(run_id, event_head, publisher_head):
    """workflow_run is privileged; independently verify the actual triggering
    run, not file names supplied by untrusted PRs or external repositories.
    Stale successful main builds deliberately cannot publish automatically.
    """
    require(re.fullmatch(r"[1-9][0-9]{0,19}", run_id), "Invalid triggering run")
    require(re.fullmatch(r"[0-9a-f]{40}", event_head), "Invalid triggering SHA")
    run = json.loads(command("gh", "api", f"repos/{REPO}/actions/runs/{run_id}"))
    require(run["id"] == int(run_id) and run["head_repository"]["full_name"] == REPO
            and run["head_branch"] == "main" and run["head_sha"] == event_head
            and run["event"] in ("push", "workflow_dispatch")
            and run["status"] == "completed" and run["conclusion"] == "success",
            "Untrusted automatic promotion event")
    requested = {name: run_id for name, meta in LAWN.items() if meta["workflow"] == run["path"]}
    require(requested, "Triggering workflow is not an approved package builder")
    if event_head != publisher_head or event_head != github_main():
        print("Skip automatic promotion of stale main build:", event_head)
        return {}
    return requested


def emit_admission(promote, digest="", auto_head=""):
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a") as f:
            print(f"promote={'true' if promote else 'false'}", file=f)
            print(f"base_db_sha256={digest}", file=f)
            print(f"automatic_head={auto_head}", file=f)


def prepare(args):
    requested = {name: getattr(args, name.removeprefix("lawn-") + "_run_id") for name in LAWN}
    requested = {n: v for n, v in requested.items() if v}
    auto_head = ""
    integrated = getattr(args,"integrated_component","")
    if integrated:
        require(integrated in LAWN and not requested and not args.automatic_run_id and not args.base_db_sha256,
                "Unexpected integrated package selection")
        auto_head=os.environ["MEDUSIUM_PLAN_HEAD"]
        requested={integrated:os.environ["GITHUB_RUN_ID"]}
    elif args.automatic_run_id:
        require(not requested and not args.base_db_sha256, "Cannot combine manual and automatic inputs")
        auto_head = args.automatic_head
        requested = automatic_selection(args.automatic_run_id, auto_head, os.environ["GITHUB_SHA"])
        if not requested:
            emit_admission(False)
            return
    else:
        require(not args.automatic_head and HEX.fullmatch(args.base_db_sha256),
                "Expected exact current signed database SHA256")
    require(requested, "Select at least one approved successful Lawn component run")
    root = Path(args.input)
    root.mkdir()
    base = root / "base"
    repo = base / "x86_64"
    for f in ("revision", "medusium-key.asc", "install.sh"):
        fetch(f, base / f)
    for f in ("medusium.db", "medusium.db.sig", "medusium.files", "medusium.files.sig",
              "bundle-source.txt", "build-packages.txt", "SHA256SUMS"):
        fetch("x86_64/" + f, repo / f)
    digest = sha(repo / "medusium.db") if auto_head else args.base_db_sha256
    db, _, prior = verify_base(base, digest,
                               lambda f: fetch("x86_64/" + f, repo / f))
    selected = {}
    for name, run_id in requested.items():
        if name in db and name != upgrading_component(digest):
            require(auto_head, f"{name} already in signed feed; never replace a published archive")
            print("Skip already published verified package:", filename(name))
            continue
        info = integrated_info(name,args.integrated_artifact_id,args.integrated_artifact_digest,auto_head) if integrated else run_info(name, run_id, auto_head or None)
        folder = root / "incoming" / name
        folder.mkdir(parents=True)
        download_artifact(info, name, folder)
        selected[name] = validate_artifact(folder, name, info, auto_head or None)
    if not selected:
        emit_admission(False)
        print("All requested versions already published; no signing or deployment.")
        return
    if auto_head and github_main() != auto_head:
        emit_admission(False)
        print("Main moved while preparing; skip stale automatic promotion.")
        return
    (root / "selection.json").write_text(json.dumps({"base_db_sha256": digest,
        "automatic_head": auto_head, "selected": selected}, indent=2, sort_keys=True) + "\n")
    emit_admission(True, digest, auto_head)
    print("Admitted: " + ", ".join(selected) + "; preserving " + ", ".join(db))

def prepared(root):
    selection = json.loads((root / "selection.json").read_text())
    base = root / "base"
    old, oldfiles, prior = verify_base(base, selection["base_db_sha256"])
    new = selection["selected"]
    auto_head = selection.get("automatic_head", "")
    if auto_head:
        require(re.fullmatch(r"[0-9a-f]{40}", auto_head)
                and auto_head == os.environ.get("MEDUSIUM_PLAN_HEAD",os.environ["GITHUB_SHA"]),
                "Prepared automatic admission does not match publisher revision")
    overlap = set(new) & set(old)
    require(new and set(new) <= set(LAWN), "Unsafe package selection")
    upgrading = upgrading_component(selection["base_db_sha256"])
    if upgrading:
        require(set(new) == overlap == {upgrading}, "Only the exact active upgrade is admitted")
    else:
        require(not overlap, "Unsafe package replacement or replay")
        adding = adding_component(selection["base_db_sha256"])
        if adding:
            require(set(new) == {adding}, "Only the exact initial package addition is admitted")
    require({p.name for p in (root / "incoming").iterdir()} == set(new), "Unexpected candidate set")
    for name, info in new.items():
        fields = ("run_id", "job_id", "artifact_id", "build_head", "artifact", "artifact_digest")
        require(validate_artifact(root / "incoming" / name, name, {f: info[f] for f in fields}, auto_head or None) == info,
                "Prepared artifact changed")
    return selection, old, oldfiles, prior


def stage(args):
    root, site = Path(args.input), Path(args.site)
    selection, old, _, prior = prepared(root)
    site.mkdir()
    repo = site / "x86_64"
    base = root / "base"
    existing = base / "x86_64"
    for f in ("medusium-key.asc", "install.sh"):
        copy(base / f, site / f)
        check_sha(HERE.parent / ("install.sh" if f == "install.sh" else "ci/medusium-key.asc"), sha(base/f))
    copy(HERE / "index.html", site / "index.html")
    for f in ("bundle-source.txt", "build-packages.txt"):
        copy(existing / f, repo / f)
    for f in ("medusium.db", "medusium.files"):
        copy(existing / f, repo / (f + ".tar.gz"))
    catalog = base_catalog(selection["base_db_sha256"])
    upgrading = upgrading_component(selection["base_db_sha256"])
    transition = upgrading_transition(selection["base_db_sha256"])
    # The old active archive is copied below. Earlier retired generations
    # are not in the active DB; preserve their verified bytes explicitly.
    for name in retired_names(catalog):
        for relative in retired_paths(name):
            copy(existing / relative, repo / relative)
    for name in old:
        for f in (filename(name, catalog), filename(name, catalog) + ".sig"):
            copy(existing / f, repo / f)
    for name, info in prior.items():
        for file in info["evidence"]:
            rel = Path("provenance") / name / file
            dest = retired_prefix(transition) / file if name == upgrading else rel
            copy(existing / rel, repo / dest)
    if upgrading:
        for file in ("lawn-provenance.json", "lawn-provenance.json.sig"):
            copy(existing / file, repo / retired_prefix(transition) / file)
    for name, info in selection["selected"].items():
        source = root / "incoming" / name
        copy(source / filename(name), repo / filename(name))
        for file in info["evidence"]:
            copy(source / file, repo / "provenance" / name / file)
    all_info = {**prior, **selection["selected"]}
    manifest = {"qualification": "experimental", "packages": all_info}
    manifest.update(retired_fields(PACKAGES))
    (repo / "lawn-provenance.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    (site / "revision").write_text(os.environ.get("MEDUSIUM_PLAN_HEAD",os.environ["GITHUB_SHA"]) + "\n")
    # The actual new database is built by repo-add only after package signatures.
    (repo / "SHA256SUMS").write_text("".join(f"{sha(repo/filename(name))}  {filename(name)}\n"
                                             for name in sorted(set(old) | set(selection["selected"]))))


def verify_final(args):
    root, site = Path(args.input), Path(args.site)
    selection, old, oldfiles, prior = prepared(root)
    repo = site / "x86_64"
    check_sha(site / "install.sh", PLAN["installer_sha256"])
    verifier = Verifier(site / "medusium-key.asc")
    try:
        db, files = db_pair(repo, verifier)
        require(set(db) == set(old) | set(selection["selected"]), "Final feed lost or added an unexpected package")
        catalog = base_catalog(selection["base_db_sha256"])
        upgrading = upgrading_component(selection["base_db_sha256"])
        for name in old:
            if name != upgrading:
                require(old[name] == db[name] and oldfiles[name] == files[name], "Existing database entry changed")
            # Preserve every original archive and detached signature, including
            # the just-retired archive no longer indexed by pacman.
            for f in (filename(name, catalog), filename(name, catalog) + ".sig"):
                check_sha(repo / f, sha(root / "base" / "x86_64" / f))
        for name in retired_names(catalog):
            for relative in retired_paths(name):
                check_sha(repo / relative, sha(root / "base" / "x86_64" / relative))
        for name, info in selection["selected"].items():
            require(parse_desc(db[name]["desc"])["%SHA256SUM%"] == [info["sha256"]],
                    "Admission checksum changed")
        verify_repo_packages(repo, db, verifier)
        package_sums(repo, db)
        provenance = verify_prior_provenance(repo, db, verifier)
        require(provenance == {**prior, **selection["selected"]}, "Provenance changed")
        for f in ("bundle-source.txt", "build-packages.txt"):
            check_sha(repo / f, sha(root / "base" / "x86_64" / f))
        for alias in ("medusium.db", "medusium.files"):
            check_sha(repo / (alias+".tar.gz"), sha(repo / alias))
            check_sha(repo / (alias+".tar.gz.sig"), sha(repo / (alias+".sig")))
        print("Verified signed feed: " + ", ".join(sorted(db)))
    finally:
        verifier.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["prepare", "stage", "verify-final", "new-files"])
    parser.add_argument("--input", default="promotion-input")
    parser.add_argument("--site", default="site")
    parser.add_argument("--base-db-sha256", default="")
    parser.add_argument("--automatic-run-id", default="")
    parser.add_argument("--automatic-head", default="")
    parser.add_argument("--integrated-component",default="")
    parser.add_argument("--integrated-artifact-id",default="")
    parser.add_argument("--integrated-artifact-digest",default="")
    for name in set(LAWN) | {"lawn-settings", "lawn-launcher"}:
        parser.add_argument("--" + name.removeprefix("lawn-") + "-run-id", default="")
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args)
    elif args.command == "stage":
        stage(args)
    elif args.command == "verify-final":
        verify_final(args)
    else:
        selection, _, _, _ = prepared(Path(args.input))
        print("\n".join(filename(name) for name in selection["selected"]))


if __name__ == "__main__":
    main()
