#!/usr/bin/env python3
"""Resolve one immutable upstream Bundle suite snapshot; never build or install."""
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib

from resolved_lock import require, validate_legacy_lock

REPO = "https://github.com/fakelog/Bundle.git"
RUST = "1.100.1"
REGISTRY = "registry+https://github.com/rust-lang/crates.io-index"
SHA = re.compile(r"[0-9a-f]{64}")
REV = re.compile(r"[0-9a-f]{40}")
STABLE_VERSION = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)")
COMPONENT = re.compile(r"[A-Za-z0-9_.+-]+")
NOTICE_PREFIXES = ("LICENSE", "LICENCE", "NOTICE", "COPYING", "COPYRIGHT", "UNLICENSE")
MAX_FILE = 64 * 1024**2
MAX_ARCHIVE = 256 * 1024**2
FIXED = {
    "LICENSE": "LICENSE",
    "Cargo.lock": "Cargo.lock",
    "usr/share/dbus-1/services/io.github.fakelog.Bundle.Portal.service":
        "packaging/bundle-portal/io.github.fakelog.Bundle.Portal.service",
    "usr/share/applications/io.github.fakelog.Bundle.Portal.desktop":
        "packaging/bundle-portal/io.github.fakelog.Bundle.Portal.desktop",
    "usr/share/applications/io.github.fakelog.Bundle.Notifications.desktop":
        "packaging/bundle-portal/io.github.fakelog.Bundle.Notifications.desktop",
    "usr/share/mime/packages/io.github.fakelog.Bundle.xml":
        "crates/bundle-xdg/src/bundle-package.xml",
}


def command(*args, cwd=None, env=None, timeout=60):
    return subprocess.check_output(args, cwd=cwd, env=env, stderr=subprocess.PIPE, timeout=timeout)


def git(root, *args):
    return command("git", "-C", str(root), *args)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def component(value):
    return isinstance(value, str) and value not in (".", "..") and COMPONENT.fullmatch(value)


def regular(path, limit=MAX_FILE):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= limit, "Invalid file: " + path.name)
        data = stream.read(limit + 1)
    require(len(data) == info.st_size, "Changed file: " + path.name)
    return data


def tracked(root, revision, path):
    entry = git(root, "ls-tree", revision, "--", path).decode().strip()
    require(re.fullmatch(r"100(?:644|755) blob [0-9a-f]{40}\t" + re.escape(path), entry),
            "Missing tracked regular source file: " + path)
    data = regular(root / path)
    require(data == git(root, "show", f"{revision}:{path}"), "Changed source file: " + path)
    return data


def source_receipt(root):
    revision = git(root, "rev-parse", "HEAD").decode().strip()
    tree = git(root, "rev-parse", "HEAD^{tree}").decode().strip()
    require(REV.fullmatch(revision) and REV.fullmatch(tree), "Invalid Bundle source identity")
    require(not git(root, "status", "--porcelain", "--untracked-files=no").strip(),
            "Bundle source checkout changed")
    manifest = tomllib.loads(tracked(root, revision, "Cargo.toml").decode("utf-8"))
    version = manifest["workspace"]["package"]["version"]
    require(isinstance(version, str) and STABLE_VERSION.fullmatch(version),
            "Unsupported Bundle workspace version")
    fixed = {dest: sha(tracked(root, revision, path)) for dest, path in FIXED.items()}
    lock = validate_legacy_lock(tracked(root, revision, "Cargo.lock"), fixed["Cargo.lock"])
    return {
        "source": revision, "source_tree": tree, "upstream_version": version,
        "rust": RUST, "cargo_lock_sha256": fixed["Cargo.lock"], "fixed_files": fixed,
    }, lock


