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


def make_package(path, name):
    with tempfile.TemporaryDirectory() as tmp:
        tar = Path(tmp)/"pkg.tar"
        info = (f"pkgname = {name}\npkgbase = {name}\npkgver = {p.PACKAGES[name]['version']}\n"
                "pkgdesc = fixture\nurl = https://example.invalid\nbuilddate = 1\npackager = Fixture\n"
                "size = 16\narch = x86_64\nlicense = MIT\n").encode()
        payload = {".PKGINFO": info, f"usr/bin/{name}": b"synthetic only\n"}
        meta = p.PACKAGES[name]
        if "framework" in meta:
            tsv = f"{name}\t{meta['source']}\nlawn-toolkit\t{meta['toolkit']}\nlawn-framework\t{meta['framework']}\n"
            payload[f"usr/share/{name}/source-revisions.tsv"] = tsv.encode()
        with tarfile.open(tar, "w") as a:
            for filename, data in payload.items():
                member = tarfile.TarInfo(filename)
                member.size = len(data)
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
    (folder/"QUALIFICATION.txt").write_text("UNSIGNED fixture preview\n")
    if "framework" in meta:
        (folder/"source-revisions.tsv").write_text(
            f"{name}\t{meta['source']}\nlawn-toolkit\t{meta['toolkit']}\nlawn-framework\t{meta['framework']}\n")
    else:
        (folder/"lawn-compositor-source.txt").write_text(meta["source"]+"\n")
        (folder/"lawn-toolkit-source.txt").write_text(meta["toolkit"]+"\n")
        (folder/"rust-version.txt").write_text("rustc 1.101.0 fixture\n")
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


def main():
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


if __name__ == "__main__":
    main()
