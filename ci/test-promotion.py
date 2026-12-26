#!/usr/bin/env python3
"""Disposable promotion regression; no real signing key, live write or install.
CI creates a fixture signing key and exercises actual Arch repo-add. Minimal
cloud can verify/stage against separately downloaded existing signed metadata.
"""
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from unittest.mock import patch

import promote as p

KEY_ARGS = ["gpg", "--no-options", "--batch", "--yes", "--pinentry-mode", "loopback", "--passphrase", ""]


def gpg(home, *args):
    return subprocess.check_output(KEY_ARGS + ["--homedir", str(home), *args])


def sign(home, fingerprint, file):
    gpg(home, "--local-user", fingerprint+"!", "--detach-sign", str(file))


def compositor_fixture_payload(meta):
    """Data-only archive exercising all native admission categories, never
    executed. The actual source-pinned content policy is separately tested
    against the real signed predecessor and the exact changed protocol."""
    info = (f"pkgname = lawn-compositor\npkgbase = lawn-compositor\npkgver = {meta['version']}\n"
            "pkgdesc = fixture\narch = x86_64\nlicense = BSD-3-Clause\nlicense = APSL-2.0\nlicense = MIT\n"
            "backup = etc/pam.d/lawn-auth\nxdata = pkgtype=pkg\n")
    info += "".join(f"depend = {x}\n" for x in sorted(p.COMPOSITOR_DEPENDS))
    info += "".join(f"makedepend = {x}\n" for x in "rustup git pkgconf gettext desktop-file-utils wayland-protocols python".split())
    for dep in ("cutefish-core: existing shared system appearance, AppRuntime, policy agent and recorder",
                "xdg-desktop-portal-cutefish: existing capture portal", "cutefish-icon-theme: original desktop icons",
                "cutefish-wallpapers: default wallpaper", "cutefish-qt-plugins: compatible Qt appearance",
                "cutefish-filemanager: external native desktop/file manager"):
        info += f"optdepend = {dep}\n"
    if p.compositor_vulkan(meta):
        info += "license = Apache-2.0\n"
        info += "".join(f"optdepend = {dep}\n" for dep in sorted(p.COMPOSITOR_VULKAN_OPTDEPENDS))
    data = {".PKGINFO": info.encode(), ".BUILDINFO": b"fixture\n", ".MTREE": b"fixture\n",
            "etc/pam.d/lawn-auth": b"fixture pam\n",
            "usr/share/wayland-sessions/lawn.desktop": b"fixture session\n",
            "usr/share/licenses/lawn-compositor/LICENSE": b"fixture license\n",
            "usr/share/licenses/lawn-compositor/lawn-status-host-v1.xml": b"fixture protocol\n"}
    if p.compositor_vulkan(meta):
        data[p.COMPOSITOR_VULKAN_DESKTOP] = b"[Desktop Entry]\nName=Lawn (Vulkan)\nExec=/usr/bin/lawn-session --renderer=vulkan\n"
        for name, _ in p.COMPOSITOR_VULKAN_NOTICES.values():
            data["usr/share/licenses/lawn-compositor/" + name] = ("synthetic " + name + "\n").encode()
    modes, types = {}, {}
    for name in p.COMPOSITOR_ELFS:
        data[name] = b"\x7fELF\x02\x01\x01" + bytes(9) + struct.pack(
            "<HHIQQQIHHHHHH", 3, 62, 1, 0x1000, 64, 0, 0, 64, 56, 1, 0, 0, 0) + bytes(56)
        modes[name] = 0o755
    for name in p.COMPOSITOR_CATALOGS:
        data[name] = b"fixture catalogue\n"
    for name, command in p.COMPOSITOR_DESKTOPS.items():
        icon = "cutefish-overview" if name.endswith("overview.desktop") else "accessories-screenshot"
        data[name] = (f"[Desktop Entry]\nType=Application\nName=Fixture\nExec={command}\n"
                      f"OnlyShowIn=Cutefish;\nTerminal=false\nStartupNotify=false\nCategories=Utility;\nIcon={icon}\n").encode()
    data[p.COMPOSITOR_FILE_SUMS] = "".join(
        f"{hashlib.sha256(body).hexdigest()}  ./{name}\n"
        for name, body in sorted(data.items()) if name not in p.COMPOSITOR_META).encode()
    for name in p.COMPOSITOR_LINKS:
        types[name] = tarfile.SYMTYPE
        modes[name] = 0o777
        data[name] = b""
    return data, modes, types


def fixture_compositor_policy(meta, vulkan=False):
    if vulkan:
        # This fixture uses explicit synthetic license bytes under a temporary
        # synthetic hash policy. Production constants are not weakened.
        meta = {**meta, "compositor": {"profile": p.COMPOSITOR_VULKAN_PROFILE}}
    files, modes, types = compositor_fixture_payload(meta)
    layout = [f"{name}\t{'l' if name in types else 'f'}\t{modes.get(name, 0o644):04o}\t{p.COMPOSITOR_LINKS.get(name, '')}\n"
              for name in files]
    # Explicit expected variable files are independently selected; a protocol
    # or static notice mutation must fail even with a recomputed stage manifest.
    fixed = {name: hashlib.sha256(body).hexdigest() for name, body in files.items()
             if name not in types and name not in p.COMPOSITOR_META | p.COMPOSITOR_ELFS | p.COMPOSITOR_CATALOGS
             | set(p.COMPOSITOR_DESKTOPS) | {p.COMPOSITOR_FILE_SUMS}}
    policy = {**{name: "a"*64 for name in p.COMPOSITOR_SOURCE_FILES},
            "layout_sha256": hashlib.sha256("".join(sorted(layout)).encode()).hexdigest(),
            "fixed_payload_sha256": hashlib.sha256("".join(f"{name}\t{digest}\n" for name,digest in sorted(fixed.items())).encode()).hexdigest()}
    if vulkan:
        policy.update({name: "a"*64 for name in p.COMPOSITOR_VULKAN_SOURCE_FILES})
        policy.update(p.COMPOSITOR_VULKAN_ARCHIVES)
        policy.update({name: value[1] for name, value in p.COMPOSITOR_VULKAN_NOTICES.items()})
        policy.update({"profile": p.COMPOSITOR_VULKAN_PROFILE, "feature_graph_sha256": "b"*64,
                       "session_desktop_sha256": hashlib.sha256(files["usr/share/wayland-sessions/lawn.desktop"]).hexdigest(),
                       "vulkan_desktop_sha256": hashlib.sha256(files[p.COMPOSITOR_VULKAN_DESKTOP]).hexdigest()})
    return policy


def make_package(path, name, mutate=None):
    with tempfile.TemporaryDirectory() as tmp:
        tar = Path(tmp)/"pkg.tar"
        info = (f"pkgname = {name}\npkgbase = {name}\npkgver = {p.PACKAGES[name]['version']}\n"
                "pkgdesc = fixture\nurl = https://example.invalid\nbuilddate = 1\npackager = Fixture\n"
                "size = 16\narch = x86_64\nlicense = MIT\n").encode()
        payload = {".PKGINFO": info, f"usr/bin/{name}": b"synthetic only\n"}
        modes, types = {}, {}
        meta = p.PACKAGES[name]
        if "native" in meta:
            depends, notices, licenses = p.native_policy(name)
            payload[".PKGINFO"] += "".join(f"license = {lic}\n" for lic in sorted(licenses - {"MIT"})).encode()
            payload[".PKGINFO"] += "".join(f"depend = {d}\n" for d in sorted(depends)).encode()
            # Data-only fake ELF header; the fixture never executes the program.
            executable = f"usr/bin/{name}"
            payload[executable] = b"\x7fELF\x02\x01\x01" + bytes(9) + struct.pack(
                "<HHIQQQIHHHHHH", 3, 62, 1, 0x1000, 64, 0, 0, 64, 56, 1, 0, 0, 0) + bytes(56)
            modes[executable] = 0o755
            payload.update(p.native_receipts(meta, name))
            for notice in meta["native"]["notices"]:
                payload[f"usr/share/licenses/{name}/" + notice] = b"synthetic notice\n"
            for file in p.native_payload_files(name, meta) - payload.keys():
                payload[file] = b"synthetic payload\n"
        if "compositor" in meta:
            payload, modes, types = compositor_fixture_payload(meta)
        if "framework" in meta:
            tsv = f"{name}\t{meta['source']}\nlawn-toolkit\t{meta['toolkit']}\nlawn-framework\t{meta['framework']}\n"
            payload[f"usr/share/{name}/source-revisions.tsv"] = tsv.encode()
        if mutate:
            mutate(payload, modes, types)
        with tarfile.open(tar, "w") as a:
            for filename, data in payload.items():
                member = tarfile.TarInfo(filename)
                member.size = len(data)
                member.mode = modes.get(filename, 0o644)
                if filename in types:
                    member.type = types[filename]
                    member.linkname = p.COMPOSITOR_LINKS.get(filename, "etc/forged-target")
                    member.size = 0
                a.addfile(member, io.BytesIO(data))
        subprocess.run(["zstd", "-q", str(tar), "-o", str(path)], check=True)


