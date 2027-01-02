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
        plan=copy.deepcopy(p.PLAN);old=plan['lawn']['lawn-settings']
        new={**old,'source':GOOD,'version':s.next_version(old['version'],GOOD)}
        record={'previous':old,**{k:'c'*64 for k in ('base_db_sha256','base_files_sha256','base_provenance_sha256','base_provenance_signature_sha256','archive_sha256','archive_signature_sha256')}}
        result=s.change_plan(plan,'lawn-settings',new,record)
        self.assertEqual(result['active_upgrade'],'lawn-settings-r'+old['version'].split('.r')[1].split('.')[0])
        self.assertEqual(result['lawn']['lawn-settings']['version'],s.next_version(old['version'],GOOD))
        self.assertEqual(result['lawn']['lawn-compositor'],plan['lawn']['lawn-compositor'])
        self.assertEqual(result['bundle'],plan['bundle'])
        with self.assertRaises(RuntimeError):s.change_plan(result,'lawn-settings',new,record)
        with self.assertRaises(RuntimeError):s.change_plan(plan,'lawn-settings',{**new,'version':old['version']},record)
        with self.assertRaises(RuntimeError):s.next_version('0.1.0.rbad',GOOD)

    def test_retired_standalone_sources_are_not_planned_or_resolved(self):
        import importlib
        resolver=importlib.import_module('resolve-lawn-locks')
        for name in ('lawn-dock','lawn-panel','lawn-launcher'):
            self.assertNotIn(name,s.ORDER)
            self.assertNotIn(name,p.LAWN)
            with self.assertRaisesRegex(RuntimeError,'Retired or unknown source'):
                s.build_metadata(name,None,GOOD,{},lambda *_:self.fail('unexpected source read'))
            with patch.object(resolver,'checkout') as checkout:
                with self.assertRaisesRegex(RuntimeError,'Retired or unknown source'):
                    resolver.resolve_package(Path('unused'),name,GOOD)
                checkout.assert_not_called()

    def test_pending_success_dispatches_only_exact_completed_build(self):
        name='lawn-settings';meta={**p.LAWN[name],'build_head':s.PLACEHOLDER}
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

    def test_path_dependency_main_snapshot_and_legacy_pin(self):
        legacy = r'^toolkit=([0-9a-f]{40})$'
        with patch.object(s,'main_sha',return_value=GOOD) as main:
            self.assertEqual(s.toolkit_from_prepare(f'toolkit_ref=refs/heads/main\ntoolkit={OLD}\n'.encode(),legacy),GOOD)
            main.assert_called_once_with(s.TOOLKIT_REPO)
            self.assertEqual(s.toolkit_from_prepare(f'toolkit={OLD}\n'.encode(),legacy),OLD)
            for marker in (b'toolkit_ref=refs/heads/dev',b'toolkit_ref=refs/heads/main\ntoolkit_ref=refs/heads/main'):
                with self.assertRaises(RuntimeError):s.toolkit_from_prepare(marker,legacy)

    def test_git_dependency_branch_main_exact_lock_and_legacy(self):
        repo=s.TOOLKIT_REPO; url='https://github.com/'+repo
        def pkg(source,name='lawn-toolkit'): return {'name':name,'source':source}
        locked=f'git+{url}?branch=main#{GOOD}'
        deps={'git':url,'branch':'main'}
        packages=[pkg(locked),pkg(locked,'lawn-locale-icu')]
        with patch.object(s,'main_sha',return_value=GOOD):
            self.assertEqual(s.git_dependency_revision(deps,packages,'lawn-toolkit',repo),GOOD)
            for bad in ([pkg(locked),pkg(locked)], [pkg(locked), pkg(f'git+{url}?branch=main#{OLD}','lawn-locale-icu')], [pkg(f'git+{url}?rev={GOOD}#{GOOD}')], [pkg(f'git+https://example.invalid/lawn-toolkit?branch=main#{GOOD}')]):
                with self.assertRaises(RuntimeError):s.git_dependency_revision(deps,bad,'lawn-toolkit',repo)
            with self.assertRaises(RuntimeError):s.git_dependency_revision({**deps,'branch':'dev'},packages,'lawn-toolkit',repo)
        with patch.object(s,'main_sha',return_value=OLD), patch.object(s,'gh',return_value={'status':'ahead','behind_by':0}) as compare:
            self.assertEqual(s.git_dependency_revision(deps,packages,'lawn-toolkit',repo),GOOD)
            compare.assert_called_once_with(repo,f'compare/{GOOD}...{OLD}?per_page=1')
        with patch.object(s,'main_sha',return_value=OLD), patch.object(s,'gh',return_value={'status':'diverged','behind_by':1}):
            with self.assertRaises(RuntimeError):s.git_dependency_revision(deps,packages,'lawn-toolkit',repo)
        self.assertEqual(s.git_dependency_revision({'git':url,'rev':OLD},[pkg(f'git+{url}?rev={OLD}#{OLD}')],'lawn-toolkit',repo),OLD)

    def test_settings_legal_source_notice_without_old_runtime_dependency(self):
        notice=b'exact retained source notice fixture';sha=s.digest(notice)
        with patch.object(p,'LAUNCHER_SELECTION_NOTICE_SHA',sha):
            self.assertEqual(s.settings_source_notice([],lambda path:notice if path==p.LAUNCHER_SELECTION_NOTICE else self.fail(path)),
                             {p.LAUNCHER_SELECTION_NOTICE:sha})
            with self.assertRaisesRegex(RuntimeError,'retired Launcher selection'):
                s.settings_source_notice([{'name':'lawn-launcher-selection'}],lambda _:self.fail('unexpected read'))
            with self.assertRaisesRegex(RuntimeError,'source notice mismatch'):
                s.settings_source_notice([],lambda _:b'changed')

    def test_exact_shell_wire_extraction_fails_closed_on_missing_or_changed_schema(self):
        # Synthetic XML patch fixture only, not an accepted Toolkit profile.
        names=sorted(s.SHELL_WIRE)
        def patch_for(paths):
            return b''.join(b'--- /dev/null\n+++ b/'+n.encode()+
                b'\n@@ -0,0 +1,1 @@\n+<protocol/>\n' for n in paths)
        good=patch_for(names)
        def shell(data):
            return {'source':GOOD,'toolkit':OLD,'native':{'overlay_files':{'fixture.patch':s.digest(data)}}}
        with patch.object(s.optional_apps,'validate'):
            xml=s.shell_wire_xml(shell(good),lambda *_:good)
            self.assertEqual(set(xml),s.SHELL_WIRE)
            with self.assertRaisesRegex(RuntimeError,'Different exact Shell overlay'):
                s.shell_wire_xml(shell(good),lambda *_:good+b'\n')
            for data in (patch_for(names[:-1]),patch_for(names+[names[0]])):
                with self.assertRaises(RuntimeError):
                    s.shell_wire_xml(shell(data),lambda *_:data)

    def test_panel_v2_wire_replay_requires_exact_context_and_result(self):
        # Pure artificial fixture, not an additionally qualified source.
        names=sorted(s.PANEL_V2_WIRE_DIGESTS)
        def section(name):
            return (b'--- a/'+name.encode()+b'\n+++ b/'+name.encode()+
                    b'\n@@ -1,2 +1,3 @@\n A\n-B\n+C\n+D\n')
        good=b''.join(section(name) for name in names)
        base={name:b'A\nB\nend\n' for name in names}
        expected={name:s.digest(b'A\nC\nD\nend\n') for name in names}
        with patch.object(s,'PANEL_V2_WIRE_DIGESTS',expected):
            result=base.copy();s.replay_panel_v2_wire(result,good)
            self.assertEqual(result,{name:b'A\nC\nD\nend\n' for name in names})
            for bad in (good.replace(b'-B\n',b'-X\n',1),
                        good.replace(b'+1,3',b'+2,3',1),
                        good.replace(b'-1,2',b'-2,2',1),
                        good.replace(b'+1,3',b'+1,4',1),
                        good.replace(b'+D\n',b'+E\n',1),
                        good.removesuffix(section(names[-1])),
                        good+section(names[0]),
                        good+section('unexpected.xml')):
                with self.subTest(bad=bad),self.assertRaises(RuntimeError):
                    s.replay_panel_v2_wire(base.copy(),bad)

    def test_transient_wire_requires_both_exact_new_contracts(self):
        # Small artificial XML fixtures, not production-qualified profiles.
        base={name:b'A\nB\n' for name in s.SHELL_WIRE}
        role='src/fast/lawn_shell_host/lawn-shell-role-v1.xml'
        transient=b'<transient/>\n'
        def add(name,data):
            lines=data.splitlines(keepends=True)
            return (b'--- /dev/null\n+++ b/'+name.encode()+b'\n@@ -0,0 +1,'+
                    str(len(lines)).encode()+b' @@\n'+b''.join(b'+'+line for line in lines))
        def change(name,old,new):
            return (b'--- a/'+name.encode()+b'\n+++ b/'+name.encode()+
                    b'\n@@ -1,2 +1,2 @@\n A\n-'+old+b'\n+'+new+b'\n')
        panel_names=set(s.PANEL_V2_WIRE_DIGESTS)
        panel=b''.join(change(n,b'B',b'C') for n in sorted(panel_names))
        edge=change(role,b'C',b'D')
        files={'base.patch':b''.join(add(n,v) for n,v in sorted(base.items())),
               s.PANEL_V2_WIRE_PATCH:panel, s.EDGE_WIRE_PATCH:edge,
               'transient.patch':add(s.TRANSIENT_WIRE,transient)}
        def run(data):
            shell={'toolkit':s.optional_apps.TRANSIENT_TOOLKIT,
                   'native':{'overlay_files':{n:s.digest(v) for n,v in data.items()}}}
            return s.shell_wire_xml(shell,lambda _repo,_rev,path:data[path])
        with patch.object(s.optional_apps,'validate'), \
                patch.object(s,'PANEL_V2_WIRE_DIGESTS',{n:s.digest(b'A\nC\n') for n in panel_names}), \
                patch.object(s,'EDGE_WIRE_DIGESTS',{role:s.digest(b'A\nD\n')}), \
                patch.object(s,'TRANSIENT_WIRE_SHA',s.digest(transient)):
            result=run(files)
            self.assertEqual(result[role],b'A\nD\n')
            self.assertEqual(result[s.TRANSIENT_WIRE],transient)
            for bad in ({n:v for n,v in files.items() if n!=s.EDGE_WIRE_PATCH},
                        {n:v for n,v in files.items() if n!='transient.patch'},
                        {**files,s.EDGE_WIRE_PATCH:edge.replace(b'+D',b'+E')},
                        {**files,'transient.patch':add(s.TRANSIENT_WIRE,b'<other/>\n')}):
                with self.assertRaises(RuntimeError):
                    run(bad)

    def test_settings_preferences_exact_read_only_framework_lock(self):
        repo='os-medusa/lawn-framework';url='https://github.com/'+repo
        dep={'git':url,'branch':'main','default-features':False}
        rows=[{'name':'lawn-preferences','source':f'git+{url}?branch=main#{GOOD}'},
              {'name':'lawn-clients','source':f'git+{url}?branch=main#{GOOD}'}]
        with patch.object(s,'main_sha',return_value=GOOD):
            s.settings_preferences_dependency({'lawn-preferences':dep},rows,GOOD)
            with self.assertRaisesRegex(RuntimeError,'different Framework revision'):
                s.settings_preferences_dependency({'lawn-preferences':dep},rows,OLD)
        for bad in ({**dep,'default-features':True},{**dep,'features':['dock-material-write']},
                    {**dep,'optional':True}):
            with self.assertRaisesRegex(RuntimeError,'read-only Framework'):
                s.settings_preferences_dependency({'lawn-preferences':bad})

    def test_canonical_source_pair_requires_normal_recipe_and_exact_wire(self):
        recipe=b"pkgbase=compositor\npkgname=('compositor')\npackage_compositor() {\n  depends+=('lawn-shell')\n}\n"
        notice=b'retained source notice';notice_sha=s.digest(notice)
        lawn={'lawn-compositor':{'source':GOOD},
              'lawn-settings':{'source':OLD,'native':{'notices':{p.LAUNCHER_SELECTION_NOTICE:notice_sha}}},
              'lawn-shell':{'source':GOOD}}
        def read(repo,sha,path):
            if path=='Cargo.toml':
                if repo=='os-medusa/lawn-settings':
                    return b'[dependencies.lawn-preferences]\ngit="https://github.com/os-medusa/lawn-framework"\nbranch="main"\ndefault-features=false\n'
                return b'[dependencies]\n'
            if path=='packaging/arch/PKGBUILD':return recipe
            if path==p.LAUNCHER_SELECTION_NOTICE:return notice
            if path.startswith('protocols/'):return b'<protocol/>\n'
            self.fail(path)
        with patch.object(p,'LAUNCHER_SELECTION_NOTICE_SHA',notice_sha),patch.object(s,'shell_wire_xml',return_value={'src/fixture.xml':b'<protocol/>\n'}):
            s.require_desktop_sources(lawn,read)
            with self.assertRaisesRegex(RuntimeError,'Different exact compositor/Shell'):
                s.require_desktop_sources(lawn,lambda repo,sha,path:b'changed' if path.startswith('protocols') else read(repo,sha,path))
            with self.assertRaisesRegex(RuntimeError,'Canonical compositor source'):
                s.require_desktop_sources(lawn,lambda repo,sha,path:b'pkgname=compositor\n' if path=='packaging/arch/PKGBUILD' else read(repo,sha,path))

    def test_compositor_receipts_updated_without_weakening_package_envelope(self):
        old=p.LAWN['lawn-compositor'];seen=[]
        url='https://github.com/os-medusa/lawn-toolkit.git'
        lock=f'[[package]]\nname="lawn-toolkit"\nsource="git+{url}?branch=main#{GOOD}"\n'.encode()
        def read(repo,sha,path):
            seen.append(path)
            if path=='Cargo.toml':return f'[package]\nlicense="{p.compositor_license_profile(old)}"\n[dependencies]\nlawn-toolkit = {{ git = "{url}", branch = "main" }}\n'.encode()
            if path=='Cargo.lock':return lock
            if path=='packaging/arch/PKGBUILD':
                return b"pkgbase=compositor\npkgname=('compositor')\npackage_compositor() {\n  depends+=('lawn-shell')\n}\n"
            return path.encode()
        # The actual promotion path uses build-only for current GLES main.
        # Do not fetch a synthetic source revision; assert the independent
        # package payload validator is still invoked against the new metadata.
        def payload(meta):
            meta['compositor']['fixed_payload_sha256']=old['compositor']['fixed_payload_sha256']
            meta['compositor']['layout_sha256']=old['compositor']['layout_sha256']
        with patch.object(s,'main_sha',return_value=GOOD), patch.object(s,'compositor_snapshot_payload',side_effect=payload) as verify:
            meta=s.build_metadata('lawn-compositor',old,GOOD,{'source':GOOD,'policy':'build-only','result':'not-run'},read)
            verify.assert_called_once_with(meta)
        self.assertEqual(meta['toolkit'],GOOD)
        self.assertEqual(meta['compositor']['cargo_lock_sha256'],s.digest(lock))
        self.assertEqual(meta['compositor']['fixed_payload_sha256'],old['compositor']['fixed_payload_sha256'])
        self.assertEqual(meta['compositor']['layout_sha256'],old['compositor']['layout_sha256'])


if __name__=='__main__':unittest.main(verbosity=2)
