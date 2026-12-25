#!/usr/bin/env python3
"""Exercise the shipped installer with actual GPG signatures, isolated config
trees and fake package-manager/network commands. Never operate on /etc or
the host's keyring or packages. Only the fixture copy's fixed constants change.
"""
import io
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile

SOURCE = (Path(__file__).resolve().parents[1] / "install.sh").read_text()
SERVER = "https://repo-medusa.github.io/medusium/x86_64"
FIXED_FPR = "B6E785567D738748313CB2E81B6342F65E523832"
ORIGINAL = "[options]\nArchitecture = auto\nSigLevel = Required DatabaseOptional\n[core]\nServer = https://example.invalid/core\n"
SAFE = f"[medusium]\nSigLevel = Required TrustedOnly\nServer = {SERVER}\n"
STUB = r'''#!/usr/bin/env python3
import os, pathlib, sys, re, shutil, subprocess
cmd = pathlib.Path(sys.argv[0]).name
args = sys.argv[1:]
root = pathlib.Path(os.environ["FIXTURE"])
def log(s):
    with (root/"commands").open("a") as f: f.write(s+"\n")
if cmd=="id":
    assert args == ["-u"]; print(0)
elif cmd=="uname":
    assert args == ["-m"]; print(os.environ.get("TEST_ARCH","x86_64"))
elif cmd=="stat":
    if args[:2] == ["-c","%u:%h"]: print("0:"+str(os.stat(args[-1]).st_nlink))
    else: subprocess.run(["/usr/bin/stat", *args],check=True)
elif cmd=="gpgv":
    # Minimal clouds can have gpg but not the gpgv wrapper. This fixture still
    # performs cryptographic verification using the real pinned isolated keyring.
    assert args[0]=="--homedir" and args[2]=="--keyring"
    assert pathlib.Path(args[1]).is_dir()
    sys.exit(subprocess.run(["/usr/bin/gpg","--no-options","--batch","--homedir",args[1],
        "--no-default-keyring","--keyring",args[3],"--verify",*args[4:]]).returncode)
elif cmd=="curl":
    name=args[-1].rsplit("/",1)[-1]
    assert args[-1].startswith("https://repo-medusa.github.io/medusium/")
    assert name in ("medusium-key.asc","medusium.db","medusium.db.sig")
    if name == os.environ.get("FAIL_DOWNLOAD"): sys.exit(22)
    shutil.copy(root/"remote"/name,args[args.index("--output")+1])
elif cmd=="pacman-conf":
    conf=pathlib.Path(args[args.index("--config")+1])
    assert conf.is_relative_to(root), conf
    sections={"options":[]}
    current="options"
    def read(p):
        global current
        for line in p.read_text().splitlines():
            line=line.strip()
            if not line or line.startswith("#"): continue
            if line.startswith("["):
                current=line[1:-1]
                if current in sections and current!="options": sys.exit(1)
                sections.setdefault(current,[])
            elif line.startswith("Include"):
                include=pathlib.Path(line.split("=",1)[1].strip())
                assert include.is_relative_to(root)
                read(include)
            else:
                key,value=map(str.strip,line.split("=",1))
                sections[current].append((key,value))
    read(conf)
    if "--repo-list" in args:
        print("\n".join(k for k in sections if k!="options")); sys.exit()
    field=args[-1]
    if "--repo" not in args:
        assert field=="RootDir"; print("/"); sys.exit()
    repo=args[args.index("--repo")+1]
    if repo not in sections: sys.exit(1)
    values=[v for k,v in sections[repo] if k==field]
    if field=="Usage":
        print("\n".join(values) if values else "Sync\nSearch\nInstall\nUpgrade")
    elif field=="SigLevel":
        values=[v for k,v in sections["options"] if k=="SigLevel"]+values
        sig={"Package":"Required","Database":"Optional"}
        trust={"Package":"TrustedOnly","Database":"TrustedOnly"}
        for v in values:
            for word in v.split():
                categories=["Package","Database"]
                for prefix in categories[:]:
                    if word.startswith(prefix):
                        categories=[prefix]; word=word[len(prefix):]; break
                if word in ("Never","Optional","Required"):
                    for category in categories: sig[category]=word
                elif word in ("TrustedOnly","TrustAll"):
                    for category in categories: trust[category]=word
                else: sys.exit(1)
        print("\n".join(p+sig[p] for p in sig))
        print("\n".join(p+trust[p] for p in trust))
    else: print("\n".join(values))
elif cmd in ("pacman-key","pacman"):
    assert args[0]=="--config" and pathlib.Path(args[1]).is_relative_to(root)
    assert "--noconfirm" not in args
    log(cmd+" "+" ".join(args[2:]))
    if cmd=="pacman":
        assert args[2:]==["-Syu","--needed","medusium/bundle-portal"]
        sys.exit(int(os.environ.get("FAIL_INSTALL","0")))
    assert args[2] in ("--add","--lsign-key")
    if args[2]=="--lsign-key":
        assert args[3]==os.environ["TEST_FPR"]
        sys.exit(int(os.environ.get("FAIL_LSIGN","0")))
else: raise AssertionError(cmd)
'''
KEY_GPG = ["gpg", "--no-options", "--batch", "--yes", "--pinentry-mode", "loopback", "--passphrase", ""]


