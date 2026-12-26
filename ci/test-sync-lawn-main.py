#!/usr/bin/env python3
"""Offline tests: source readiness, monotone plan, and independent receipts."""
import copy
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch
import promote as p

HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('sync',HERE/'sync-lawn-main.py')
s=importlib.util.module_from_spec(spec);spec.loader.exec_module(s)
spec=importlib.util.spec_from_file_location('pins',HERE/'shell-pins.py')
pins=importlib.util.module_from_spec(spec);spec.loader.exec_module(pins)
GOOD='a'*40; OLD='b'*40; REPO='os-medusa/lawn-dock'


class TestSync(unittest.TestCase):
    def run_record(self, id=41, result='success', **extra):
        return {'id':id,'head_sha':GOOD,'head_branch':'main','head_repository':{'full_name':REPO},
                'path':'.github/workflows/check.yml','event':'push','status':'completed','conclusion':result,**extra}

    def test_latest_exact_success_requires_real_jobs_and_artifacts(self):
        good=self.run_record()
        def g(repo, path):
            self.assertEqual(repo,REPO)
            if 'workflows/' in path: return {'workflow_runs':[good]}
            if 'jobs?' in path: return {'jobs':[{'conclusion':'success'}]}
            if 'artifacts?' in path: return {'artifacts':[{'name':'evidence','id':73,'size_in_bytes':12,'expired':False}]}
            self.fail(path)
        with patch.object(s,'gh',side_effect=g):
            self.assertEqual(s.exact_source_run(REPO,GOOD,'check.yml',{'push'},['evidence']),{'run_id':41,'artifacts':{'evidence':73}})
            self.assertIsNone(s.exact_source_run(REPO,GOOD,'check.yml',{'push'},['missing']))
        for bad in [self.run_record(42,'failure'),self.run_record(42,'success',status='in_progress')]:
            with patch.object(s,'gh',return_value={'workflow_runs':[good,bad]}):
                self.assertIsNone(s.exact_source_run(REPO,GOOD,'check.yml',{'push'}))
        for bad in [self.run_record(head_branch='topic'),self.run_record(head_repository={'full_name':'untrusted/repo'}),self.run_record(event='pull_request'),self.run_record(head_sha=OLD)]:
            with patch.object(s,'gh',return_value={'workflow_runs':[bad]}):
                self.assertIsNone(s.exact_source_run(REPO,GOOD,'check.yml',{'push'}))
        with patch.object(s,'gh',side_effect=lambda r,q:{'workflow_runs':[good]} if 'workflows/' in q else {'jobs':[{'conclusion':'skipped'}]}):
            self.assertIsNone(s.exact_source_run(REPO,GOOD,'check.yml',{'push'}))

    def test_version_and_record(self):
        plan=copy.deepcopy(p.PLAN);old=plan['lawn']['lawn-dock'];new={**old,'source':GOOD,'version':s.next_version(old['version'],GOOD)}
        record={'previous':old,**{k:'c'*64 for k in ('base_db_sha256','base_files_sha256','base_provenance_sha256','base_provenance_signature_sha256','archive_sha256','archive_signature_sha256')}}
        result=s.change_plan(plan,'lawn-dock',new,record)
        self.assertEqual(result['active_upgrade'], 'lawn-dock-r'+old['version'].split('.r')[1].split('.')[0])
        self.assertEqual(result['lawn']['lawn-dock']['version'],s.next_version(old['version'],GOOD))
        self.assertEqual(result['lawn']['lawn-panel'],plan['lawn']['lawn-panel'])
        self.assertEqual(result['bundle'],plan['bundle'])
        self.assertEqual(pins.pins(result,'dock')[1],new['version'])
        self.assertEqual(pins.pins(result,'dock')[4],old['version'])
        with self.assertRaises(RuntimeError):s.change_plan(result,'lawn-dock',new,record)
        with self.assertRaises(RuntimeError):s.change_plan(plan,'lawn-dock',{**new,'version':old['version']},record)
        with self.assertRaises(RuntimeError):s.next_version('0.1.0.rbad',GOOD)

    def test_native_metadata_gathers_independent_source_receipts(self):
        old=p.upgrades()['lawn-dock-r3']['previous'];seen=[]
        def read(repo,sha,path):
            seen.append((repo,sha,path))
            if path=='scripts/prepare-deps.sh':return f'toolkit={"d"*40}\nframework={"e"*40}\n'.encode()
            if path==p.GPUI_BASE_SOURCE_NOTICE:return b'official-notice-fixture'
            if path=='Cargo.lock':return f'[[package]]\nname="gpui-base"\nversion="1.1.0"\nchecksum="{s.BASE_SHA}"\n'.encode()
            return (repo+' '+sha+' '+path).encode()
        with patch.object(p,'GPUI_BASE_NOTICE_SHA',s.digest(b'official-notice-fixture')):
            meta=s.build_metadata('lawn-dock',old,GOOD,{'source':GOOD},read)
            self.assertEqual(meta['native']['notices'][p.GPUI_BASE_SOURCE_NOTICE],p.GPUI_BASE_NOTICE_SHA)
            self.assertEqual(meta['native']['notices'][p.GPUI_BASE_NOTICE],p.GPUI_BASE_NOTICE_SHA)
            self.assertIn('usr/share/licenses/lawn-dock/'+p.GPUI_BASE_SOURCE_NOTICE,p.native_payload_files('lawn-dock',meta))
            invalid=copy.deepcopy(meta); invalid['native']['notices'][p.GPUI_BASE_SOURCE_NOTICE]='0'*64
            with self.assertRaises(RuntimeError):p.native_receipts(invalid,'lawn-dock')
        self.assertEqual(meta['toolkit'],'d'*40);self.assertEqual(meta['framework'],'e'*40)
        self.assertIn(('os-medusa/lawn-toolkit','d'*40,'LICENSE'),seen)
        self.assertIn(('os-medusa/lawn-framework','e'*40,'LICENSES/Chromium-BSD-3-Clause.txt'),seen)
        self.assertIn('usr/share/licenses/lawn-dock/gpui-base/LICENSE-APACHE',p.native_payload_files('lawn-dock',meta))
        self.assertNotIn('usr/share/licenses/lawn-dock/gpui-base/LICENSE-APACHE',p.native_payload_files('lawn-dock',old))
        meta['native']['notices'][p.GPUI_BASE_NOTICE]='0'*64
        with self.assertRaises(RuntimeError):p.native_receipts(meta,'lawn-dock')

    def test_pending_success_dispatches_only_exact_completed_build(self):
        name='lawn-dock';meta={**p.LAWN[name],'build_head':s.PLACEHOLDER}
        run=self.run_record(head_repository={'full_name':p.REPO},path=meta['workflow'],event='workflow_dispatch')
        with patch.dict(p.LAWN,{name:meta}), patch.object(p,'github_main',return_value=GOOD), patch.object(s,'gh',return_value={'workflow_runs':[run]}), patch.object(p,'run_info') as checked:
            self.assertEqual(s.pending_action(name,False),(False,'41',False))
            checked.assert_called_once_with(name,'41',GOOD)
        with patch.dict(p.LAWN,{name:{**meta,'build_head':GOOD}}), patch.object(p,'github_main',return_value=OLD), patch.object(s,'gh',return_value={'workflow_runs':[run]}), patch.object(p,'run_info') as checked:
            self.assertEqual(s.pending_action(name,False),(False,'41',True))
            checked.assert_called_once_with(name,'41',None)
        with patch.dict(p.LAWN,{name:meta}), patch.object(p,'github_main',return_value=GOOD), patch.object(s,'gh',return_value={'workflow_runs':[{**run,'status':'in_progress'}]}):
            self.assertEqual(s.pending_action(name,False),(False,'',False))
        with patch.dict(p.LAWN,{name:meta}), patch.object(p,'github_main',return_value=GOOD), patch.object(s,'gh',return_value={'workflow_runs':[dict(run,conclusion='failure')]}):
            self.assertEqual(s.pending_action(name,False),(False,'',False))
            self.assertEqual(s.pending_action(name,True),(True,'',False))

    def test_initial_settings_has_exact_catalog_boundary(self):
        meta={'version':'0.1.0.r1.aaaaaaaaaaaa-1','source':GOOD,'toolkit':OLD,'framework':OLD,
              'native':{'cargo_lock_sha256':'b'*64,'desktop_sha256':'c'*64,
                        'notices':{k:'d'*64 for k in p.SETTINGS_NOTICES}}}
        name='lawn-settings';digest='1'*64
        with patch.dict(p.LAWN,{name:meta}), patch.dict(p.PACKAGES,{name:meta}), patch.dict(p.PLAN,{'initial_settings_base':digest}):
            self.assertEqual(p.adding_component(digest),name)
            self.assertNotIn(name,p.base_catalog(digest))
            self.assertIn(name,p.base_catalog('2'*64))
            self.assertIn(p.SETTINGS_DESKTOP,p.native_payload_files(name,meta))
            receipts=p.native_receipts(meta,name)
            self.assertIn(b'cargo-lock-sha256',receipts['usr/share/lawn-settings/native-deps.tsv'])
            changed=copy.deepcopy(meta);changed['native']['notices'].pop('LICENSE')
            with self.assertRaises(RuntimeError):p.native_receipts(changed,name)

    def test_compositor_receipts_updated_without_weakening_package_envelope(self):
        old=p.LAWN['lawn-compositor'];seen=[]
        def read(repo,sha,path):
            seen.append(path)
            if path=='Cargo.toml':return f'lawn-toolkit = {{ git = "https://github.com/os-medusa/lawn-toolkit.git", rev = "{"d"*40}" }}\n'.encode()
            return path.encode()
        meta=s.build_metadata('lawn-compositor',old,GOOD,{'source':GOOD},read)
        self.assertEqual(meta['toolkit'],'d'*40)
        self.assertEqual(meta['compositor']['cargo_lock_sha256'],s.digest(b'Cargo.lock'))
        self.assertEqual(meta['compositor']['fixed_payload_sha256'],old['compositor']['fixed_payload_sha256'])
        self.assertEqual(meta['compositor']['feature_graph_sha256'],old['compositor']['feature_graph_sha256'])
        self.assertEqual(meta['compositor']['layout_sha256'],old['compositor']['layout_sha256'])


if __name__=='__main__':unittest.main(verbosity=2)