def repo_add(repo, *packages):
    subprocess.run(["docker", "run", "--rm", "--network", "none", "-v", f"{repo}:/repo",
                    "-w", "/repo", "archlinux:base", "repo-add", "-q", "medusium.db.tar.gz",
                    *packages], check=True)


def alias_and_sign(repo, home, fpr):
    for alias in ("medusium.db", "medusium.files"):
        source = repo/(alias+".tar.gz")
        copy_to = repo/alias
        if copy_to.is_symlink():
            copy_to.unlink()
        shutil.copyfile(source, copy_to)
        sign(home, fpr, copy_to)


def make_signed_base(base, support, root):
    # Fixture signing only; never touch default GPG home.
    home = root/"signing"
    home.mkdir(mode=0o700)
    gpg(home, "--quick-generate-key", "Publisher Fixture <fixture@example.invalid>",
        "ed25519", "sign", "1d")
    lines = gpg(home, "--with-colons", "--list-keys").decode().splitlines()
    fpr = next(x.split(":")[9] for x in lines if x.startswith("fpr:"))
    repo = base/"x86_64"
    repo.mkdir(parents=True)
    key = gpg(home, "--armor", "--export", fpr)
    (base/"medusium-key.asc").write_bytes(key)
    (support/"medusium-key.asc").write_bytes(key)
    (base/"install.sh").write_bytes((support.parent/"install.sh").read_bytes())
    (base/"revision").write_text("0"*40+"\n")
    pkg = repo/p.filename("bundle-portal")
    make_package(pkg, "bundle-portal")
    sign(home, fpr, pkg)
    p.PLAN["fingerprint"] = fpr
    p.PLAN["key_sha256"] = p.sha(base/"medusium-key.asc")
    p.PLAN["bundle"]["sha256"] = p.sha(pkg)
    p.PLAN["bundle"]["signature_sha256"] = p.sha(Path(str(pkg)+".sig"))
    (repo/"bundle-source.txt").write_text(p.PLAN["bundle"]["source"]+"\n")
    (repo/"build-packages.txt").write_text("fixture 1\n")
    (repo/"SHA256SUMS").write_text(f"{p.sha(pkg)}  ./{pkg.name}\n")
    repo_add(repo, pkg.name)
    alias_and_sign(repo, home, fpr)
    return home, fpr


def make_candidate(root, name):
    folder = root/"incoming"/name
    folder.mkdir(parents=True)
    meta = p.LAWN[name]
    pkg = folder/p.filename(name)
    make_package(pkg, name)
    for f in p.archive_names(meta):
        (folder/f).write_text("synthetic package validation fixture\n")
    (folder/"SHA256SUMS").write_text(f"{p.sha(pkg)}  ./{pkg.name}\n")
    (folder/"QUALIFICATION.txt").write_text("UNSIGNED fixture preview\n" + ("SOURCE_QUALIFICATION " + json.dumps(meta["source_checks"], sort_keys=True) + "\n" if "source_checks" in meta else ""))
    if "framework" in meta:
        (folder/"source-revisions.tsv").write_text(
            f"{name}\t{meta['source']}\nlawn-toolkit\t{meta['toolkit']}\nlawn-framework\t{meta['framework']}\n")
    else:
        (folder/"lawn-compositor-source.txt").write_text(meta["source"]+"\n")
        (folder/"lawn-toolkit-source.txt").write_text(meta["toolkit"]+"\n")
        (folder/"rust-version.txt").write_text("rustc 1.101.0 fixture\n")
        if "compositor" in meta:
            (folder/"compositor-build-receipt.tsv").write_text(p.compositor_receipt(meta))
            if p.compositor_vulkan(meta):
                (folder/"vulkan-package-smoke.txt").write_text(p.COMPOSITOR_VULKAN_SMOKE)
    info = {"run_id": 1, "job_id": 2, "artifact_id": 3,
            "build_head": meta["build_head"], "artifact": meta["artifact"], "artifact_digest": "sha256:"+"1"*64}
    return p.validate_artifact(folder, name, info)


def rejects(callback, reason):
    try:
        callback()
    except (RuntimeError, ValueError, subprocess.CalledProcessError):
        return
    raise AssertionError(f"Accepted invalid case: {reason}")


def test_automatic_selection():
    head = "b"*40
    run = {"id": 42, "head_repository": {"full_name": p.REPO}, "head_branch": "main",
           "head_sha": head, "event": "push", "status": "completed",
           "conclusion": "success", "path": p.LAWN["lawn-dock"]["workflow"]}
    def fake_api(*args):
        if args[-1].endswith("/git/ref/heads/main"):
            return json.dumps({"object": {"sha": head}})
        return json.dumps(run)
    with patch.object(p, "command", side_effect=fake_api):
        assert p.automatic_selection("42", head, head) == {"lawn-dock": "42", "lawn-panel": "42"}
        assert not p.automatic_selection("42", head, "c"*40), "stale publisher revision"
        for field, value in (("event","pull_request"),("head_branch","feature"),
                             ("head_repository",{"full_name":"other/repo"}),
                             ("conclusion","failure"),("path","other.yml")):
            previous=run[field]
            run[field]=value
            rejects(lambda: p.automatic_selection("42", head, head), f"untrusted {field}")
            run[field]=previous
    def stale_api(*args):
        if args[-1].endswith("/git/ref/heads/main"):
            return json.dumps({"object": {"sha": "c"*40}})
        return json.dumps(run)
    with patch.object(p, "command", side_effect=stale_api):
        assert not p.automatic_selection("42", head, head), "stale main"
    print("Automatic event test: current main admitted; stale, PR, fork, failed, unknown workflow rejected.")


