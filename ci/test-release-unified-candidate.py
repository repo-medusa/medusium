#!/usr/bin/env python3
"""Pure candidate repository tests. Never build, sign, deploy or call network."""
import importlib
import io
import json
import os
from pathlib import Path
import re
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import lawn_unified_candidate as c
import lawn_optional_app as optional
import promote as p
release=importlib.import_module('release-unified-candidate')


def description(name,filename=None,deps=None):
    version=release.PLAN['version'] if name==c.NAME else release.PLAN['shell']['version']
    fields={'NAME':[name],'VERSION':[version],'ARCH':['x86_64'],
            'FILENAME':[filename or release.PACKAGES[name]],'SHA256SUM':['a'*64],
            'DEPENDS':sorted(deps if deps is not None else
                           p.COMPOSITOR_DEPENDS|{c.SHELL_DEP} if name==c.NAME else optional.depends('lawn-shell'))}
    if name==c.NAME:
        ver=version.rsplit('-',1)[0]
        fields.update(PROVIDES=['compositor='+ver,'lawn-compositor='+ver],CONFLICTS=sorted(c.CONFLICTS))
    return ''.join(f'%{key}%\n'+'\n'.join(values)+'\n\n' for key,values in fields.items()).encode()


def make_database(path,*,file_db=False,mutate=None):
    data={}
    for name in release.PACKAGES:
        version=release.PLAN['version'] if name==c.NAME else release.PLAN['shell']['version']
        directory=name+'-'+version
        data[directory+'/desc']=description(name)
        if file_db:data[directory+'/files']=b'%FILES%\nusr/bin/example\n'
    if mutate:mutate(data)
    with tarfile.open(path,'w:gz') as archive:
        for name,body in data.items():
            info=tarfile.TarInfo(name);info.size=len(body);archive.addfile(info,io.BytesIO(body))


