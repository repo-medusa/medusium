#!/usr/bin/env python3
"""Install/verify one release's preselected lock in an isolated source checkout."""
import json
import os
from pathlib import Path
import sys
from resolved_lock import require, read_lock_file


def planned_digest(meta, package):
    return meta['compositor' if package == 'lawn-compositor' else 'native']['cargo_lock_sha256']


def install_lock(meta, package, dest, supplied=None):
    expected = planned_digest(meta, package)
    origin = meta.get('lock_origin', 'source')
    require(origin in ('source', 'generated'), 'Unknown Cargo.lock origin')
    if origin == 'source':
        require(supplied is None, 'Unexpected generated Cargo.lock for source-locked package')
        read_lock_file(dest, expected)
        return
    require(supplied is not None, 'Generated Cargo.lock artifact missing')
    lock = read_lock_file(supplied, expected)
    # The checkout is private to makepkg; reject any unexpected tracked lock
    # rather than replacing source bytes or accepting a changed resolution.
    if dest.exists() or dest.is_symlink():
        require(not dest.is_symlink() and read_lock_file(dest, expected) == lock,
                'Unexpected Cargo.lock already present in generated-lock checkout')
    else:
        with dest.open('xb') as out:
            out.write(lock)
    read_lock_file(dest, expected)


if __name__ == '__main__':
    plan, package, dest = sys.argv[1:]
    meta = json.loads(Path(plan).read_text())['lawn'][package]
    val = os.environ.get('MEDUSIUM_RESOLVED_LOCK')
    install_lock(meta, package, Path(dest), Path(val) if val else None)
