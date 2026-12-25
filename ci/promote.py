#!/usr/bin/env python3
"""Promote only reviewed Arch build artifacts. No build or GitHub API read
has access to the signing secret; the signer revalidates the received input.
Never overwrite or remove an existing signed archive. A single explicitly
pinned Panel version transition may replace only its active database entry.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tarfile
import tempfile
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


def filename(name, catalog=None):
    return f"{name}-{(PACKAGES if catalog is None else catalog)[name]['version']}-x86_64.pkg.tar.zst"


def directory(name, catalog=None):
    return f"{name}-{(PACKAGES if catalog is None else catalog)[name]['version']}"


def panel_upgrade():
    return PLAN.get("panel_upgrade")


def base_catalog(digest):
    """Only the exact signed pre-upgrade feed may use the previous version.
    All other bases and all final feeds use the current plan; no wildcard versions.
    """
    upgrade = panel_upgrade()
    if upgrade and digest == upgrade["base_db_sha256"]:
        return {**PACKAGES, "lawn-panel": upgrade["previous"]}
    return PACKAGES


def upgrading_panel(digest):
    upgrade = panel_upgrade()
    return bool(upgrade and digest == upgrade["base_db_sha256"])


def validate_panel_transition():
    upgrade = panel_upgrade()
    require(upgrade is not None, "No approved Panel upgrade")
    old, new = upgrade["previous"], LAWN["lawn-panel"]
    require(re.fullmatch(r"[0-9a-f]{40}", new["source"]) and new["source"] != old["source"],
            "A distinct tested Panel source commit must be pinned")
    require(re.fullmatch(r"0\.1\.0\.r[0-9]+\.[0-9a-f]{12}-[1-9][0-9]*", new["version"])
            and new["version"].rsplit(".", 1)[-1].split("-")[0] == new["source"][:12],
            "Panel version must bind the approved source and monotone release sequence")
    # Arch's actual comparator, not lexical Git-hash order. This worker already
    # uses the same Arch image's repo-add; no extra permissions or live services.
    require(command("docker", "run", "--rm", "--network", "none", "archlinux:base",
                    "vercmp", new["version"], old["version"]).strip() == "1",
            "Approved Panel version must strictly exceed the previous version")


def retired_panel_record():
    upgrade = panel_upgrade()
    old = upgrade["previous"]
    return {"version": old["version"], "source": old["source"],
            "filename": filename("lawn-panel", {"lawn-panel": old}),
            "sha256": upgrade["archive_sha256"],
            "signature_sha256": upgrade["archive_signature_sha256"],
            "provenance_sha256": upgrade["base_provenance_sha256"],
            "provenance_signature_sha256": upgrade["base_provenance_signature_sha256"]}


def retired_panel_prefix():
    return Path("provenance-retired") / "lawn-panel" / panel_upgrade()["previous"]["version"]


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
    with urllib.request.urlopen(req, timeout=90) as response:
        require(response.geturl() == URL + relative, "Unexpected download redirect")
        count = 0
        with target.open("xb") as out:
            while data := response.read(1024 * 1024):
                count += len(data)
                require(count <= LIMIT, "Download too large")
                out.write(data)
    require(count > 0, f"Empty download: {relative}")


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
        for k, v in {"%NAME%": name, "%VERSION%": catalog[name]["version"],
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
    for key, val in {"pkgname": name, "pkgver": catalog[name]["version"], "arch": "x86_64"}.items():
        require(re.findall(rf"^{key} = (.*)$", info, re.M) == [val], f"Unexpected {key} in {path}")
    listing = command("tar", "--zstd", "-tf", str(path)).splitlines()
    require(len(listing) == len(set(listing)), "Duplicate tar members")
    for item in listing:
        require(not item.startswith("/") and ".." not in item.split("/"), "Unsafe tar path")
    native = catalog[name].get("native")
    if native:
        require(name == "lawn-panel", "Unexpected native receipt owner")
        verify_native_panel(path, info, catalog[name])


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


def panel_receipts(meta):
    native = meta["native"]
    required = {"gpui_archive_sha256", "gpui_patch_sha256", "cargo_lock_sha256", "artwork_manifest_sha256"}
    require(set(native) == required | {"notices"} and all(HEX.fullmatch(native[k]) for k in required),
            "Incomplete pinned native Panel metadata")
    require(set(native["notices"]) == PANEL_NOTICES and all(HEX.fullmatch(v) for v in native["notices"].values())
            and native["notices"]["artwork/source-manifest.tsv"] == native["artwork_manifest_sha256"],
            "Incomplete or inconsistent pinned Panel notice metadata")
    return {PANEL_NATIVE_RECEIPT: (f"gpui-fast-linux\t0.1.24\t{native['gpui_archive_sha256']}\n"
                f"gpui-patch-sha256\t{native['gpui_patch_sha256']}\n"
                f"cargo-lock-sha256\t{native['cargo_lock_sha256']}\n"
                f"artwork-manifest-sha256\t{native['artwork_manifest_sha256']}\n").encode(),
            PANEL_SOURCE_RECEIPT: (f"lawn-panel\t{meta['source']}\nlawn-toolkit\t{meta['toolkit']}\n"
                f"lawn-framework\t{meta['framework']}\n").encode()}


def panel_payload_files():
    catalogs = {f"usr/share/lawn-panel/locale/{lang}/LC_MESSAGES/cutefish-{domain}.mo"
                for lang in PANEL_LOCALES for domain in ("toolkit", "framework")}
    return ({".PKGINFO", ".BUILDINFO", ".MTREE", PANEL_EXECUTABLE, PANEL_NATIVE_RECEIPT, PANEL_SOURCE_RECEIPT}
            | catalogs | {PANEL_NOTICE_PREFIX + n for n in PANEL_NOTICES})


def verify_panel_elf(header, size):
    # Never execute or load the artifact on the signing worker. A complete
    # ELF64 x86-64 executable header and in-file program header table are
    # independent structural checks; the unsigned worker ran the CLI/link smoke.
    require(len(header) == 64 and header[:7] == b"\x7fELF\x02\x01\x01", "Panel binary is not ELF64 little endian")
    kind, machine, version, entry, phoff, _, _, ehsize, phentsize, phnum, *_ = struct.unpack("<HHIQQQIHHHHHH", header[16:])
    require(kind in (2, 3) and machine == 62 and version == 1 and entry != 0 and ehsize == 64
            and phentsize == 56 and phnum > 0 and phoff >= 64 and phoff + phentsize * phnum <= size,
            "Invalid Panel x86-64 executable header")


def verify_native_panel(path, info, meta):
    def exact_fields(key, expected):
        actual = re.findall(rf"^{key} = (.*)$", info, re.M)
        require(len(actual) == len(expected) and set(actual) == expected, f"Unexpected Panel {key} metadata")
    exact_fields("depend", PANEL_RUNTIME_DEPENDS)
    exact_fields("license", {"MIT", "BSD-3-Clause", "Apache-2.0", "CC-BY-SA-4.0"})
    for key in ("replaces", "conflict", "provides", "backup", "install"):
        require(not re.search(rf"^{key} =", info, re.M), f"Unexpected Panel {key} metadata")
    receipts = panel_receipts(meta)
    regular = panel_payload_files()
    directories = {str(parent) for file in regular for parent in Path(file).parents if str(parent) != "."}
    seen, files, total = set(), set(), 0
    # Stream the archive's headers and exact small receipts/notices without
    # extracting paths, following symlinks, or executing the supplied program.
    # Arch makepkg installs/fakeroots this payload as root with 755 directories,
    # 644 data and one 755 binary; no special files or PAX attributes expected.
    with subprocess.Popen(["zstd", "-dc", "--", str(path)], stdout=subprocess.PIPE) as process:
        with tarfile.open(fileobj=process.stdout, mode="r|", ignore_zeros=True) as archive:
            for member in archive:
                name = member.name.rstrip("/")
                require(name not in seen and member.uid == member.gid == 0 and not member.pax_headers,
                        "Duplicate, non-root-owned or extended Panel payload entry")
                seen.add(name)
                if member.isdir():
                    require(name in directories and member.mode == 0o755, "Unexpected Panel directory or mode")
                    continue
                require(member.type in (tarfile.REGTYPE, tarfile.AREGTYPE) and name in regular,
                        "Unexpected Panel file or non-regular payload entry")
                require(member.mode == (0o755 if name == PANEL_EXECUTABLE else 0o644), "Unexpected Panel file mode")
                total += member.size
                require(member.size > 0 and total < 256 * 1024**2, "Empty or excessive Panel payload")
                files.add(name)
                if name == PANEL_EXECUTABLE:
                    verify_panel_elf(archive.extractfile(member).read(64), member.size)
                elif name in receipts:
                    expected = receipts[name]
                    require(member.size == len(expected) and archive.extractfile(member).read() == expected,
                            "Panel compiled source/native receipt mismatch")
                elif name.startswith(PANEL_NOTICE_PREFIX):
                    require(member.size < 4 * 1024**2, "Excessive Panel notice")
                    expected = meta["native"]["notices"][name.removeprefix(PANEL_NOTICE_PREFIX)]
                    require(hashlib.sha256(archive.extractfile(member).read()).hexdigest() == expected,
                            "Altered Panel license or artwork notice")
        require(process.wait() == 0, "Invalid Panel compressed payload")
    require(files == regular, "Incomplete native Panel payload")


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
    if "framework" in meta:
        return {"SRCINFO", "SHA256SUMS", "source-revisions.tsv", "shared-libraries.txt",
                "QUALIFICATION.txt", "build-packages.txt"}
    return {"SRCINFO", "SHA256SUMS", "lawn-compositor-source.txt", "lawn-toolkit-source.txt",
            "QUALIFICATION.txt", "build-packages.txt", "rust-version.txt"}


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
                and info["filename"] == filename(name, catalog), "Unexpected prior source")
        require(set(info["evidence"]) == archive_names(catalog[name]), "Unexpected provenance files")
        for file, digest in info["evidence"].items():
            rel = f"provenance/{name}/{file}"
            if obtain:
                obtain(rel)
            check_sha(repo / rel, digest)
    upgrade = panel_upgrade()
    if upgrade and catalog["lawn-panel"]["version"] == LAWN["lawn-panel"]["version"]:
        require(previous.get("retired_panel") == retired_panel_record(), "Missing or changed retired Panel record")
        verify_retired_panel(repo, verifier, obtain)
    else:
        require("retired_panel" not in previous, "Unexpected retired Panel record")
    return previous["packages"]


def verify_retired_panel(repo, verifier, obtain=None):
    """The old archive retains its original URL and signature. Keep the actual
    previous signed provenance and evidence as historical, immutable records.
    """
    record = retired_panel_record()
    prefix = retired_panel_prefix()
    archive = repo / record["filename"]
    manifest = repo / prefix / "lawn-provenance.json"
    if obtain:
        for rel in (Path(record["filename"]), Path(record["filename"] + ".sig"),
                    prefix / "lawn-provenance.json", prefix / "lawn-provenance.json.sig"):
            obtain(rel.as_posix())
    check_sha(archive, record["sha256"])
    check_sha(Path(str(archive) + ".sig"), record["signature_sha256"])
    verifier.verify(archive)
    verify_package(archive, "lawn-panel", {"lawn-panel": panel_upgrade()["previous"]})
    check_sha(manifest, record["provenance_sha256"])
    check_sha(Path(str(manifest) + ".sig"), record["provenance_signature_sha256"])
    verifier.verify(manifest)
    info = json.loads(manifest.read_text())["packages"]["lawn-panel"]
    require(info["source"] == record["source"] and info["filename"] == record["filename"]
            and info["sha256"] == record["sha256"], "Retired Panel provenance mismatch")
    require(set(info["evidence"]) == archive_names(panel_upgrade()["previous"]),
            "Unexpected retired evidence files")
    for name, digest in info["evidence"].items():
        rel = prefix / name
        if obtain:
            obtain(rel.as_posix())
        check_sha(repo / rel, digest)


def verify_base(base, digest, obtain=None):
    repo = base / "x86_64"
    check_sha(base / "install.sh", PLAN["installer_sha256"])
    check_sha(repo / "medusium.db", digest)
    exact_text(repo / "bundle-source.txt", PLAN["bundle"]["source"] + "\n")
    catalog = base_catalog(digest)
    upgrade = panel_upgrade()
    if upgrading_panel(digest):
        validate_panel_transition()
        check_sha(repo / "medusium.files", upgrade["base_files_sha256"])
    verifier = Verifier(base / "medusium-key.asc")
    try:
        db, files = db_pair(repo, verifier, catalog)
        if upgrade:
            require(set(db) == set(PACKAGES), "An upgrade must retain the complete signed feed")
        if obtain:
            for name in db:
                obtain(filename(name, catalog))
                obtain(filename(name, catalog) + ".sig")
        verify_repo_packages(repo, db, verifier, catalog)
        package_sums(repo, db, catalog)
        prior = verify_prior_provenance(repo, db, verifier, obtain, catalog)
        if upgrading_panel(digest):
            record = retired_panel_record()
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
    if "framework" in meta:
        tsv = f"{name}\t{meta['source']}\nlawn-toolkit\t{meta['toolkit']}\nlawn-framework\t{meta['framework']}\n"
        exact_text(folder / "source-revisions.tsv", tsv)
        content = command("tar", "--zstd", "-xOf", str(pkg), f"usr/share/{name}/source-revisions.tsv")
        require(content == tsv, "Package embedded source pin mismatch")
    else:
        exact_text(folder / "lawn-compositor-source.txt", meta["source"] + "\n")
        exact_text(folder / "lawn-toolkit-source.txt", meta["toolkit"] + "\n")
        require((folder / "rust-version.txt").read_text().startswith("rustc 1.101.0 "), "Unexpected Rust")
    require(info["build_head"] == (current_head or meta["build_head"]) and info["artifact"] == meta["artifact"],
            "Wrong build identity")
    return {**info, "source": meta["source"], "toolkit": meta["toolkit"],
            **({"framework": meta["framework"]} if "framework" in meta else {}),
            **({"native": meta["native"]} if "native" in meta else {}),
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
    if args.automatic_run_id:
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
        if name in db and not (name == "lawn-panel" and upgrading_panel(digest)):
            require(auto_head, f"{name} already in signed feed; never replace a published archive")
            print("Skip already published verified package:", filename(name))
            continue
        info = run_info(name, run_id, auto_head or None)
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
                and auto_head == os.environ["GITHUB_SHA"],
                "Prepared automatic admission does not match publisher revision")
    overlap = set(new) & set(old)
    require(new and set(new) <= set(LAWN), "Unsafe package selection")
    if upgrading_panel(selection["base_db_sha256"]):
        require(set(new) == overlap == {"lawn-panel"}, "Only the exact Panel upgrade is admitted")
    else:
        require(not overlap, "Unsafe package replacement or replay")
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
    upgrading = upgrading_panel(selection["base_db_sha256"])
    for name in old:
        for f in (filename(name, catalog), filename(name, catalog) + ".sig"):
            copy(existing / f, repo / f)
    for name, info in prior.items():
        for file in info["evidence"]:
            rel = Path("provenance") / name / file
            dest = retired_panel_prefix() / file if upgrading and name == "lawn-panel" else rel
            copy(existing / rel, repo / dest)
    if upgrading:
        for file in ("lawn-provenance.json", "lawn-provenance.json.sig"):
            copy(existing / file, repo / retired_panel_prefix() / file)
    for name, info in selection["selected"].items():
        source = root / "incoming" / name
        copy(source / filename(name), repo / filename(name))
        for file in info["evidence"]:
            copy(source / file, repo / "provenance" / name / file)
    all_info = {**prior, **selection["selected"]}
    manifest = {"qualification": "experimental", "packages": all_info}
    if upgrading:
        manifest["retired_panel"] = retired_panel_record()
    (repo / "lawn-provenance.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    (site / "revision").write_text(os.environ["GITHUB_SHA"] + "\n")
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
        upgrading = upgrading_panel(selection["base_db_sha256"])
        for name in old:
            if not (upgrading and name == "lawn-panel"):
                require(old[name] == db[name] and oldfiles[name] == files[name], "Existing database entry changed")
            # Preserve every original archive and detached signature, including
            # the old Panel archive no longer indexed by pacman.
            for f in (filename(name, catalog), filename(name, catalog) + ".sig"):
                check_sha(repo / f, sha(root / "base" / "x86_64" / f))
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
    for name in LAWN:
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