def gpg(home, *args):
    return subprocess.run(KEY_GPG + ["--homedir", str(home), *args], check=True,
                          capture_output=True).stdout


def create_signed_repo(root):
    home = root / "signing"
    home.mkdir(mode=0o700)
    gpg(home, "--quick-generate-key", "Installer Fixture <installer@example.invalid>",
        "ed25519", "sign", "1d")
    keys = gpg(home, "--with-colons", "--list-keys").decode().splitlines()
    fingerprint = next(line.split(":")[9] for line in keys if line.startswith("fpr:"))
    remote = root / "remote"
    remote.mkdir()
    (remote / "medusium-key.asc").write_bytes(gpg(home, "--armor", "--export", fingerprint))
    desc = b"%NAME%\nbundle-portal\n\n%VERSION%\n0.4.0rc2-1\n"
    with tarfile.open(remote / "medusium.db", "w:gz") as archive:
        member = tarfile.TarInfo("bundle-portal-0.4.0rc2-1/desc")
        member.size = len(desc)
        archive.addfile(member, io.BytesIO(desc))
    gpg(home, "--detach-sign", "--local-user", fingerprint, "--output",
        str(remote / "medusium.db.sig"), str(remote / "medusium.db"))
    return fingerprint


def run(root, fingerprint, args=(), text=ORIGINAL, reply="y\n", expect=True,
        changes=None, reuse=False, env_extra=None):
    root.mkdir(exist_ok=True)
    if not reuse:
        shutil.copytree(root.parent / "remote", root / "remote")
    conf = root / "pacman.conf"
    if not reuse:
        conf.write_text(text)
    tty = root / "tty"
    tty.write_text(reply)
    commands = root / "commands"
    commands.write_text("")
    bin_dir = root / "bin"
    bin_dir.mkdir(exist_ok=True)
    names = ["id", "uname", "stat", "curl", "pacman-conf", "pacman", "pacman-key"]
    if not shutil.which("gpgv", path="/usr/bin:/bin"):
        names.append("gpgv")
    for name in names:
        p = bin_dir / name
        p.write_text(STUB)
        p.chmod(0o755)
    script = root / "installer.sh"
    # No environment override exists in production; only the disposable copy
    # points to fixture files and fake privileged commands.
    body = SOURCE.replace(FIXED_FPR, fingerprint)
    body = body.replace("readonly PACMAN_CONF='/etc/pacman.conf'",
                        f"readonly PACMAN_CONF={shlex.quote(str(conf))}")
    body = body.replace("readonly TTY='/dev/tty'", f"readonly TTY={shlex.quote(str(tty))}")
    body = body.replace("export PATH=/usr/bin:/bin:/usr/sbin:/sbin",
                        f"export PATH={shlex.quote(str(bin_dir))}:/usr/bin:/bin")
    script.write_text(body)
    before = conf.read_bytes()
    if changes: changes(root)
    env = dict(os.environ, FIXTURE=str(root), TEST_FPR=fingerprint)
    env.update(env_extra or {})
    result = subprocess.run(["bash", "-s", "--", *args], input=script.read_text(),
                            env=env, capture_output=True, text=True, timeout=30)
    if bool(result.returncode == 0) != expect:
        raise AssertionError(f"{root.name}: rc={result.returncode}\n{result.stdout}\n{result.stderr}")
    assert not list(root.glob("pacman.conf.medusium-new.*"))
    return result, conf, before, commands.read_text()


