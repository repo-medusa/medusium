#!/usr/bin/env python3
from importlib.util import spec_from_file_location, module_from_spec
import hashlib
from pathlib import Path
import tempfile
import unittest
spec = spec_from_file_location('install', Path(__file__).with_name('install-build-lock.py'))
m = module_from_spec(spec); spec.loader.exec_module(m)
LOCK = b'version = 4\n[[package]]\nname="lawn-settings"\nversion="0.1.0"\n'
SHA = hashlib.sha256(LOCK).hexdigest()


class InstallLockTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dest = Path(self.tmp.name) / 'Cargo.lock'
        self.artifact = Path(self.tmp.name) / 'resolved.lock'
        self.artifact.write_bytes(LOCK)
        self.meta = {'native': {'cargo_lock_sha256': SHA}}

    def test_source_lock_compatibility(self):
        self.dest.write_bytes(LOCK)
        m.install_lock(self.meta, 'lawn-settings', self.dest)
        with self.assertRaises(RuntimeError):
            m.install_lock(self.meta, 'lawn-settings', self.dest, self.artifact)
        self.dest.write_bytes(LOCK + b'# changed')
        with self.assertRaises(RuntimeError): m.install_lock(self.meta, 'lawn-settings', self.dest)

    def test_generated_copy_and_recheck(self):
        self.meta['lock_origin'] = 'generated'
        m.install_lock(self.meta, 'lawn-settings', self.dest, self.artifact)
        self.assertEqual(self.dest.read_bytes(), LOCK)
        m.install_lock(self.meta, 'lawn-settings', self.dest, self.artifact)
        self.dest.write_bytes(b'wrong')
        with self.assertRaises(RuntimeError):
            m.install_lock(self.meta, 'lawn-settings', self.dest, self.artifact)
        self.assertEqual(self.dest.read_bytes(), b'wrong')

    def test_missing_or_tampered_generated_rejected(self):
        self.meta['lock_origin'] = 'generated'
        with self.assertRaises(RuntimeError): m.install_lock(self.meta, 'lawn-settings', self.dest)
        self.artifact.write_bytes(LOCK + b'# changed')
        with self.assertRaises(RuntimeError):
            m.install_lock(self.meta, 'lawn-settings', self.dest, self.artifact)
        self.assertFalse(self.dest.exists())

    def test_compositor_receipt_key(self):
        self.meta = {'compositor': {'cargo_lock_sha256': SHA}, 'lock_origin': 'generated'}
        m.install_lock(self.meta, 'lawn-compositor', self.dest, self.artifact)
        self.assertEqual(self.dest.read_bytes(), LOCK)

    def test_symlink_destination_rejected(self):
        self.meta['lock_origin'] = 'generated'
        self.dest.symlink_to(self.artifact)
        with self.assertRaises(RuntimeError):
            m.install_lock(self.meta, 'lawn-settings', self.dest, self.artifact)


if __name__ == '__main__': unittest.main(verbosity=2)
