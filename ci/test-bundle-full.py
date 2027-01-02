#!/usr/bin/env python3
"""Synthetic split package admission and atomic suite publication contracts."""
import copy
import hashlib
import importlib
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import tarfile
import unittest
from unittest.mock import patch

import bundle_full as b
import promote as p
batch=importlib.import_module('batch-release')


def digest(data):return hashlib.sha256(data).hexdigest()


def elf(interpreter=False,needed=False):
    h=bytearray(64);h[:7]=b'\x7fELF\x02\x01\x01'
    struct.pack_into('<HHIQQQIHHHHHH',h,16,3,62,1,1,64,0,0,64,56,1,0,0,0)
    if needed:return bytes(h)+struct.pack('<IIQQQQQQ',2,0,120,0,0,32,32,8)+struct.pack('<qQqQ',1,1,0,0)
    return bytes(h)+struct.pack('<IIQQQQQQ',3 if interpreter else 1,0,0,0,0,0,0,0)


class SuiteTests(unittest.TestCase):
    def setUp(self):
        self.s=copy.deepcopy(p.PLAN['bundle_suite'])
        self.fixed={key:key.encode() for key in b.PORTAL_ASSETS|{'LICENSE','Cargo.lock'}}
        self.notice={'example-1.0/LICENSE':b'Fixture license'}
        self.s['fixed_files']={k:digest(v) for k,v in self.fixed.items()}
        self.s['cargo_lock_sha256']=self.s['fixed_files']['Cargo.lock']
        self.s['notices']={k:digest(v) for k,v in self.notice.items()}
    def fixture(self,name):
        info='\n'.join(['pkgbase = bundle','license = MIT',*('depend = '+d for d in sorted(b.deps(name,self.s)))])+'\n'
        if name in ('bundle-cli',b.META):info+='optdepend = bundle-runtime='+self.s['version']+': construct portable Bundle applications\n'
        files={'.PKGINFO':info.encode(),'.BUILDINFO':b'fixture','.MTREE':b'fixture'}
        if name!=b.META:
            lic,lock,rec,prefix=b.common_paths(name)
            files.update({b.binary(name):elf(),lic:self.fixed['LICENSE'],lock:self.fixed['Cargo.lock'],rec:b.receipt(name,self.s)})
            if name=='bundle-portal':files.update({k:self.fixed[k] for k in b.PORTAL_ASSETS})
            if name in b.RUST_COMPONENTS:files.update({prefix+k:v for k,v in self.notice.items()})
        return files,info
    def verify(self,name,files=None,info=None,mutation=None):
        dummy,default_info=self.fixture(name)
        with tempfile.TemporaryDirectory() as temp:
            tar=Path(temp)/'package.tar';compressed=Path(str(tar)+'.zst')
            with tarfile.open(tar,'w') as a:
                for key,data in (dummy if files is None else files).items():
                    m=tarfile.TarInfo(key);m.size=len(data);m.uid=m.gid=0;m.mode=0o755 if key.startswith('usr/bin/') else 0o644
                    if mutation:mutation(m)
                    a.addfile(m,io.BytesIO(data))
            subprocess.run(['zstd','-q','-f',str(tar),'-o',str(compressed)],check=True)
            b.verify_package(compressed,default_info if info is None else info,name,self.s,p.verify_native_elf)
    def test_exact_components(self):
        for name in b.SUITE:self.verify(name)
        self.assertTrue(set(b.SUITE)<=set(batch.NAMES))
        self.assertFalse(set(b.SUITE)&batch.META_DEPENDS)
        self.assertEqual(b.deps(b.META,self.s),{n+'='+self.s['version'] for n in ('bundle-cli','bundle-portal','bundle-manager')})
        self.assertEqual(p.PLAN['bundle']['version'],'0.4.0rc2-1')
    def test_missing_tamper_extra(self):
        for name in b.SUITE:
            files,info=self.fixture(name)
            for key in files:
                with self.subTest(name=name,key=key),self.assertRaises(RuntimeError):self.verify(name,{k:v for k,v in files.items() if k!=key})
            with self.assertRaises(RuntimeError):self.verify(name,{**files,'usr/bin/unknown':b'x'})
            with self.assertRaises(RuntimeError):self.verify(name,files,info+'replaces = bundle-portal\n')
            if name!=b.META:
                for key in files:
                    if key.startswith('usr/share/'):
                        with self.subTest(name=name,key=key),self.assertRaises(RuntimeError):self.verify(name,{**files,key:b'tampered'})
    def test_meta_never_requires_runtime(self):
        files,info=self.fixture(b.META)
        with self.assertRaises(RuntimeError):self.verify(b.META,files,info+'depend = bundle-runtime='+self.s['version']+'\n')
        with self.assertRaises(RuntimeError):self.verify(b.META,files,info.replace('optdepend =','unknown ='))
    def test_static_only(self):
        for name in ('bundle-cli','bundle-runtime'):
            files,_=self.fixture(name)
            for data in (elf(interpreter=True),elf(needed=True)):
                with self.assertRaises(RuntimeError):self.verify(name,{**files,b.binary(name):data})
        files,_=self.fixture('bundle-manager');self.verify('bundle-manager',{**files,b.binary('bundle-manager'):elf(interpreter=True)})
    def test_revision_and_generation(self):
        previous=copy.deepcopy(self.s);snapshot={k:self.s[k] for k in b.SNAPSHOT_FIELDS}
        self.assertEqual(b.next_plan(previous,snapshot),previous)
        with self.assertRaises(RuntimeError):b.next_plan(previous,{**snapshot,'source_tree':'e'*40})
        new=b.next_plan(previous,{**snapshot,'source':'a'*40});self.assertEqual(new['generation'],previous['generation']+1)
        self.assertTrue(new['version'].endswith('.aaaaaaaaaaaa-1'))
        with self.assertRaises(RuntimeError):b.next_plan(previous,{**snapshot,'source':'b'*40,'upstream_version':'0.3.0'})
    def legacy(self):
        legacy=p.PLAN['bundle'];return {'bundle-portal':{'version':legacy['version'],'filename':f"bundle-portal-{legacy['version']}-x86_64.pkg.tar.zst",'sha256':legacy['sha256']}}
    def suite(self,s):
        db={};prior={}
        for name in b.SUITE:
            db[name]={'version':s['version'],'filename':f"{name}-{s['version']}-x86_64.pkg.tar.zst",'sha256':'1'*64}
            prior[name]={**db[name],'source':s['source'],'license_profile':'MIT','bundle_suite':s}
        return db,prior
    @patch.dict(os.environ,{"BUNDLE_PLAN_ACCEPTED":"true"})
    def test_atomic_group_status(self):
        desired=p.PLAN['bundle_suite'];legacy=self.legacy()
        built={name:{'state':'built','filename':batch.package_filename(name)} for name in b.SUITE}
        batch.validate_bundle_status(built,legacy,{})
        with self.assertRaises(RuntimeError):batch.validate_bundle_status({**built,'bundle-runtime':{'state':'failed','filename':''}},legacy,{})
        fallback={name:{'state':'failed','filename':''} for name in b.SUITE}
        fallback['bundle-portal']={'state':'fallback','filename':legacy['bundle-portal']['filename']}
        batch.validate_bundle_status(fallback,legacy,{})
        db,prior=self.suite(desired)
        cached={name:{'state':'cached','filename':db[name]['filename']} for name in b.SUITE}
        batch.validate_bundle_status(cached,db,prior)
        changed=copy.deepcopy(prior);changed['bundle-manager']['source']='d'*40
        with self.assertRaises(RuntimeError):b.previous_suite(db,changed,p.PLAN)
        with self.assertRaises(RuntimeError):b.previous_suite({k:v for k,v in db.items() if k!='bundle-runtime'},prior,p.PLAN)
        with self.assertRaises(RuntimeError):batch.validate_bundle_status(built,db,prior)
        with self.assertRaises(RuntimeError):batch.validate_bundle_status({**cached,'bundle-runtime':{'state':'fallback','filename':db['bundle-runtime']['filename']}},db,prior)
    def test_failed_compiler_preserves_legacy(self):
        legacy=self.legacy();desired=p.PLAN['bundle_suite']
        with tempfile.TemporaryDirectory() as td:
            out=Path(td)
            def fail(folder):
                (folder/'bundle-cli'/'partial').write_text('not a package');raise RuntimeError('fixture compile failed')
            with patch.object(batch,'resolved_bundle_matches'),patch.object(batch,'compile_bundle_suite',side_effect=fail),patch.object(batch,'fetch_signed'),patch.object(batch,'check_legacy_portal'):
                state=batch.build_bundle_suite(out,legacy,{},None)
            self.assertEqual(state['bundle-portal']['state'],'fallback')
            self.assertTrue(all(state[n]['state']=='failed' for n in b.SUITE if n!='bundle-portal'))
            self.assertFalse((out/'bundle-cli'/'partial').exists())
    def test_unresolved_upstream_never_builds(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(batch,'resolved_bundle_matches',side_effect=RuntimeError('failed resolution')),patch.object(batch,'compile_bundle_suite',side_effect=AssertionError('unexpected stale build')),patch.object(batch,'fetch_signed'),patch.object(batch,'check_legacy_portal'):
                state=batch.build_bundle_suite(Path(td),self.legacy(),{},None)
            self.assertEqual(state['bundle-portal']['state'],'fallback')

    def test_unaccepted_matching_resolution_never_builds(self):
        # A resolver matching the current pin never substitutes for prepare's
        # independent ancestry/tree/source qualification.
        desired=p.PLAN['bundle_suite'];snapshot={'state':'resolved',**{k:desired[k] for k in b.SNAPSHOT_FIELDS}}
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);resolved=root/'resolved-locks';resolved.mkdir();(resolved/'bundle-suite.json').write_text(json.dumps(snapshot))
            cwd=Path.cwd()
            try:
                os.chdir(root);out=root/'incoming';out.mkdir()
                with patch.dict(os.environ,{'BUNDLE_PLAN_ACCEPTED':'false'}),patch.object(batch,'compile_bundle_suite',side_effect=AssertionError('must not build')),patch.object(batch,'fetch_signed'),patch.object(batch,'check_legacy_portal'):
                    status=batch.build_bundle_suite(out,self.legacy(),{},None)
                    self.assertEqual(status['bundle-portal']['state'],'fallback')
                    built={n:{'state':'built','filename':batch.package_filename(n)} for n in b.SUITE}
                    with self.assertRaises(RuntimeError):batch.validate_bundle_status(built,self.legacy(),{})
            finally:os.chdir(cwd)

if __name__=='__main__':unittest.main()
