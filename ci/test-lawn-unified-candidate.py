#!/usr/bin/env python3
"""Pure tests of an explicit candidate plan; no installed package or signing."""
import copy
import json
from pathlib import Path
from unittest.mock import patch
import unittest
import lawn_unified_candidate as c
import promote as p

ROOT=Path(__file__).resolve().parent.parent
PLAN=json.loads((ROOT/'packaging/compositor-unified-candidate/source-selection.json').read_text())
RECIPE=(ROOT/'packaging/compositor-unified-candidate/PKGBUILD').read_text()

def metadata_fixture():
    # Synthetic metadata only, constructed from the actual approved plan.
    v=PLAN['version']; ver=v.rsplit('-',1)[0]
    return {
        'pkgname':[c.NAME],'pkgbase':[c.NAME],'pkgver':[v],'arch':['x86_64'],
        'depend':sorted(p.COMPOSITOR_DEPENDS|{c.SHELL_DEP}),
        'license':sorted(p.compositor_license_fields(PLAN['payload'])),
        'backup':['etc/pam.d/lawn-auth'],
        'makedepend':['rustup','git','pkgconf','gettext','desktop-file-utils','wayland-protocols','python'],
        'optdepend':['cutefish-core: existing shared system appearance, AppRuntime, policy agent and recorder',
             'xdg-desktop-portal-cutefish: existing capture portal','cutefish-icon-theme: original desktop icons',
             'cutefish-wallpapers: default wallpaper','cutefish-qt-plugins: compatible Qt appearance',
             'cutefish-filemanager: external native desktop/file manager'],
        'xdata':['pkgtype=pkg'],'provides':['compositor='+ver,'lawn-compositor='+ver],
        'conflict':['compositor','lawn-compositor'],
    }

def info(fields):
    return ''.join(f'{k} = {v}\n' for k,values in fields.items() for v in values)