def test_panel_upgrade(approved, support_original, follow_dock=False, follow_repeat=False, follow_again=False, follow_compositor=False):
    """Real repo-add/vercmp with an isolated replacement feed and test key.
    Fixture metadata deliberately differs from the live migration pin.
    """
    p.HERE = support_original
    with tempfile.TemporaryDirectory(prefix="medusium-panel-upgrade-") as tmp:
        root = Path(tmp)
        prep = root / "input"
        prep.mkdir()
        base = prep / "base"
        support = root / "support" / "ci"
        support.mkdir(parents=True)
        shutil.copyfile(p.HERE / "index.html", support / "index.html")
        shutil.copyfile(p.HERE.parent / "install.sh", support.parent / "install.sh")
        old_meta = copy.deepcopy(approved["previous"])
        p.LAWN["lawn-panel"] = p.PACKAGES["lawn-panel"] = old_meta
        home, fingerprint = make_signed_base(base, support, root)
        p.HERE = support
        repo = base / "x86_64"
        old_fixture = root / "old-candidates"
        prior = {}
        for name in p.LAWN:
            info = make_candidate(old_fixture, name)
            prior[name] = info
            folder = old_fixture / "incoming" / name
            archive = repo / p.filename(name)
            shutil.copyfile(folder / archive.name, archive)
            sign(home, fingerprint, archive)
            for f in info["evidence"]:
                p.copy(folder / f, repo / "provenance" / name / f)
        repo_add(repo, *[p.filename(name) for name in p.LAWN])
        alias_and_sign(repo, home, fingerprint)
        old_manifest = repo / "lawn-provenance.json"
        old_manifest.write_text(json.dumps({"qualification": "experimental", "packages": prior}, sort_keys=True))
        sign(home, fingerprint, old_manifest)
        old_catalog = p.PACKAGES.copy()
        (repo / "SHA256SUMS").write_text("".join(f"{p.sha(repo / p.filename(n))}  {p.filename(n)}\n" for n in sorted(old_catalog)))
        old_archive = repo / p.filename("lawn-panel")
        record = {"previous": old_meta, "base_db_sha256": p.sha(repo / "medusium.db"),
                  "base_files_sha256": p.sha(repo / "medusium.files"),
                  "base_provenance_sha256": p.sha(old_manifest),
                  "base_provenance_signature_sha256": p.sha(Path(str(old_manifest) + ".sig")),
                  "archive_sha256": p.sha(old_archive),
                  "archive_signature_sha256": p.sha(Path(str(old_archive) + ".sig"))}
        p.PLAN["panel_upgrade"] = record
        new_meta = {**old_meta, "source": "a" * 40, "version": "0.1.0.r21.aaaaaaaaaaaa-1",
                    "native": {"gpui_archive_sha256": "1" * 64, "gpui_patch_sha256": "2" * 64,
                               "cargo_lock_sha256": "3" * 64,
                               "artwork_manifest_sha256": hashlib.sha256(b"synthetic notice\n").hexdigest(),
                               "notices": {file: hashlib.sha256(b"synthetic notice\n").hexdigest() for file in p.PANEL_NOTICES}}}
        p.LAWN["lawn-panel"] = p.PACKAGES["lawn-panel"] = new_meta
        p.validate_panel_transition()
        with patch.dict(new_meta, {"version": "0.1.0.r19.aaaaaaaaaaaa-1"}):
            rejects(p.validate_panel_transition, "rollback version")
        with patch.dict(new_meta, {"version": old_meta["version"]}):
            rejects(p.validate_panel_transition, "same version replacement")
        with patch.dict(new_meta, {"source": old_meta["source"]}):
            rejects(p.validate_panel_transition, "replayed source")
        digest = record["base_db_sha256"]
        old, oldfiles, signed_prior = p.verify_base(base, digest)
        assert set(old) == set(p.PACKAGES) and signed_prior == prior
        with patch.dict(record, {"base_db_sha256": "0" * 64}):
            rejects(lambda: p.verify_base(base, digest), "wrong previous feed")
        manifest_before = old_manifest.read_bytes()
        sig_before = Path(str(old_manifest) + ".sig").read_bytes()
        changed = json.loads(manifest_before)
        changed["unapproved_change"] = True
        old_manifest.write_text(json.dumps(changed))
        sign(home, fingerprint, old_manifest)
        rejects(lambda: p.verify_base(base, digest), "changed old provenance even if signed")
        old_manifest.write_bytes(manifest_before)
        Path(str(old_manifest) + ".sig").write_bytes(sig_before)

        # Independently malformed unsigned packages cannot reach the signer
        # despite valid source/receipt/version strings.
        malformed = root / "malformed"
        malformed.mkdir()
        def negative(label, change):
            path = malformed / p.filename("lawn-panel")
            make_package(path, "lawn-panel", change)
            rejects(lambda: p.verify_package(path, "lawn-panel"), label)
            path.unlink()
        negative("missing Panel executable", lambda f, m, t: f.pop(p.PANEL_EXECUTABLE))
        negative("unexpected etc file", lambda f, m, t: f.update({"etc/review-fixture": b"not allowed"}))
        negative("setuid Panel file", lambda f, m, t: m.update({p.PANEL_EXECUTABLE: 0o4755}))
        negative("symlink executable", lambda f, m, t: t.update({p.PANEL_EXECUTABLE: tarfile.SYMTYPE}))
        negative("non-ELF executable", lambda f, m, t: f.update({p.PANEL_EXECUTABLE: b"invalid executable"}))
        negative("changed dependency", lambda f, m, t: f.update({".PKGINFO": f[".PKGINFO"].replace(b"depend = libpipewire\n", b"depend = unknown\n")}))
        negative("missing license metadata", lambda f, m, t: f.update({".PKGINFO": f[".PKGINFO"].replace(b"license = MIT\n", b"")}))
        negative("package replacement", lambda f, m, t: f.update({".PKGINFO": f[".PKGINFO"] + b"replaces = lawn-dock\n"}))
        negative("changed installed notice", lambda f, m, t: f.update({p.PANEL_NOTICE_PREFIX + "artwork/NOTICE.md": b"changed attribution"}))
        negative("missing compiled locale", lambda f, m, t: f.pop("usr/share/lawn-panel/locale/ru/LC_MESSAGES/cutefish-framework.mo"))
        selected = {"lawn-panel": make_candidate(prep, "lawn-panel")}
        selection = {"base_db_sha256": digest, "selected": selected}
        (prep / "selection.json").write_text(json.dumps(selection))
        with patch.dict(selected, {"lawn-dock": prior["lawn-dock"]}):
            (prep / "selection.json").write_text(json.dumps(selection))
            rejects(lambda: p.prepared(prep), "unrelated package replacement")
        (prep / "selection.json").write_text(json.dumps(selection))
        site = root / "site"
        args = type("Args", (), {"input": str(prep), "site": str(site)})()
        os.environ["GITHUB_SHA"] = "a" * 40
        p.stage(args)
        result = site / "x86_64"
        new_archive = result / p.filename("lawn-panel")
        assert p.sha(result / old_archive.name) == record["archive_sha256"]
        assert p.sha(result / (old_archive.name + ".sig")) == record["archive_signature_sha256"]
        retired = result / p.retired_panel_prefix() / "lawn-provenance.json"
        assert retired.read_bytes() == manifest_before
        sign(home, fingerprint, new_archive)
        repo_add(result, new_archive.name)
        alias_and_sign(result, home, fingerprint)
        sign(home, fingerprint, result / "lawn-provenance.json")
        for alias in ("medusium.db", "medusium.files"):
            shutil.copyfile(result / (alias + ".sig"), result / (alias + ".tar.gz.sig"))
        p.verify_final(args)
        current = p.entries(result / "medusium.db")
        for name in old:
            if name != "lawn-panel":
                assert current[name] == old[name]
            previous_archive = p.filename(name, old_catalog)
            for f in (previous_archive, previous_archive + ".sig"):
                assert p.sha(result/f) == p.sha(repo/f)
        assert p.parse_desc(current["lawn-panel"]["desc"])["%VERSION%"] == [new_meta["version"]]
        after_digest = p.sha(result / "medusium.db")
        p.verify_base(site, after_digest)
        retired.write_bytes(b"altered historical manifest")
        rejects(lambda: p.verify_final(args), "changed retained old provenance")
        retired.write_bytes(manifest_before)

        def fixture_fetch(relative, dest):
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(site / relative, dest)
        duplicate = type("Args", (), {"input": str(root / "automatic-duplicate"), "base_db_sha256": "",
            "automatic_run_id": "42", "automatic_head": "a" * 40, "dock_run_id": "", "panel_run_id": "",
            "compositor_run_id": ""})()
        with patch.object(p, "automatic_selection", return_value={"lawn-panel": "42"}), \
             patch.object(p, "fetch", side_effect=fixture_fetch), \
             patch.object(p, "emit_admission") as output, \
             patch.object(p, "download_artifact", side_effect=AssertionError("unexpected redownload")):
            p.prepare(duplicate)
            output.assert_called_once_with(False)
        manual = type("Args", (), {"input": str(root / "manual-duplicate"), "base_db_sha256": after_digest,
            "automatic_run_id": "", "automatic_head": "", "dock_run_id": "", "panel_run_id": "42",
            "compositor_run_id": ""})()
        with patch.object(p, "fetch", side_effect=fixture_fetch):
            rejects(lambda: p.prepare(manual), "same-version manual replay")
        print("Panel upgrade fixture: strict real vercmp, signed old feed, archive/history preservation, unrelated metadata, rollback, replay and tamper rejection passed.")
        if follow_dock:
            test_dock_after_panel(root, site, base, home, fingerprint, follow_repeat, follow_again, follow_compositor)