def registry_notices(cargo_home, lock):
    packages = {}
    for row in tomllib.loads(lock.decode("utf-8"))["package"]:
        if "source" not in row:
            continue
        name, version, checksum = row["name"], row["version"], row.get("checksum")
        require(row["source"] == REGISTRY and component(name) and component(version)
                and isinstance(checksum, str) and SHA.fullmatch(checksum),
                "Unsupported or unverified Bundle registry dependency")
        identity = f"{name}-{version}"
        require(identity not in packages, "Ambiguous Bundle registry dependency")
        packages[identity] = checksum
    notices, seen = {}, set()
    for archive in sorted((cargo_home / "registry/cache").glob("*/*.crate")):
        identity = archive.name.removesuffix(".crate")
        require(identity in packages and identity not in seen, "Unknown or duplicate Cargo archive")
        seen.add(identity)
        data = regular(archive, MAX_ARCHIVE)
        require(sha(data) == packages[identity], "Wrong locked Cargo archive: " + identity)
        # Archive bytes are authenticated by Cargo.lock; inspect only top-level
        # notice entries in memory, never extract or execute archive contents.
        selected = set()
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as source:
            for member in source:
                parts = PurePosixPath(member.name).parts
                if (len(parts) != 2 or parts[0] != identity or
                        not parts[1].upper().startswith(NOTICE_PREFIXES)):
                    continue
                name = parts[1]
                require(member.name == f"{identity}/{name}" and component(name)
                        and name not in selected and member.isreg()
                        and 0 < member.size <= MAX_FILE, "Unsafe or duplicate registry notice: " + identity)
                selected.add(name)
                content = source.extractfile(member).read(MAX_FILE + 1)
                require(len(content) == member.size, "Truncated registry notice: " + identity)
                notices[f"{identity}/{name}"] = sha(content)
        require(selected, "No top-level upstream notice: " + identity)
    require(seen and notices, "No locked Cargo registry notices")
    return notices


def compiler_notices(rust_docs):
    prefix = "rust-" + RUST
    notices = {}
    copyrights = sorted(rust_docs.glob("COPYRIGHT*"))
    require(copyrights, "No Rust copyright notices")
    for file in copyrights:
        require(component(file.name), "Unsafe Rust copyright filename")
        notices[f"{prefix}/{file.name}"] = sha(regular(file))
    licenses = rust_docs / "licenses"
    require(licenses.is_dir() and not licenses.is_symlink(), "Missing Rust license directory")
    files = sorted(licenses.iterdir())
    require(files, "Empty Rust license directory")
    for file in files:
        require(component(file.name), "Unsafe Rust license filename")
        notices[f"{prefix}/licenses/{file.name}"] = sha(regular(file))
    return notices


def inventory(root, cargo_home, rust_docs):
    receipt, lock = source_receipt(root)
    notices = registry_notices(cargo_home, lock)
    notices.update(compiler_notices(rust_docs))
    return {"state": "resolved", **receipt, "notices": notices}


def resolve():
    with tempfile.TemporaryDirectory(prefix="bundle-suite-resolve-") as temp:
        root = Path(temp) / "source"
        cargo_home = Path(temp) / "cargo"
        cargo_home.mkdir()
        # Network credentials supplied to the workflow are not needed for
        # this public repository or the public crates registry.
        env = os.environ.copy()
        for key in ("GH_TOKEN", "GITHUB_TOKEN", "ACTIONS_RUNTIME_TOKEN",
                    "ACTIONS_ID_TOKEN_REQUEST_TOKEN", "CARGO_REGISTRY_TOKEN",
                    "CARGO_REGISTRIES_CRATES_IO_TOKEN"):
            env.pop(key, None)
        env.update(CARGO_HOME=str(cargo_home), RUSTUP_TOOLCHAIN=RUST,
                   GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1",
                   GIT_CONFIG_GLOBAL=os.devnull)
        command("git", "clone", "--quiet", "--depth=1", "--single-branch",
                "--branch", "main", "--no-tags", REPO, str(root), env=env, timeout=120)
        before, _ = source_receipt(root)
        command("rustup", "toolchain", "install", RUST, "--profile", "minimal",
                "--no-self-update", env=env, timeout=240)
        version = command("rustc", "+" + RUST, "--version", env=env).decode().split()
        require(len(version) > 1 and version[1] == RUST, "Wrong Bundle Rust toolchain")
        sysroot = Path(command("rustc", "+" + RUST, "--print", "sysroot", env=env).decode().strip())
        command("cargo", "+" + RUST, "fetch", "--locked",
                "--target", "x86_64-unknown-linux-gnu",
                "--target", "x86_64-unknown-linux-musl", cwd=root, env=env, timeout=300)
        result = inventory(root, cargo_home, sysroot / "share/doc/rust")
        require(all(result[key] == value for key, value in before.items()),
                "Bundle source changed during dependency resolution")
        return result


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: resolve-bundle.py RESOLVED_LOCKS")
    output = Path(sys.argv[1]) / "bundle-suite.json"
    try:
        result = resolve()
    except Exception as error:
        # The planner retains the previously reviewed package when this
        # independent source resolution cannot establish an exact receipt.
        print(f"::warning::Bundle dependency resolution failed: {type(error).__name__}: {str(error)[:500]}", flush=True)
        result = {"state": "failed"}
    with output.open("x", encoding="utf-8") as file:
        json.dump(result, file, sort_keys=True, indent=2)
        file.write("\n")


if __name__ == "__main__":
    main()
