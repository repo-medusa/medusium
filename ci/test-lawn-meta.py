#!/usr/bin/env python3
"""Offline package metadata checks for the transitional Lawn metapackage."""
import importlib
from pathlib import Path
import subprocess
import tempfile
import unittest

batch = importlib.import_module("batch-release")


class MetaPackageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.archive = self.root / batch.package_filename(batch.META_NAME)

    def make_archive(self, deps, extra=None):
        info = ['pkgname = lawn-desktop', f'pkgver = {batch.META_VERSION}',
                'arch = x86_64', *[f'depend = {dep}' for dep in deps]]
        (self.root / '.PKGINFO').write_text('\n'.join(info) + '\n')
        (self.root / '.BUILDINFO').write_text('')
        (self.root / '.MTREE').write_text('')
        members = ['.PKGINFO', '.BUILDINFO', '.MTREE']
        if extra:
            (self.root / extra).write_text('unexpected payload')
            members.append(extra)
        subprocess.run(['tar', '--zstd', '-cf', str(self.archive),
                        '-C', str(self.root), *members], check=True)

    def test_recipe_metadata(self):
        actual = subprocess.check_output(
            ['bash', '-c', 'source "$1"; printf "%s\\n" "$pkgname" "$pkgver-$pkgrel" "${arch[@]}" "${depends[@]}"',
             '--', str(batch.META_RECIPE)], text=True).splitlines()
        self.assertEqual(actual[:3], [batch.META_NAME, batch.META_VERSION, 'x86_64'])
        self.assertEqual(set(actual[3:]), batch.META_DEPENDS)
        self.assertEqual(len(actual[3:]), len(batch.META_DEPENDS))
        self.assertEqual(batch.NAMES[-1], batch.META_NAME)
        self.assertTrue(batch.META_DEPENDS <= set(batch.NAMES[:-1]))

    def test_empty_exact_package(self):
        self.make_archive(sorted(batch.META_DEPENDS))
        batch.verify_package(self.archive, batch.META_NAME)

    def test_missing_dependency(self):
        self.make_archive(sorted(batch.META_DEPENDS - {'lawn-panel'}))
        with self.assertRaisesRegex(RuntimeError, 'dependencies'):
            batch.verify_package(self.archive, batch.META_NAME)

    def test_unexpected_dependency(self):
        self.make_archive(sorted(batch.META_DEPENDS | {'lawn-auth'}))
        with self.assertRaisesRegex(RuntimeError, 'dependencies'):
            batch.verify_package(self.archive, batch.META_NAME)

    def test_unexpected_payload(self):
        self.make_archive(sorted(batch.META_DEPENDS), extra='payload')
        with self.assertRaisesRegex(RuntimeError, 'only package metadata'):
            batch.verify_package(self.archive, batch.META_NAME)

    def test_monotonic_version(self):
        batch.require_newer(batch.META_NAME, '0.0.1-2', '0.0.1-1')
        with self.assertRaisesRegex(RuntimeError, 'downgrade'):
            batch.require_newer(batch.META_NAME, '0.0.1-1', '0.0.1-2')
        batch.require_newer('lawn-panel', '0.1.0.r11.aabb-1', '0.1.0.r10.bbaa-1')


if __name__ == '__main__':
    unittest.main()