def test_dock_after_panel(root, panel_site, historical_base, home, fingerprint, follow_repeat=False, follow_again=False, follow_compositor=False):
    """A second real repo-add promotion must carry the existing retired
    Panel byte-for-byte. The old Panel feed is no longer an admitted base.
    Synthetic Dock metadata exercises the strict native receipt policy and
    retirement lane independently of the later exact production bytes.
    """
    prep = root / "dock-input"
    prep.mkdir()
    base = prep / "base"
    shutil.copytree(panel_site, base)
    repo = base / "x86_64"
    previous = copy.deepcopy(p.LAWN["lawn-dock"])
    old_archive = repo / p.filename("lawn-dock")
    manifest = repo / "lawn-provenance.json"
    record = {"previous": previous, "base_db_sha256": p.sha(repo / "medusium.db"),
              "base_files_sha256": p.sha(repo / "medusium.files"),
              "base_provenance_sha256": p.sha(manifest),
              "base_provenance_signature_sha256": p.sha(Path(str(manifest) + ".sig")),
              "archive_sha256": p.sha(old_archive),
              "archive_signature_sha256": p.sha(Path(str(old_archive) + ".sig"))}
    p.PLAN["dock_upgrade"] = record
    p.PLAN["active_upgrade"] = "lawn-dock"
    new_meta = {**previous, "source": "d" * 40, "version": "0.1.0.r3.dddddddddddd-1", "build_head": "d" * 40,
                "native": {"gpui_archive_sha256": "1" * 64, "gpui_patch_sha256": "2" * 64,
                           "cargo_lock_sha256": "3" * 64,
                           "artwork_manifest_sha256": hashlib.sha256(b"synthetic notice\n").hexdigest(),
                           "notices": {file: hashlib.sha256(b"synthetic notice\n").hexdigest() for file in p.DOCK_NOTICES}}}
    p.LAWN["lawn-dock"] = p.PACKAGES["lawn-dock"] = new_meta
    p.validate_transition("lawn-dock")
    with patch.dict(new_meta, {"version": "0.1.0.r1.dddddddddddd-1"}):
        rejects(lambda: p.validate_transition("lawn-dock"), "Dock rollback version")
    with patch.dict(new_meta, {"version": previous["version"]}):
        rejects(lambda: p.validate_transition("lawn-dock"), "Dock same version")
    with patch.dict(new_meta, {"source": previous["source"]}):
        rejects(lambda: p.validate_transition("lawn-dock"), "Dock replayed source")
    digest = record["base_db_sha256"]
    old_catalog = p.base_catalog(digest)
    old, oldfiles, prior = p.verify_base(base, digest)
    assert p.retired_names(old_catalog) == ("lawn-panel",)
    assert p.upgrading_component(p.PLAN["panel_upgrade"]["base_db_sha256"]) is None
    rejects(lambda: p.verify_base(historical_base, p.PLAN["panel_upgrade"]["base_db_sha256"]),
            "retired Panel transition must not be replayed during Dock upgrade")
    with patch.dict(record, {"base_db_sha256": "0" * 64}):
        rejects(lambda: p.verify_base(base, digest), "unapproved current Dock base")
    panel_paths = p.retired_paths("lawn-panel")
    panel_record = p.retired_record("lawn-panel")
    panel_hashes = {relative: p.sha(repo / relative) for relative in panel_paths}
    missing = repo / panel_paths[-1]
    original = missing.read_bytes()
    missing.unlink()
    rejects(lambda: p.verify_base(base, digest), "missing previously retired Panel evidence")
    missing.write_bytes(original)
    old_manifest_bytes = manifest.read_bytes()
    old_manifest_sig = Path(str(manifest) + ".sig").read_bytes()
    changed = json.loads(old_manifest_bytes)
    changed["unexpected_change"] = True
    manifest.write_text(json.dumps(changed))
    sign(home, fingerprint, manifest)
    rejects(lambda: p.verify_base(base, digest), "changed signed current provenance")
    manifest.write_bytes(old_manifest_bytes)
    Path(str(manifest) + ".sig").write_bytes(old_manifest_sig)
    # Independently reject malformed native Dock archives even when every
    # source and version string is correct. No signer executes their program.
    malformed = root / "dock-malformed"
    malformed.mkdir()
    def negative(label, change):
        path = malformed / p.filename("lawn-dock")
        make_package(path, "lawn-dock", change)
        rejects(lambda: p.verify_package(path, "lawn-dock"), label)
        path.unlink()
    executable = "usr/bin/lawn-dock"
    negative("missing Dock executable", lambda f, m, t: f.pop(executable))
    negative("Dock setuid", lambda f, m, t: m.update({executable: 0o4755}))
    negative("Dock foreign install path", lambda f, m, t: f.update({"etc/xdg/autostart/foreign.desktop": b"not allowed"}))
    negative("Dock symlink executable", lambda f, m, t: t.update({executable: tarfile.SYMTYPE}))
    negative("Dock non-ELF executable", lambda f, m, t: f.update({executable: b"invalid executable"}))
    negative("Dock forged runtime dependency", lambda f, m, t: f.update({".PKGINFO": f[".PKGINFO"] + b"depend = libpipewire\n"}))
    negative("Dock omitted Apache license", lambda f, m, t: f.update({".PKGINFO": f[".PKGINFO"].replace(b"license = Apache-2.0\n", b"")}))
    negative("Dock package replacement", lambda f, m, t: f.update({".PKGINFO": f[".PKGINFO"] + b"replaces = lawn-panel\n"}))
    negative("Dock altered artwork evidence", lambda f, m, t: f.update({"usr/share/licenses/lawn-dock/artwork/source-manifest.tsv": b"forged source"}))
    negative("Dock missing Chromium notice", lambda f, m, t: f.pop("usr/share/licenses/lawn-dock/LICENSES/Chromium-BSD.txt"))
    negative("Dock missing source Apache patch notice", lambda f, m, t: f.pop("usr/share/licenses/lawn-dock/LICENSES/GPUI-Apache-2.0.txt"))
    negative("Dock missing official GPUI archive notice", lambda f, m, t: f.pop("usr/share/licenses/lawn-dock/gpui-fast-linux/LICENSE"))
    negative("Dock missing locale", lambda f, m, t: f.pop("usr/share/lawn-dock/locale/ru/LC_MESSAGES/cutefish-framework.mo"))
    with patch.dict(new_meta, {"native": {}}):
        rejects(lambda: p.validate_transition("lawn-dock"), "Dock missing native policy")
    selected = {"lawn-dock": make_candidate(prep, "lawn-dock")}
    selection = {"base_db_sha256": digest, "selected": selected}
    (prep / "selection.json").write_text(json.dumps(selection))
    with patch.dict(selected, {"lawn-panel": prior["lawn-panel"]}):
        (prep / "selection.json").write_text(json.dumps(selection))
        rejects(lambda: p.prepared(prep), "Dock upgrade cannot replace current Panel")
    (prep / "selection.json").write_text(json.dumps(selection))
    site = root / "dock-site"
    args = type("Args", (), {"input": str(prep), "site": str(site)})()
    os.environ["GITHUB_SHA"] = "d" * 40
    p.stage(args)
    result = site / "x86_64"
    for relative, expected in panel_hashes.items(): p.check_sha(result / relative, expected)
    dock_history = result / p.retired_prefix("lawn-dock") / "lawn-provenance.json"
    assert dock_history.read_bytes() == old_manifest_bytes
    assert (Path(str(dock_history) + ".sig").read_bytes() == old_manifest_sig)
    current_archive = result / p.filename("lawn-dock")
    sign(home, fingerprint, current_archive)
    repo_add(result, current_archive.name)
    alias_and_sign(result, home, fingerprint)
    sign(home, fingerprint, result / "lawn-provenance.json")
    for alias in ("medusium.db", "medusium.files"):
        shutil.copyfile(result / (alias + ".sig"), result / (alias + ".tar.gz.sig"))
    p.verify_final(args)
    after = p.sha(result / "medusium.db")
    current, currentfiles, currentprov = p.verify_base(site, after)
    for name in old:
        if name != "lawn-dock":
            assert current[name] == old[name] and currentfiles[name] == oldfiles[name]
        previous_archive = p.filename(name, old_catalog)
        for f in (previous_archive, previous_archive + ".sig"):
            assert p.sha(result / f) == p.sha(repo / f)
    current_manifest = json.loads((result / "lawn-provenance.json").read_text())
    assert current_manifest["retired_panel"] == panel_record
    assert current_manifest["retired_dock"] == p.retired_record("lawn-dock")
    assert currentprov["lawn-panel"] == prior["lawn-panel"]
    for relative, expected in panel_hashes.items(): p.check_sha(result / relative, expected)
    damaged = result / panel_paths[-1]
    original = damaged.read_bytes()
    damaged.write_bytes(b"tampered retired Panel evidence")
    rejects(lambda: p.verify_final(args), "lost or changed prior Panel history after Dock upgrade")
    damaged.write_bytes(original)
    original = dock_history.read_bytes()
    dock_history.write_bytes(b"tampered retired Dock provenance")
    rejects(lambda: p.verify_final(args), "changed new Dock history")
    dock_history.write_bytes(original)

    def fixture_fetch(relative, dest):
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(site / relative, dest)
    duplicate = type("Args", (), {"input": str(root / "dock-automatic-duplicate"), "base_db_sha256": "",
        "automatic_run_id": "43", "automatic_head": "d" * 40, "dock_run_id": "", "panel_run_id": "", "compositor_run_id": ""})()
    with patch.object(p, "automatic_selection", return_value={"lawn-dock": "43", "lawn-panel": "43"}), \
         patch.object(p, "fetch", side_effect=fixture_fetch), \
         patch.object(p, "emit_admission") as output, \
         patch.object(p, "download_artifact", side_effect=AssertionError("unexpected redownload")):
        p.prepare(duplicate)
        output.assert_called_once_with(False)
    manual = type("Args", (), {"input": str(root / "dock-manual-duplicate"), "base_db_sha256": after,
        "automatic_run_id": "", "automatic_head": "", "dock_run_id": "43", "panel_run_id": "", "compositor_run_id": ""})()
    with patch.object(p, "fetch", side_effect=fixture_fetch):
        rejects(lambda: p.prepare(manual), "same Dock version manual replay")
    print("Sequential Dock upgrade fixture: actual repo-add/vercmp, exact active transition, retained Panel history, Dock retirement, stale feed/replay and tamper checks passed.")
    if follow_repeat:
        test_panel_after_dock(root, site, panel_site, historical_base, home, fingerprint, follow_again=follow_again, follow_compositor=follow_compositor)