def main():
    with tempfile.TemporaryDirectory(prefix="medusium-installer-test-") as tmp:
        root = Path(tmp)
        if len(sys.argv) == 3 and sys.argv[1] == "--published-fixture":
            # Optional exact public key and signed DB read from a separately
            # downloaded fixture: useful when the sandbox forbids gpg-agent.
            shutil.copytree(Path(sys.argv[2]), root / "remote")
            fpr = FIXED_FPR
        elif len(sys.argv) == 1:
            fpr = create_signed_repo(root)
        else:
            raise SystemExit("usage: test-install.py [--published-fixture DIR]")

        r, conf, old, cmds = run(root / "default", fpr)
        assert old == ORIGINAL.encode()
        assert conf.read_text() == ORIGINAL+"\n"+SAFE
        backups = list(conf.parent.glob("pacman.conf.medusium-backup.*"))
        assert len(backups) == 1 and backups[0].read_bytes() == old
        assert cmds.splitlines()[-1] == "pacman -Syu --needed medusium/bundle-portal"
        assert "pacman-key --lsign-key "+fpr in cmds
        r, conf, old, cmds = run(root / "default", fpr, ("--repo-only",), reuse=True)
        assert conf.read_bytes() == old and cmds.count("pacman ") == 0
        assert len(list(conf.parent.glob("pacman.conf.medusium-backup.*"))) == 1

        def failure(name, *, changes=None, env_extra=None, text=ORIGINAL, reply="y\n", fingerprint=fpr):
            r, conf, old, cmds = run(root/name, fingerprint, ("--repo-only",),
                text=text, reply=reply, expect=False, changes=changes, env_extra=env_extra)
            assert conf.read_bytes()==old, name
            assert not cmds, name
            assert not list(conf.parent.glob("pacman.conf.medusium-backup.*")), name

        failure("decline", reply="n\n")
        failure("bad-key", fingerprint="0"*40)
        failure("bad-db", changes=lambda d: (d/"remote"/"medusium.db").write_bytes(b"tampered"))
        failure("bad-signature", changes=lambda d: (d/"remote"/"medusium.db.sig").write_bytes(b"tampered"))
        failure("network", env_extra={"FAIL_DOWNLOAD":"medusium.db.sig"})
        failure("wrong-architecture", env_extra={"TEST_ARCH":"aarch64"})
        failure("wrong-server", text=ORIGINAL+SAFE.replace(SERVER, "https://example.invalid"))
        failure("sig-optional", text=ORIGINAL+SAFE.replace("Required TrustedOnly","Required DatabaseOptional"))
        failure("sig-trustall", text=ORIGINAL+SAFE.replace("TrustedOnly","TrustAll"))
        failure("extra-server", text=ORIGINAL+SAFE+"Server = https://example.invalid\n")
        failure("duplicate", text=ORIGINAL+SAFE+SAFE)
        failure("cache-server", text=ORIGINAL+SAFE+"CacheServer = https://example.invalid\n")
        failure("writable-config", changes=lambda d: (d/"pacman.conf").chmod(0o666))

        include_dir = root / "include"
        include_path = include_dir / "repo.conf"
        def make_include(d): include_path.write_text(SAFE)
        r, conf, old, cmds = run(include_dir, fpr, ("--repo-only",),
            text=ORIGINAL+f"Include = {include_path}\n", changes=make_include)
        assert conf.read_bytes() == old
        assert not list(conf.parent.glob("pacman.conf.medusium-backup.*"))
        assert "pacman " not in cmds

        r, conf, old, cmds = run(root/"key-failure", fpr, expect=False,
                               env_extra={"FAIL_LSIGN":"1"})
        assert conf.read_bytes()==old and "pacman " not in cmds
        r, conf, old, cmds = run(root/"install-failure", fpr, expect=False,
                               env_extra={"FAIL_INSTALL":"1"})
        assert conf.read_text() == ORIGINAL+"\n"+SAFE
        assert cmds.splitlines()[-1] == "pacman -Syu --needed medusium/bundle-portal"
        print("Medusium installer: 18 isolated scenarios passed (real GPG signatures).")


if __name__ == "__main__":
    main()