class ReleaseTests(unittest.TestCase):
    def test_exact_signed_channel_has_no_ordinary_default_owner(self):
        self.assertEqual(set(release.PACKAGES),{c.NAME,'lawn-shell'})
        self.assertNotIn(c.NAME,p.PACKAGES)
        self.assertNotIn('medusium.db',release.SIGNED_FILES)
        self.assertIn('medusium-unified-candidate.db',release.SIGNED_FILES)
        self.assertEqual(release.TAG,'medusium-unified-candidate-0.1.1.r28.eb53d7bc2a4e.unified-1')

    def test_exact_source_bound_shell_lock(self):
        data=release.read_lock_file(release.SOURCE_DIR/'Shell.Cargo.lock',c.SHELL_LOCK)
        optional.check_canonical_lock(data,c.SHELL_TOOLKIT)
        self.assertEqual(c.digest(data),c.SHELL_LOCK)

    def test_database_exact_pair_fixture_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/'db';files=Path(tmp)/'files'
            make_database(db);make_database(files,file_db=True)
            d=release.db_entries(db,False);f=release.db_entries(files,True)
            self.assertEqual(set(d),set(release.PACKAGES))
            self.assertTrue(all(d[n]['desc']==f[n]['desc'] for n in d))

    def test_database_rejects_default_or_missing_pair(self):
        def default(data):
            data['compositor-0.1.1.r28.eb53d7bc2a4e-1/desc']=b'other'
        def missing(data):
            data.pop(next(path for path in data if path.startswith('lawn-shell-')))
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/'db'
            for mutate in (default,missing):
                make_database(db,mutate=mutate)
                with self.assertRaises(RuntimeError):release.db_entries(db,False)

    def test_database_rejects_stale_shell_and_candidate_dependency(self):
        def filename(data):
            key=next(path for path in data if path.startswith('lawn-shell-'))
            data[key]=description('lawn-shell',filename='lawn-shell-fallback-x86_64.pkg.tar.zst')
        def deps(data):
            key=next(path for path in data if path.startswith(c.NAME+'-'))
            data[key]=description(c.NAME,deps=p.COMPOSITOR_DEPENDS)
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/'db'
            for mutate in (filename,deps):
                make_database(db,mutate=mutate)
                with self.assertRaises(RuntimeError):release.db_entries(db,False)

    def test_db_owner_contract_independent_of_package_metadata(self):
        valid=description(c.NAME)
        ver=release.PLAN['version'].rsplit('-',1)[0].encode()
        changes=(
            valid.replace(b'compositor='+ver,b'unrelated='+ver,1),
            valid.replace(b'lawn-compositor='+ver+b'\n',b'',1),
            valid.replace(b'%CONFLICTS%\ncompositor\nlawn-compositor\n',b'%CONFLICTS%\ncompositor\n'),
            valid.replace(b'%CONFLICTS%\ncompositor\nlawn-compositor\n',
                          b'%CONFLICTS%\ncompositor\nlawn-compositor\ncompositor\n'),
            valid+b'%REPLACES%\ncompositor\n\n',
        )
        with tempfile.TemporaryDirectory() as tmp:
            for file_db in (False,True):
                for bad in changes:
                    def mutate(data):
                        key=next(k for k in data if k.startswith(c.NAME+'-') and k.endswith('/desc'))
                        data[key]=bad
                    db=Path(tmp)/'bad'
                    make_database(db,file_db=file_db,mutate=mutate)
                    with self.assertRaisesRegex(RuntimeError,'DB.*contract|automatic replacement'):
                        release.db_entries(db,file_db)

    def test_workflow_identity_exact_ref_and_sha_on_same_run(self):
        sha='a'*40
        env={'GITHUB_SHA':sha,'GITHUB_REPOSITORY':release.REPO,
             'GITHUB_REF':'refs/heads/main','GITHUB_EVENT_NAME':'workflow_dispatch',
             'GITHUB_RUN_ID':'1','GITHUB_RUN_ATTEMPT':'1',
             'GITHUB_WORKFLOW_REF':release.WORKFLOW_REF,'GITHUB_WORKFLOW_SHA':sha}
        inputs={'release_mode':release.RELEASE_MODE,'confirm':release.TAG,'build_runner':release.BUILD_RUNNER}
        with tempfile.TemporaryDirectory() as tmp:
            event=Path(tmp)/'event.json'
            event.write_text(json.dumps({'inputs':inputs}))
            env['GITHUB_EVENT_PATH']=str(event)
            with patch.dict(os.environ,env,clear=True),patch.object(release.subprocess,'check_output',return_value=sha+'\n'):
                identity=release.identity()
                self.assertEqual(identity['workflow_ref'],release.WORKFLOW_REF)
                self.assertEqual(identity['workflow_sha'],identity['build_head'])
                self.assertEqual(identity['release_mode'],release.RELEASE_MODE)
                self.assertEqual(identity['confirmation'],release.TAG)
                self.assertEqual(identity['build_runner'],release.BUILD_RUNNER)
            for key,bad in (('GITHUB_WORKFLOW_REF','repo-medusa/medusium/.github/workflows/publish-unified-candidate.yml@refs/heads/main'),
                            ('GITHUB_WORKFLOW_REF',release.WORKFLOW_REF.replace('/main','/develop')),
                            ('GITHUB_WORKFLOW_SHA','b'*40),('GITHUB_WORKFLOW_SHA','')):
                with patch.dict(os.environ,{**env,key:bad},clear=True):
                    with self.assertRaisesRegex(RuntimeError,'explicit official candidate workflow'):
                        release.identity()

    def test_shared_workflow_requires_actual_candidate_mode_and_confirmation(self):
        sha='a'*40
        env={'GITHUB_SHA':sha,'GITHUB_REPOSITORY':release.REPO,
             'GITHUB_REF':'refs/heads/main','GITHUB_EVENT_NAME':'workflow_dispatch',
             'GITHUB_RUN_ID':'1','GITHUB_RUN_ATTEMPT':'1',
             'GITHUB_WORKFLOW_REF':release.WORKFLOW_REF,'GITHUB_WORKFLOW_SHA':sha}
        inputs={'release_mode':release.RELEASE_MODE,'confirm':release.TAG,'build_runner':release.BUILD_RUNNER}
        with tempfile.TemporaryDirectory() as tmp:
            event=Path(tmp)/'event.json';env['GITHUB_EVENT_PATH']=str(event)
            for bad in ({**inputs,'release_mode':'ordinary'},{**inputs,'confirm':''},
                        {**inputs,'confirm':'wrong-tag'},{**inputs,'build_runner':'avrea'},
                        {'confirm':release.TAG,'build_runner':'github'}):
                event.write_text(json.dumps({'inputs':bad}))
                with patch.dict(os.environ,env,clear=True):
                    with self.assertRaisesRegex(RuntimeError,'explicitly confirmed candidate dispatch'):
                        release.identity()
            with patch.dict(os.environ,{**env,'GITHUB_EVENT_PATH':''},clear=True):
                with self.assertRaisesRegex(RuntimeError,'Missing candidate dispatch'):
                    release.identity()

    def test_artifact_file_set_has_no_mixing_or_log_as_release_asset(self):
        self.assertNotIn(release.LOG,release.SIGNED_FILES)
        self.assertNotIn(release.RECEIPT,release.SIGNED_FILES)
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            for name in release.INCOMING_FILES:(folder/name).write_bytes(b'synthetic fixture')
            release.exact_files(folder,release.INCOMING_FILES)
            (folder/'compositor-default.pkg.tar.zst').write_bytes(b'synthetic default')
            with self.assertRaisesRegex(RuntimeError,'Unexpected candidate artifact'):
                release.exact_files(folder,release.INCOMING_FILES)

    def test_actual_compiler_ordinary_local_release_not_arch_admission(self):
        # Actual local build proof is distinct from the official Arch job.
        # A synthetic record from a different checkout remains unacceptable.
        artifact={'reason':'compiler-artifact','target':{'name':'compositor','kind':['bin'],'crate_types':['bin'],
                    'src_path':'/local/compositor-release-eb53d7b/src/main.rs'},
                  'features':[c.FEATURE],'fresh':False,'profile':{'opt_level':'3','debug_assertions':False,'test':False},
                  'executable':'/local/target/release/compositor',
                  'manifest_path':'/local/compositor-release-eb53d7b/Cargo.toml',
                  'package_id':'path+file:///local/compositor-release-eb53d7b#compositor@0.1.0'}
        log=json.dumps(artifact)+'\n{"reason":"build-finished","success":true}\n'
        with self.assertRaisesRegex(RuntimeError,'Wrong actual release candidate'):
            c.verify_compiler_artifact(log)

    def test_candidate_signer_only_two_fixed_stage_modes(self):
        script=(release.ROOT/'ci/sign-batch.sh').read_text()
        self.assertIn('default:0)',script)
        self.assertIn('unified-candidate:1)',script)
        self.assertIn('env -u SIGNING_KEY python3 ci/batch-release.py stage',script)
        self.assertIn('env -u SIGNING_KEY python3 ci/release-unified-candidate.py stage',script)
        self.assertEqual(script.count('gpg --batch --import'),1)
        self.assertIn('Unknown signing admission path',script)

    def test_publish_existing_tag_refuses_before_any_write(self):
        with patch.object(release,'identity',return_value={'build_head':'a'*40}), \
             patch.object(release,'verify_signed'), \
             patch.object(release.subprocess,'check_output',return_value='existing-tag\n'), \
             patch.object(release,'run') as action:
            with self.assertRaisesRegex(RuntimeError,'already exists'):release.publish()
            action.assert_not_called()

    def test_explicit_workflow_no_automatic_candidate_event_or_pages_permission(self):
        workflow=release.ROOT/'.github/workflows/build-packages.yml'
        self.assertFalse((workflow.parent/'publish-unified-candidate.yml').exists())
        data=workflow.read_text()
        ordinary,candidate=data.split('  # Explicit candidate:',1)
        self.assertIn('workflow_dispatch:',ordinary)
        self.assertIn('push:',ordinary)
        self.assertIn('schedule:',ordinary)
        self.assertIn('default: ordinary',ordinary)
        self.assertEqual(ordinary.count("github.event_name != 'workflow_dispatch' || inputs.release_mode == 'ordinary'"),2)
        self.assertEqual(candidate.count("github.event_name == 'workflow_dispatch' && inputs.release_mode == 'unified-candidate'"),3)
        self.assertIn('needs: candidate_build',candidate)
        self.assertIn('needs: candidate_sign',candidate)
        self.assertNotIn('pages: write',candidate)
        self.assertEqual(candidate.count('secrets.MEDUSA_SIGNING_KEY'),1)
        self.assertEqual(candidate.count('contents: write'),1)
        self.assertIn('bash ci/sign-batch.sh unified-candidate',candidate)
        self.assertIn(release.TAG,ordinary)

    def test_recipe_runtime_dep_not_installed_during_build(self):
        text=(release.SOURCE_DIR/'PKGBUILD').read_text()
        self.assertIn("package_compositor-unified-candidate() {\n  depends+=('"+c.SHELL_DEP+"')",text)
        wrapper=(release.ROOT/'ci/build-lawn-unified-candidate.sh').read_text()
        self.assertNotIn('--nodeps',wrapper)
        self.assertNotIn('pacman -U',wrapper)
        self.assertNotIn('SIGNING_KEY',wrapper)


if __name__=='__main__':unittest.main(verbosity=2)