def test_panel_after_dock(root, dock_site, panel_site, historical_base, home, fingerprint, follow_again=False, generation=21, follow_compositor=False):
    """Successive real repo-add/vercmp promotions must append each retired
    Panel generation while preserving all signed earlier Panel/Dock history."""
    assert generation in (21, 22)
    synthetic = "e" if generation == 21 else "f"
    prep = root / f"repeat-panel-r{generation}-input"
    prep.mkdir()
    base = prep / "base"
    shutil.copytree(dock_site, base)
    repo = base / "x86_64"
    previous = copy.deepcopy(p.LAWN["lawn-panel"])
    old_archive = repo / p.filename("lawn-panel")
    manifest = repo / "lawn-provenance.json"
    digest = p.sha(repo / "medusium.db")
    transition = f"lawn-panel-r{generation}"
    record = {"previous": previous, "base_db_sha256": digest,
              "base_files_sha256": p.sha(repo / "medusium.files"),
              "base_provenance_sha256": p.sha(manifest),
              "base_provenance_signature_sha256": p.sha(Path(str(manifest) + ".sig")),
              "archive_sha256": p.sha(old_archive),
              "archive_signature_sha256": p.sha(Path(str(old_archive) + ".sig"))}
    earlier_generations = tuple(p.upgrades())
    p.PLAN.setdefault("subsequent_upgrades", {})[transition] = record
    p.PLAN["active_upgrade"] = transition
    new_meta = {**previous, "source": synthetic * 40, "version": f"0.1.0.r{generation + 1}.{synthetic * 12}-1", "build_head": synthetic * 40,
                "native": {**previous["native"], "gpui_patch_sha256": "4" * 64, "cargo_lock_sha256": "5" * 64}}
    p.LAWN["lawn-panel"] = p.PACKAGES["lawn-panel"] = new_meta
    p.validate_transition(transition)
    assert p.upgrading_transition(digest) == transition and p.upgrading_component(digest) == "lawn-panel"
    old_catalog = p.base_catalog(digest)
    assert p.retired_names(old_catalog) == earlier_generations
    assert p.retired_names(p.PACKAGES) == (*earlier_generations, transition)
    for prior_generation in earlier_generations:
        prior_plan = p.upgrades()[prior_generation]
        assert p.upgrading_transition(prior_plan["base_db_sha256"]) is None
        if p.component_for(prior_generation) == "lawn-panel":
            with patch.dict(new_meta, {"source": prior_plan["previous"]["source"]}):
                rejects(lambda: p.validate_transition(transition), "retired generation source replay")
    rejects(lambda: p.verify_base(historical_base, p.PLAN["panel_upgrade"]["base_db_sha256"]), "first Panel base rollback")
    rejects(lambda: p.verify_base(panel_site, p.PLAN["dock_upgrade"]["base_db_sha256"]), "pre-Dock base rollback")
    with patch.dict(new_meta, {"version": f"0.1.0.r20.{synthetic * 12}-1"}):
        rejects(lambda: p.validate_transition(transition), "repeat Panel version rollback")
    with patch.dict(new_meta, {"version": previous["version"]}):
        rejects(lambda: p.validate_transition(transition), "repeat Panel same version")
    with patch.dict(new_meta, {"source": previous["source"]}):
        rejects(lambda: p.validate_transition(transition), "repeat Panel previous source replay")
    with patch.dict(p.PLAN["subsequent_upgrades"], {f"lawn-panel-r{generation + 1}": record}):
        rejects(p.upgrades, "mismatched generation ID")
    with patch.dict(record, {"base_db_sha256": p.PLAN["dock_upgrade"]["base_db_sha256"]}):
        rejects(p.upgrades, "duplicate base digest")
    old, oldfiles, prior = p.verify_base(base, digest)
    historical = {r: p.sha(repo / r) for name in p.retired_names(old_catalog) for r in p.retired_paths(name)}
    original_manifest = manifest.read_bytes()
    original_signature = Path(str(manifest) + ".sig").read_bytes()
    for generation_name in p.retired_names(old_catalog):
        r = repo / p.retired_paths(generation_name)[-1]
        original = r.read_bytes()
        r.write_bytes(b"tampered prior retirement")
        rejects(lambda: p.verify_base(base, digest), f"changed prior {generation_name} evidence")
        r.write_bytes(original)
    # The exact prior signed manifest, not just its live package entries,
    # is required. A newly signed rewritten history still fails admission.
    changed = json.loads(original_manifest)
    del changed["retired_panel"]
    manifest.write_text(json.dumps(changed))
    sign(home, fingerprint, manifest)
    rejects(lambda: p.verify_base(base, digest), "removed first Panel history")
    manifest.write_bytes(original_manifest)
    Path(str(manifest) + ".sig").write_bytes(original_signature)
    selected = {"lawn-panel": make_candidate(prep, "lawn-panel")}
    selection = {"base_db_sha256": digest, "selected": selected}
    (prep / "selection.json").write_text(json.dumps(selection))
    with patch.dict(selected, {"lawn-dock": prior["lawn-dock"]}):
        (prep / "selection.json").write_text(json.dumps(selection))
        rejects(lambda: p.prepared(prep), "repeat Panel may not replace Dock")
    (prep / "selection.json").write_text(json.dumps(selection))
    site = root / f"repeat-panel-r{generation}-site"
    args = type("Args", (), {"input": str(prep), "site": str(site)})()
    os.environ["GITHUB_SHA"] = synthetic * 40
    p.stage(args)
    result = site / "x86_64"
    for relative, expected in historical.items(): p.check_sha(result / relative, expected)
    current_history = result / p.retired_prefix(transition) / "lawn-provenance.json"
    assert current_history.read_bytes() == original_manifest
    assert Path(str(current_history) + ".sig").read_bytes() == original_signature
    current_archive = result / p.filename("lawn-panel")
    sign(home, fingerprint, current_archive)
    repo_add(result, current_archive.name)
    alias_and_sign(result, home, fingerprint)
    sign(home, fingerprint, result / "lawn-provenance.json")
    for alias in ("medusium.db", "medusium.files"):
        shutil.copyfile(result / (alias + ".sig"), result / (alias + ".tar.gz.sig"))
    p.verify_final(args)
    after = p.sha(result / "medusium.db")
    db, files, provenance = p.verify_base(site, after)
    for name in old:
        if name != "lawn-panel":
            assert db[name] == old[name] and files[name] == oldfiles[name]
            if name in prior: assert provenance[name] == prior[name]
        for f in (p.filename(name, old_catalog), p.filename(name, old_catalog) + ".sig"):
            p.check_sha(result/f, p.sha(repo/f))
    final_manifest = json.loads((result / "lawn-provenance.json").read_text())
    assert {k:v for k,v in final_manifest.items() if k.startswith("retired_")} == p.retired_fields(p.PACKAGES)
    for generation_name in earlier_generations:
        key = p.retired_key(generation_name)
        assert final_manifest[key] == json.loads(original_manifest)[key]
    assert final_manifest[p.retired_key(transition)] == p.retired_record(transition)
    for generation_name in p.retired_names(p.PACKAGES):
        r = result / p.retired_paths(generation_name)[-1]
        original = r.read_bytes()
        r.unlink()
        rejects(lambda: p.verify_final(args), f"lost {generation_name} history on final feed")
        r.write_bytes(original)
    for relative, expected in historical.items(): p.check_sha(result / relative, expected)
    def fixture_fetch(relative, dest):
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(site / relative, dest)
    duplicate = type("Args", (), {"input": str(root / f"repeat-panel-r{generation}-automatic-duplicate"), "base_db_sha256": "",
        "automatic_run_id": "44", "automatic_head": synthetic * 40, "dock_run_id": "", "panel_run_id": "", "compositor_run_id": ""})()
    with patch.object(p, "automatic_selection", return_value={"lawn-dock": "44", "lawn-panel": "44"}), \
         patch.object(p, "fetch", side_effect=fixture_fetch), \
         patch.object(p, "emit_admission") as output, \
         patch.object(p, "download_artifact", side_effect=AssertionError("unexpected redownload")):
        p.prepare(duplicate)
        output.assert_called_once_with(False)
    manual = type("Args", (), {"input": str(root / f"repeat-panel-r{generation}-manual-duplicate"), "base_db_sha256": after,
        "automatic_run_id": "", "automatic_head": "", "dock_run_id": "", "panel_run_id": "44", "compositor_run_id": ""})()
    with patch.object(p, "fetch", side_effect=fixture_fetch):
        rejects(lambda: p.prepare(manual), "same repeat Panel version manual replay")
    print(f"Repeated Panel r{generation} -> r{generation + 1} upgrade fixture: {len(p.retired_names(p.PACKAGES))} retirement generations immutable, exact base, no old-source/version replay, real repo-add/vercmp/signed final feed passed.")
    if follow_again:
        test_panel_after_dock(root, site, panel_site, historical_base, home, fingerprint, generation=generation + 1, follow_compositor=follow_compositor)
    elif follow_compositor:
        test_compositor_after_panel(root, site, home, fingerprint)


