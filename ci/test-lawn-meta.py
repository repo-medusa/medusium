#!/usr/bin/env python3
"""Offline package metadata checks for the canonical Lawn metapackage."""
import importlib
import io
import tarfile
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

batch = importlib.import_module("batch-release")


class MetaPackageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.archive = self.root / batch.package_filename(batch.META_NAME)

    def make_archive(self, deps, extra=None, conflicts=None):
        info = ['pkgname = lawn-desktop', f'pkgver = {batch.META_VERSION}',
                'arch = x86_64', *[f'depend = {dep}' for dep in deps],
                *[f'conflict = {name}' for name in (sorted(batch.RETIRED_SHELL) if conflicts is None else conflicts)]]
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
            ['bash','-c','source "$1"; package_lawn-desktop; printf "%s\\n" "$pkgname" "$pkgver-$pkgrel" "${arch[@]}"; printf "dep=%s\\n" "${depends[@]}"; printf "conflict=%s\\n" "${conflicts[@]}"',
             '--',str(batch.META_RECIPE)],text=True).splitlines()
        self.assertEqual(actual[:3],[batch.META_NAME,batch.META_VERSION,'x86_64'])
        deps=[x.removeprefix('dep=') for x in actual[3:] if x.startswith('dep=')]
        conflicts=[x.removeprefix('conflict=') for x in actual[3:] if x.startswith('conflict=')]
        self.assertEqual(set(deps),batch.META_DEPENDS)
        self.assertEqual(len(deps),len(batch.META_DEPENDS))
        self.assertEqual(set(conflicts),batch.RETIRED_SHELL)
        self.assertEqual(len(conflicts),len(batch.RETIRED_SHELL))
        self.assertEqual(batch.NAMES[-1],batch.META_NAME)
        self.assertTrue(batch.META_LOGICAL_DEPENDS<=set(batch.NAMES[:-1]))
        self.assertFalse(batch.RETIRED_SHELL & set(batch.NAMES))
        self.assertFalse(batch.RETIRED_SHELL & set(batch.p.LAWN))

    def test_empty_exact_package(self):
        self.make_archive(sorted(batch.META_DEPENDS))
        batch.verify_package(self.archive, batch.META_NAME)

    def test_missing_dependency(self):
        self.make_archive(sorted(batch.META_DEPENDS - {'lawn-shell'}))
        with self.assertRaisesRegex(RuntimeError, 'dependencies'):
            batch.verify_package(self.archive, batch.META_NAME)

    def test_unexpected_dependency(self):
        self.make_archive(sorted(batch.META_DEPENDS | {'lawn-auth'}))
        with self.assertRaisesRegex(RuntimeError, 'dependencies'):
            batch.verify_package(self.archive, batch.META_NAME)

    def test_exact_retired_standalone_conflicts_only(self):
        for conflicts in ([], sorted(batch.RETIRED_SHELL|{'bundle-portal'}),
                          sorted(batch.RETIRED_SHELL)+['lawn-dock']):
            self.make_archive(sorted(batch.META_DEPENDS),conflicts=conflicts)
            with self.assertRaisesRegex(RuntimeError,'conflicts'):
                batch.verify_package(self.archive,batch.META_NAME)

    def test_cohort_rejects_any_stale_missing_or_fallback_core_member(self):
        status={name:{'state':'built','filename':batch.package_filename(name)} for name in batch.NAMES}
        batch.require_desktop_cohort(status)
        for name in batch.CANONICAL_DESKTOP:
            for row in ({'state':'fallback','filename':status[name]['filename']},
                        {'state':'cached','filename':'old.pkg.tar.zst'},
                        {'state':'failed','filename':''}):
                with self.assertRaisesRegex(RuntimeError,'Exact canonical desktop'):
                    batch.require_desktop_cohort({**status,name:row})
            with self.assertRaisesRegex(RuntimeError,'Exact canonical desktop'):
                batch.require_desktop_cohort({k:v for k,v in status.items() if k!=name})
        # Unrelated package fallback does not change the existing policy.
        batch.require_desktop_cohort({**status,'lawn-calculator':{'state':'fallback','filename':'old'}})

    def test_signed_previous_db_may_contain_only_exact_retired_standalones(self):
        def write_db(names):
            db=self.root/'previous.db'
            with tarfile.open(db,'w:gz') as out:
                for name in names:
                    version='0.1.0-1';filename=f'{name}-{version}-x86_64.pkg.tar.zst'
                    fields={'NAME':name,'VERSION':version,'FILENAME':filename,'SHA256SUM':'a'*64}
                    data=''.join(f'%{k}%\n{v}\n\n' for k,v in fields.items()).encode()
                    member=tarfile.TarInfo(f'{name}-{version}/desc');member.size=len(data)
                    out.addfile(member,io.BytesIO(data))
            return db
        previous=batch.database(write_db(['bundle-portal',*sorted(batch.RETIRED_SHELL)]))
        self.assertEqual(set(previous)-{'bundle-portal'},batch.RETIRED_SHELL)
        self.assertFalse(batch.RETIRED_SHELL & set(batch.NAMES))
        self.assertFalse(batch.RETIRED_SHELL & set(batch.CATALOG))
        with self.assertRaisesRegex(RuntimeError,'Malformed or duplicate'):
            batch.database(write_db(['bundle-portal','compositor-unified-candidate']))

    def test_cached_core_same_filename_must_match_source_and_lock_provenance(self):
        for name in batch.CANONICAL_DESKTOP:
            planned=batch.CATALOG[name]
            filename=batch.package_filename(name)
            signed={k:planned[k] for k in ('source','version','toolkit','framework','license_profile','source_kind','package_name') if k in planned}
            signed.update(filename=filename,sha256='a'*64)
            signed.update(batch.generated_lock_info(name,filename,planned))
            entry={k:signed[k] for k in ('filename','sha256','version','package_name') if k in signed}
            with patch.object(batch,'verify_package') as verify:
                batch.verify_cached_desktop(name,Path(filename),signed,entry)
                verify.assert_called_once_with(Path(filename),name)
            for key,value in (('source','b'*40),('toolkit','c'*40),('framework','d'*40)):
                with patch.object(batch,'verify_package') as verify:
                    with self.assertRaisesRegex(RuntimeError,'provenance differs'):
                        batch.verify_cached_desktop(name,Path(filename),{**signed,key:value},entry)
                    verify.assert_not_called()
            if signed.get('lock_origin')=='generated':
                with patch.object(batch,'verify_package') as verify:
                    with self.assertRaisesRegex(RuntimeError,'lock differs'):
                        batch.verify_cached_desktop(name,Path(filename),{**signed,'cargo_lock_sha256':'f'*64},entry)
                    verify.assert_not_called()

    def test_failed_canonical_source_plan_never_advances_to_publication(self):
        for name in batch.META_LOGICAL_DEPENDS:
            with patch.object(batch.sync,'ORDER',(name,)), \
                 patch.object(batch,'select_source_snapshot',return_value='a'*40), \
                 patch.object(batch,'selected_source_metadata',side_effect=RuntimeError('source unavailable')), \
                 patch.object(batch.sync,'require_desktop_sources') as pair:
                with self.assertRaisesRegex(RuntimeError,'Incomplete canonical desktop source plan'):
                    batch.plan()
                pair.assert_not_called()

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