class CandidateTests(unittest.TestCase):
    def test_exact_real_source_and_version_plan(self):
        c.validate(PLAN)
        self.assertEqual(PLAN['version'],c.DEFAULT_SEED.rsplit('-',1)[0]+'.unified-1')
        self.assertEqual(c.filename(PLAN),
                         'compositor-unified-candidate-0.1.1.r28.eb53d7bc2a4e.unified-1-x86_64.pkg.tar.zst')

    def test_default_seed_is_not_candidate_version(self):
        for bad in (c.DEFAULT_SEED,None,'0.1.1.r29.eb53d7bc2a4e.unified-1'):
            with self.assertRaisesRegex(RuntimeError,'candidate compositor version'):
                c.validate({**PLAN,'version':bad})

    def test_candidate_is_not_default_package_admission(self):
        self.assertNotIn(c.NAME,p.PACKAGES)
        with self.assertRaises(RuntimeError):
            p.actual_package_name('lawn-compositor',{'package_name':c.NAME})
        with self.assertRaisesRegex(RuntimeError,'Unexpected compositor pkgbase'):
            p.verify_compositor_pkginfo(info(metadata_fixture()),PLAN['payload'])

    def test_candidate_recipe_identity_only(self):
        self.assertIn("pkgname=('compositor-unified-candidate')\n",RECIPE)
        self.assertIn('LAWN_SOURCE_COMMIT='+c.SOURCE+'\n',RECIPE)
        self.assertIn('package_compositor-unified-candidate() {\n  depends+=(\''+c.SHELL_DEP+'\')\n',RECIPE)
        self.assertIn("conflicts=('compositor' 'lawn-compositor')\n",RECIPE)
        self.assertIn('replaces=()\n',RECIPE)
        self.assertIn("backup=('etc/pam.d/lawn-auth')\n",RECIPE)
        self.assertIn('bash packaging/stage-package.sh "$pkgdir" target/release arch\n',RECIPE)
        self.assertEqual(RECIPE.count('--features '+c.QUALIFIED_FEATURE),3)

    def test_source_receipt_and_qualification_cannot_be_changed(self):
        for key,value in (('source','f'*40),('tree','f'*40),('feature','other')):
            with self.assertRaisesRegex(RuntimeError,'candidate identity'):
                c.validate({**PLAN,key:value})
        bad=copy.deepcopy(PLAN);bad['payload']['compositor']['layout_sha256']='f'*64
        with self.assertRaisesRegex(RuntimeError,'payload source receipt'):
            c.validate(bad)
        bad=copy.deepcopy(PLAN);bad['source_qualification']['ordinary_feature_elf']='f'*64
        with self.assertRaisesRegex(RuntimeError,'source qualification'):
            c.validate(bad)

    def test_actual_shell_companion_cannot_be_changed(self):
        for key,value in (('source','e'*40),('toolkit','e'*40),('version','0.0.0-1')):
            bad=copy.deepcopy(PLAN);bad['shell'][key]=value
            with self.assertRaisesRegex(RuntimeError,'companion source plan'):
                c.validate(bad)
        bad=copy.deepcopy(PLAN)
        bad['shell']['native']['notices']['LICENSE']='f'*64
        with self.assertRaisesRegex(RuntimeError,'companion source plan'):
            c.validate(bad)

    def test_candidate_metadata_exact_fixture_only(self):
        c.verify_pkginfo(info(metadata_fixture()),PLAN)

    def test_default_or_missing_shell_is_not_candidate_metadata(self):
        fields=metadata_fixture()
        for key,values in (('pkgname',['compositor']),('depend',list(p.COMPOSITOR_DEPENDS)),
                           ('conflict',['compositor']),('replaces',['compositor']),
                           ('install',['candidate.install']),('provides',['compositor=0.0.0'])):
            with self.assertRaisesRegex(RuntimeError,'Unexpected candidate'):
                c.verify_pkginfo(info({**fields,key:values}),PLAN)

    def test_fallback_descriptor_not_candidate_artifact(self):
        # Existing ordinary default filename must fail before any archive read.
        with self.assertRaisesRegex(RuntimeError,'Unexpected candidate package filename'):
            c.verify_package(Path('compositor-'+c.DEFAULT_SEED+'-x86_64.pkg.tar.zst'),
                             Path('lawn-shell-fallback.pkg.tar.zst'),PLAN,'','')

    def test_shell_fallback_descriptor_rejected_before_archive_read(self):
        with self.assertRaisesRegex(RuntimeError,'Unexpected exact Shell companion package filename'):
            c.verify_package(Path(c.filename(PLAN)),Path('lawn-shell-fallback.pkg.tar.zst'),PLAN,'','')

    def test_default_verification_still_checks_metadata_before_payload(self):
        # Existing public verifier behavior: receipt and original pkginfo
        # before entering the identical extracted payload checker.
        with patch.object(p,'compositor_receipt'),patch.object(p,'verify_compositor_pkginfo',
             side_effect=RuntimeError('default metadata')) as metadata,patch.object(p,'verify_compositor_payload') as payload:
            with self.assertRaisesRegex(RuntimeError,'default metadata'):
                p.verify_compositor_package(Path('not-read'),'wrong',PLAN['payload'])
            metadata.assert_called_once()
            payload.assert_not_called()

    def test_static_compiled_path_gate_no_runtime_claim(self):
        # Predicate fixture only, not a real ELF. Source paths are fixed and
        # the actual package verifier applies this to its archived binaries.
        joined=b'\0'.join(c.FIXED_COMPOSITOR)
        c.require_fixed_paths(joined,c.FIXED_COMPOSITOR)
        for i,value in enumerate(c.FIXED_COMPOSITOR):
            wrong=b'\0'.join(x for j,x in enumerate(c.FIXED_COMPOSITOR) if j!=i)
            with self.assertRaisesRegex(RuntimeError,'missing fixed build path'):
                c.require_fixed_paths(wrong,c.FIXED_COMPOSITOR)
        with self.assertRaisesRegex(RuntimeError,'missing fixed build path'):
            c.require_fixed_paths(b'',c.FIXED_HELPER)
        self.assertEqual(PLAN['source_qualification']['renderer_runtime_negative'],'not-run')

    def test_incomplete_compiler_build_not_candidate(self):
        with self.assertRaisesRegex(RuntimeError,'successful final build'):
            c.verify_compiler_artifact('')
        with self.assertRaisesRegex(RuntimeError,'compiled candidate'):
            c.verify_compiler_artifact('{"reason":"build-finished","success":true}')


if __name__=='__main__':
    unittest.main(verbosity=2)