def test_compositor_after_panel(root, panel_site, home, fingerprint, generation=0):
    vulkan = generation >= 1
    synthetic = str(9 - generation)
    label = f"compositor-r{generation + 1}"
    prep = root / f"{label}-input"
    prep.mkdir()
    base = prep / "base"
    shutil.copytree(panel_site, base)
    repo = base / "x86_64"
    name = "lawn-compositor"
    transition = f"{name}-r{generation}" if vulkan else name
    previous = copy.deepcopy(p.LAWN[name])
    archive = repo / p.filename(name)
    manifest = repo / "lawn-provenance.json"
    digest = p.sha(repo / "medusium.db")
    record = {"previous": previous, "base_db_sha256": digest,
              "base_files_sha256": p.sha(repo / "medusium.files"),
              "base_provenance_sha256": p.sha(manifest),
              "base_provenance_signature_sha256": p.sha(Path(str(manifest) + ".sig")),
              "archive_sha256": p.sha(archive),
              "archive_signature_sha256": p.sha(Path(str(archive) + ".sig"))}
    if vulkan:
        p.PLAN.setdefault("subsequent_upgrades", {})[transition] = record
    else:
        p.PLAN["compositor_upgrade"] = record
    p.PLAN["active_upgrade"] = transition
    new_meta = {**previous, "source": synthetic * 40,
                "version": f"0.1.1.r{generation + 1}.{synthetic * 12}-1",
                "build_head": synthetic * 40}
    new_meta["compositor"] = fixture_compositor_policy(new_meta, vulkan)
    p.LAWN[name] = p.PACKAGES[name] = new_meta
    p.validate_transition(transition)
    assert p.upgrading_transition(digest) == transition
    for historical_transition, upgrade in p.upgrades().items():
        if historical_transition != transition:
            assert not p.upgrading_transition(upgrade["base_db_sha256"])
    for wrong in (previous["version"], f"0.1.0.r1.{synthetic * 12}-1", "0.1.1.r1.aaaaaaaaaaaa-1"):
        with patch.dict(new_meta, {"version": wrong}):
            rejects(lambda: p.validate_transition(transition), "non-monotone or source-unbound compositor version")
    with patch.dict(new_meta, {"source": previous["source"]}):
        rejects(lambda: p.validate_transition(transition), "compositor source replay")
    if vulkan:
        for old_id, old_plan in p.upgrades().items():
            if p.component_for(old_id) == name:
                with patch.dict(new_meta, {"source": old_plan["previous"]["source"]}):
                    rejects(lambda: p.validate_transition(transition), "older compositor source replay")

    old_catalog = p.base_catalog(digest)
    expected_history = {"lawn-panel", "lawn-dock", "lawn-panel-r21", "lawn-panel-r22"}
    if vulkan:
        expected_history.add("lawn-compositor")
        expected_history.update(f"lawn-compositor-r{i}" for i in range(1, generation))
    assert set(p.retired_names(old_catalog)) == expected_history
    old, oldfiles, prior = p.verify_base(base, digest)
    historical = {r: p.sha(repo / r) for generation in p.retired_names(old_catalog) for r in p.retired_paths(generation)}
    selected = {name: make_candidate(prep, name)}
    folder = prep / "incoming" / name
    pkg = folder / p.filename(name)
    sums = folder / "SHA256SUMS"
    valid = pkg.read_bytes(), sums.read_bytes()
    def negative(label, mutate):
        pkg.unlink()
        make_package(pkg, name, mutate)
        sums.write_text(f"{p.sha(pkg)}  ./{pkg.name}\n")
        rejects(lambda: p.validate_artifact(folder, name, selected[name]), label)
        pkg.write_bytes(valid[0])
        sums.write_bytes(valid[1])
    helper = "usr/libexec/lawn-compositor/cutefish-auth-helper"
    negative("missing helper", lambda f,m,t: f.pop(helper))
    negative("setuid helper", lambda f,m,t: m.update({helper: 0o4755}))
    negative("unexpected install script", lambda f,m,t: f.update({".INSTALL": b"unapproved"}))
    negative("xauth still required", lambda f,m,t: f.update({".PKGINFO": f[".PKGINFO"] + b"depend = xorg-xauth\n"}))
    negative("wrong license", lambda f,m,t: f.update({".PKGINFO": f[".PKGINFO"].replace(b"license = APSL-2.0\n", b"")}))
    negative("foreign symlink", lambda f,m,t: t.update({helper: tarfile.SYMTYPE}))
    negative("unsafe desktop exec", lambda f,m,t: f.update({"usr/share/lawn-compositor/applications/cutefish-screenshot.desktop":
             f["usr/share/lawn-compositor/applications/cutefish-screenshot.desktop"].replace(b"Exec=", b"Exec=/bin/false #")}))
    negative("incomplete stage manifest", lambda f,m,t: f.update({p.COMPOSITOR_FILE_SUMS: b"0"*64 + b"  ./fake\n"}))
    def mutate_protocol(f,m,t):
        path = "usr/share/licenses/lawn-compositor/lawn-status-host-v1.xml"
        before = hashlib.sha256(f[path]).hexdigest().encode()
        f[path] = b"rewritten protocol"
        f[p.COMPOSITOR_FILE_SUMS] = f[p.COMPOSITOR_FILE_SUMS].replace(before, hashlib.sha256(f[path]).hexdigest().encode())
    negative("changed fixed source even with recomputed stage hash", mutate_protocol)
    if vulkan:
        negative("Vulkan session absent", lambda f,m,t: f.pop(p.COMPOSITOR_VULKAN_DESKTOP))
        negative("Vulkan session wrong Exec", lambda f,m,t: f.update({p.COMPOSITOR_VULKAN_DESKTOP: b"Exec=/usr/bin/lawn-session --login\n"}))
        negative("Vulkan loader forced as runtime dependency", lambda f,m,t: f.update({".PKGINFO": f[".PKGINFO"] + b"depend = vulkan-icd-loader\n"}))
        negative("Vulkan notice omitted", lambda f,m,t: f.pop("usr/share/licenses/lawn-compositor/" + next(iter(p.COMPOSITOR_VULKAN_NOTICES.values()))[0]))
        proof = folder / "vulkan-package-smoke.txt"
        saved_proof = proof.read_bytes()
        proof.write_text("default only\n")
        rejects(lambda: p.validate_artifact(folder, name, selected[name]), "missing real Vulkan smoke qualification")
        proof.write_bytes(saved_proof)

    receipt = folder / "compositor-build-receipt.tsv"
    saved = receipt.read_bytes()
    receipt.write_bytes(saved+b"extra\tvalue\n")
    rejects(lambda: p.validate_artifact(folder, name, selected[name]), "changed source receipt")
    receipt.write_bytes(saved)
    selection = {"base_db_sha256": digest, "selected": selected}
    (prep/"selection.json").write_text(json.dumps(selection))
    with patch.dict(selected, {"lawn-panel": prior["lawn-panel"]}):
        (prep/"selection.json").write_text(json.dumps(selection))
        rejects(lambda: p.prepared(prep), "compositor transition cannot replace Panel")
    (prep/"selection.json").write_text(json.dumps(selection))
    site = root / f"{label}-site"
    args = type("Args", (), {"input": str(prep), "site": str(site)})()
    os.environ["GITHUB_SHA"] = synthetic * 40
    p.stage(args)
    result = site / "x86_64"
    new = result / p.filename(name)
    sign(home, fingerprint, new)
    repo_add(result, new.name)
    alias_and_sign(result, home, fingerprint)
    sign(home, fingerprint, result/"lawn-provenance.json")
    for alias in ("medusium.db", "medusium.files"):
        shutil.copyfile(result/(alias+".sig"), result/(alias+".tar.gz.sig"))
    p.verify_final(args)
    after = p.sha(result/"medusium.db")
    db, files, provenance = p.verify_base(site, after)
    for component in old:
        if component != name:
            assert db[component] == old[component] and files[component] == oldfiles[component]
            if component in prior: assert provenance[component] == prior[component]
        for f in (p.filename(component, old_catalog), p.filename(component, old_catalog)+".sig"):
            p.check_sha(result/f, p.sha(repo/f))
    for relative, expected in historical.items(): p.check_sha(result/relative, expected)
    retired = p.retired_prefix(transition)
    p.check_sha(result/retired/"lawn-provenance.json", p.sha(manifest))
    p.check_sha(result/retired/"lawn-provenance.json.sig", p.sha(Path(str(manifest)+".sig")))
    assert json.loads((result/"lawn-provenance.json").read_text())[p.retired_key(transition)] == p.retired_record(transition)
    for generation_name in p.retired_names(p.PACKAGES):
        relative = result / p.retired_paths(generation_name)[-1]
        original = relative.read_bytes()
        relative.unlink()
        rejects(lambda: p.verify_final(args), f"lost {generation_name} history")
        relative.write_bytes(original)
    def fixture_fetch(relative, dest):
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(site/relative, dest)
    duplicate = type("Args", (), {"input": str(root/f"{label}-auto-duplicate"), "base_db_sha256": "",
        "automatic_run_id": "45", "automatic_head": synthetic * 40, "dock_run_id": "", "panel_run_id": "", "compositor_run_id": ""})()
    with patch.object(p, "automatic_selection", return_value={name: "45"}), \
         patch.object(p, "fetch", side_effect=fixture_fetch), \
         patch.object(p, "emit_admission") as output, \
         patch.object(p, "download_artifact", side_effect=AssertionError("unexpected redownload")):
        p.prepare(duplicate)
        output.assert_called_once_with(False)
    manual = type("Args", (), {"input": str(root/f"{label}-manual-duplicate"), "base_db_sha256": after,
        "automatic_run_id": "", "automatic_head": "", "dock_run_id": "", "panel_run_id": "", "compositor_run_id": "45"})()
    with patch.object(p, "fetch", side_effect=fixture_fetch):
        rejects(lambda: p.prepare(manual), "same compositor version manual replay")
    print(f"Compositor r{generation + 1} fixture: strict native envelope and receipt, real vercmp/repo-add, {len(p.retired_names(p.PACKAGES))} immutable retirement generations, unchanged active shell and Bundle, rollback/replay/tamper rejection passed.")
    if not vulkan:
        fixture_notices = {key: (name, hashlib.sha256(("synthetic " + name + "\n").encode()).hexdigest())
                           for key, (name, _) in p.COMPOSITOR_VULKAN_NOTICES.items()}
        with patch.object(p, "COMPOSITOR_VULKAN_NOTICES", fixture_notices):
            test_compositor_after_panel(root, site, home, fingerprint, generation=1)
    elif generation < 3:
        test_compositor_after_panel(root, site, home, fingerprint, generation=generation + 1)



