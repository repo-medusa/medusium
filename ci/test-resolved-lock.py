#!/usr/bin/env python3
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest

from resolved_lock import read_generated_lock, validate_legacy_lock, write_generated_lock

LOCK = b'version = 4\n\n[[package]]\nname = "lawn-shell"\nversion = "0.1.0"\n'
SOURCE = 'a' * 40
TOOLKIT = 'b' * 40
FRAMEWORK = 'c' * 40
PKG = 'lawn-shell'
ERR = (RuntimeError, OSError)


class ResolvedLockTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.pkg = self.root / PKG

    def write(self):
        return write_generated_lock(self.root, PKG, SOURCE, LOCK, toolkit=TOOLKIT, framework=FRAMEWORK)

    def read(self, **kwargs):
        return read_generated_lock(self.root, PKG, SOURCE, toolkit=TOOLKIT, framework=FRAMEWORK, **kwargs)

    def mutate_receipt(self, **kwargs):
        path = self.pkg / 'receipt.json'
        receipt = json.loads(path.read_text())
        receipt.update(kwargs)
        path.write_text(json.dumps(receipt))

    def test_roundtrip_and_immutable_write(self):
        receipt = self.write()
        sha = hashlib.sha256(LOCK).hexdigest()
        self.assertEqual(receipt['cargo_lock_sha256'], sha)
        self.assertEqual(self.read(expected_sha256=sha), (receipt, LOCK))
        with self.assertRaises(ERR): self.write()
        self.assertEqual(self.read(expected_sha256=sha), (receipt, LOCK))

    def test_exact_identity_and_plan(self):
        self.write()
        with self.assertRaises(ERR): read_generated_lock(self.root, PKG, 'd'*40, toolkit=TOOLKIT, framework=FRAMEWORK)
        with self.assertRaises(ERR): read_generated_lock(self.root, PKG, SOURCE, toolkit=TOOLKIT)
        with self.assertRaises(ERR): self.read(expected_sha256='0'*64)
        self.mutate_receipt(toolkit='d'*40)
        with self.assertRaises(ERR): self.read()

    def test_tamper_both_receipt_and_bytes_against_plan(self):
        original = self.write()['cargo_lock_sha256']
        changed = LOCK.replace(b'0.1.0', b'0.2.0')
        (self.pkg / 'Cargo.lock').write_bytes(changed)
        with self.assertRaises(ERR): self.read()
        self.mutate_receipt(cargo_lock_sha256=hashlib.sha256(changed).hexdigest())
        with self.assertRaises(ERR): self.read(expected_sha256=original)

    def test_extra_and_duplicate_receipt_fields(self):
        self.write()
        path = self.pkg / 'receipt.json'
        original = path.read_text()
        self.mutate_receipt(lock_path='../../Cargo.lock')
        with self.assertRaises(ERR): self.read()
        path.write_text(original.replace('"schema": 1', '"schema": 1, "schema": 1'))
        with self.assertRaises(ERR): self.read()
        path.write_text(original.replace('"schema": 1','"schema": true'))
        with self.assertRaises(ERR): self.read()

    def test_missing_incomplete_unsafe_and_legacy(self):
        with self.assertRaises(ERR): self.read()
        for bad in ('../lawn-shell','lawn-/shell','/tmp/lawn-shell','lawn-..'):
            with self.assertRaises(ERR): write_generated_lock(self.root, bad, SOURCE, LOCK)
        self.write()
        (self.pkg/'receipt.json').unlink()
        with self.assertRaises(ERR): self.read()
        with self.assertRaises(ERR): self.write()
        self.assertEqual(validate_legacy_lock(LOCK, hashlib.sha256(LOCK).hexdigest()), LOCK)
        for bad in (b'', b'not TOML', b'version=4', b'version=true', b'version=4\npackage=[]'):
            with self.assertRaises(ERR): validate_legacy_lock(bad)
        with self.assertRaises(ERR): validate_legacy_lock(LOCK, '0'*64)

    def test_symlink_package_and_receipt_and_lock(self):
        outside = self.root/'outside'; outside.mkdir()
        self.pkg.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ERR): self.read()
        with self.assertRaises(ERR): self.write()
        self.pkg.unlink(); self.write()
        for name in ('receipt.json','Cargo.lock'):
            path = self.pkg/name; contents = path.read_bytes(); external = outside/name
            external.write_bytes(contents); path.unlink(); path.symlink_to(external)
            with self.assertRaises(ERR): self.read()
            path.unlink(); path.write_bytes(contents)
        lock = self.pkg/'Cargo.lock'; lock.unlink(); os.mkfifo(lock)
        with self.assertRaises(ERR): self.read()

    def test_optional_path_refs_absent(self):
        receipt = write_generated_lock(self.root, PKG, SOURCE, LOCK)
        self.assertEqual(read_generated_lock(self.root, PKG, SOURCE), (receipt, LOCK))
        with self.assertRaises(ERR): self.read()


if __name__ == '__main__': unittest.main(verbosity=2)