def test_source_qualification_gate():
    # Cheap test of the public status gate; no GitHub access or source tests.
    import runpy
    gate = runpy.run_path(str(Path(__file__).with_name("wait-lawn-source-qualification.py")))
    source = "1" * 40
    config = {"source": source, "validation_run_id": 41, "vulkan_run_id": 42, "native_vm_run_id": 43}
    gate["validate_config"](config, source)
    for vm_id in (0, 41, 42, None):
        with patch.dict(config, {"native_vm_run_id": vm_id}):
            rejects(lambda: gate["validate_config"](config, source), "unqualified/duplicate VM pin")
    def run(run_id, path, event="push"):
        return {"id": run_id, "head_sha": source, "head_branch": "main", "path": path,
                "event": event, "head_repository": {"full_name": gate["REPO"]},
                "status": "completed", "conclusion": "success"}
    runs = {41: run(41, gate["VALIDATE"]), 42: run(42, gate["VULKAN"])}
    vm = run(43, gate["VM"], "workflow_run")
    vm["display_title"] = "Lawn VM from validation 41"
    runs[43] = vm
    artifacts = {
        41: [f"validation-evidence-{source}", f"lawn-session-stage-{source}"],
        42: [f"vulkan-offscreen-evidence-{source}"],
        43: [f"native-vm-evidence-{source}"],
    }
    def get(path):
        if path.startswith("actions/workflows/"):
            raise AssertionError("unexpected public workflow run listing")
        if path.endswith("/artifacts?per_page=100"):
            run_id = int(path.split("/")[2])
            return {"artifacts": [{"name": name, "id": run_id * 10 + i,
                                   "expired": False, "size_in_bytes": 123}
                                  for i, name in enumerate(artifacts[run_id])]}
        return runs[int(path.rsplit("/", 1)[-1])]
    verify = lambda: gate["qualification"](config, get, {})
    assert verify()["native_vm"]["run_id"] == 43
    with patch.dict(runs[41], {"head_sha": "2" * 40}):
        rejects(verify, "different source CI head")
    with patch.dict(runs[42], {"conclusion": "failure"}):
        rejects(verify, "failed Vulkan source CI")
    with patch.dict(runs[42], {"status": "in_progress", "conclusion": None}):
        assert verify() is None
    with patch.dict(vm, {"display_title": "Lawn VM from validation 99"}):
        rejects(verify, "different ordinary validation origin")
    with patch.dict(vm, {"conclusion": "failure"}):
        rejects(verify, "failed VM source CI")
    with patch.dict(vm, {"status": "in_progress", "conclusion": None}):
        assert verify() is None
    with patch.dict(vm, {"head_branch": "preview"}):
        rejects(verify, "non-main VM head")
    with patch.dict(artifacts, {43: []}):
        assert verify() is None  # successful-but-skipped VM has no real evidence
    with patch.dict(vm, {"head_sha": "2" * 40}):
        rejects(verify, "different VM source head")
    with patch.dict(vm, {"id": 44}):
        rejects(verify, "different VM run ID")
    print("Source gate: exact successful ordinary/Vulkan/real VM artifacts required; stale, failed, skipped and pending denied.")


def test_settings_payload():
    # Data-only package fixture: exact Settings desktop, executable, notices
    # and source receipts; executable content is a synthetic ELF header.
    name="lawn-settings"
    notice=hashlib.sha256(b"synthetic notice\n").hexdigest()
    meta={"version":"0.1.0.r1.aaaaaaaaaaaa-1","source":"a"*40,"toolkit":"b"*40,"framework":"c"*40,
          "native":{"cargo_lock_sha256":"d"*64,"desktop_sha256":hashlib.sha256(b"synthetic payload\n").hexdigest(),
                    "notices":{n:notice for n in p.SETTINGS_NOTICES}}}
    with tempfile.TemporaryDirectory() as tmp, patch.dict(p.PACKAGES,{name:meta}):
        pkg=Path(tmp)/p.filename(name)
        make_package(pkg,name)
        p.verify_package(pkg,name)
        pkg.unlink()
        make_package(pkg,name,lambda f,m,t:f.update({p.SETTINGS_DESKTOP:b"forged desktop"}))
        rejects(lambda:p.verify_package(pkg,name),"Settings modified desktop")
        pkg.unlink()
        make_package(pkg,name,lambda f,m,t:f.update({"usr/bin/cutefish-settings":b"unexpected alias"}))
        rejects(lambda:p.verify_package(pkg,name),"Settings unrelated executable")
    print("Settings package fixture: exact native receipt, desktop and license payload, altered desktop/alias denied.")


def main():
    test_source_qualification_gate()
    test_settings_payload()
    # Earlier signed-history fixtures represent the pre-Settings catalog.
    p.PLAN.pop("initial_settings_base",None)
    p.LAWN.pop("lawn-settings",None)
    p.PACKAGES.pop("lawn-settings",None)
    # Existing additive fixtures still run unchanged. Dedicated migration
    # fixture below supplies its own exact pre-upgrade feed and signatures.
    approved = p.PLAN.pop("panel_upgrade", None)
    approved_dock = p.PLAN.pop("dock_upgrade", None)
    p.PLAN.pop("active_upgrade", None)
    approved_repeat = p.PLAN.pop("subsequent_upgrades", None)
    if approved_repeat is not None:
        approved_repeat = {k:v for k,v in approved_repeat.items() if not k.startswith("lawn-settings-")}
    approved_compositor = p.PLAN.pop("compositor_upgrade", None)
    if approved_compositor:
        previous_compositor = copy.deepcopy(approved_compositor["previous"])
        p.LAWN["lawn-compositor"] = p.PACKAGES["lawn-compositor"] = previous_compositor
    if approved_repeat:
        previous_panel = copy.deepcopy(approved_repeat["lawn-panel-r21"]["previous"])
        p.LAWN["lawn-panel"] = p.PACKAGES["lawn-panel"] = previous_panel
    if approved_dock:
        # Additive and first Panel fixture must begin with the original Dock,
        # not the later production source or native receipt placeholders.
        previous = copy.deepcopy(approved_dock["previous"])
        p.LAWN["lawn-dock"] = p.PACKAGES["lawn-dock"] = previous
    support_original = p.HERE
    test_automatic_selection()
    published = len(sys.argv)==3 and sys.argv[1]=="--published-fixture"
    require_args = published or len(sys.argv)==1
    if not require_args:
        raise SystemExit("usage: test-promotion.py [--published-fixture DIR]")
    with tempfile.TemporaryDirectory(prefix="medusium-promotion-test-") as tmp:
        root = Path(tmp)
        prep = root/"input"
        prep.mkdir()
        base = prep/"base"
        support = root/"support"/"ci"
        support.mkdir(parents=True)
        shutil.copyfile(p.HERE/"index.html", support/"index.html")
        shutil.copyfile(p.HERE.parent/"install.sh", support.parent/"install.sh")
        if published:
            shutil.copytree(Path(sys.argv[2]), base)
            shutil.copyfile(base/"medusium-key.asc", support/"medusium-key.asc")
        else:
            home, fingerprint = make_signed_base(base, support, root)
        p.HERE = support
        digest = p.sha(base/"x86_64/medusium.db")
        old, oldfiles, prior = p.verify_base(base, digest)
        assert set(old) == {"bundle-portal"} and not prior
        rejects(lambda: p.verify_base(base, "0"*64), "wrong live DB SHA")
        info = make_candidate(prep, "lawn-dock")
        selected = {"lawn-dock": info}
        selection = {"base_db_sha256": digest, "selected": selected}
        (prep/"selection.json").write_text(json.dumps(selection))
        artifact = prep/"incoming/lawn-dock"
        qual = artifact/"QUALIFICATION.txt"
        before = qual.read_bytes()
        qual.write_bytes(b"NOT A CHECKED PREVIEW\n")
        rejects(lambda: p.prepared(prep), "qualification changed")
        qual.write_bytes(before)
        tsv = artifact/"source-revisions.tsv"
        before = tsv.read_bytes()
        tsv.write_text("different source\n")
        rejects(lambda: p.prepared(prep), "source changed")
        tsv.write_bytes(before)
        archive = artifact/p.filename("lawn-dock")
        with archive.open("ab") as stream:
            stream.write(b"tampered")
        rejects(lambda: p.prepared(prep), "archive checksum changed")
        archive.write_bytes(archive.read_bytes()[:-8])
        extra = artifact/"unexpected.pkg.tar.zst"
        extra.write_bytes(b"not allowed")
        rejects(lambda: p.prepared(prep), "extra package")
        extra.unlink()
        # Exercise immutable ZIP digest rejection AND exact flat path admission.
        zip_path = root/"artifact.zip"
        with zipfile.ZipFile(zip_path,"w") as z:
            for f in artifact.iterdir():
                z.write(f, f.name)
        zip_digest = p.sha(zip_path)
        destination = root/"zip-extracted"
        destination.mkdir()
        def fake_gh(args, stdout, check):
            stdout.write(zip_path.read_bytes())
        with patch.object(p.subprocess, "run", side_effect=fake_gh):
            rejects(lambda: p.download_artifact({**info,"artifact_digest":"sha256:"+"0"*64},"lawn-dock",destination),
                    "wrong immutable ZIP digest")
            p.download_artifact({**info,"artifact_digest":"sha256:"+zip_digest},"lawn-dock",destination)
        assert p.sha(destination/archive.name)==p.sha(archive)
        # Validate staging and preservation, including exact original package signature.
        site = root/"site"
        args = type("Args", (), {"input": str(prep), "site": str(site)})()
        os.environ["GITHUB_SHA"] = "a"*40
        p.stage(args)
        repo = site/"x86_64"
        original = base/"x86_64"
        for f in (p.filename("bundle-portal"), p.filename("bundle-portal")+".sig"):
            assert p.sha(repo/f)==p.sha(original/f)
        assert p.sha(repo/"medusium.db.tar.gz")==digest
        assert p.sha(repo/"medusium.files.tar.gz")==p.sha(original/"medusium.files")
        assert p.sha(site/"install.sh")==p.PLAN["installer_sha256"]
        if not published:
            # Actual repo-add and signature verification with only fixture key.
            new = repo/p.filename("lawn-dock")
            sign(home, fingerprint, new)
            repo_add(repo, new.name)
            alias_and_sign(repo, home, fingerprint)
            sign(home, fingerprint, repo/"lawn-provenance.json")
            for alias in ("medusium.db","medusium.files"):
                shutil.copyfile(repo/(alias+".sig"),repo/(alias+".tar.gz.sig"))
            p.verify_final(args)
            # Verified old metadata cannot disappear or be replaced.
            old_pkg = repo/p.filename("bundle-portal")
            before = old_pkg.read_bytes()
            old_pkg.write_bytes(b"unapproved overwrite")
            rejects(lambda: p.verify_final(args), "old archive replacement")
            old_pkg.write_bytes(before)
            # A second promotion must admit only a different package.
            assert set(p.entries(repo/"medusium.db"))=={"bundle-portal","lawn-dock"}
            # An automatic rerun of the same proven version must not request
            # new artifact bytes or signing; it verifies the live feed then skips.
            duplicate = type("Args", (), {"input": str(root/"automatic-duplicate"),
                "base_db_sha256":"", "automatic_run_id":"42", "automatic_head":"a"*40,
                "dock_run_id":"", "panel_run_id":"", "compositor_run_id":""})()
            def fixture_fetch(relative, dest):
                dest.parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(site/relative,dest)
            with patch.object(p,"automatic_selection",return_value={"lawn-dock":"42"}), \
                 patch.object(p,"fetch",side_effect=fixture_fetch), \
                 patch.object(p,"emit_admission") as output, \
                 patch.object(p,"download_artifact",side_effect=AssertionError("unexpected redownload")):
                p.prepare(duplicate)
                output.assert_called_once_with(False)
            assert not (Path(duplicate.input)/"selection.json").exists()
            print("Promotion fixture: real repo-add, signing, retained feed and automatic duplicate no-op passed.")
        else:
            print("Promotion fixture: live base signatures, admission, immutable ZIP and retained staging passed.")
    if approved and not published:
        test_panel_upgrade(approved, support_original, follow_dock=approved_dock is not None,
                           follow_repeat=approved_repeat is not None, follow_again=bool(approved_repeat and "lawn-panel-r22" in approved_repeat),
                           follow_compositor=approved_compositor is not None)


if __name__ == "__main__":
    main()
