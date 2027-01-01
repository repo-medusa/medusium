#!/usr/bin/env python3
import hashlib
import importlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from resolved_lock import write_generated_lock

batch = importlib.import_module("batch-release")
LOCK = b'version = 4\n[[package]]\nname="lawn-settings"\nversion="0.1.0"\n'
SHA = hashlib.sha256(LOCK).hexdigest()
NAME = 'lawn-settings'
FILENAME = 'lawn-settings-0.1.0.r6.aaaaaaaaaaaa-1-x86_64.pkg.tar.zst'


class GeneratedProvenanceTests(unittest.TestCase):
    def test_source_and_legacy_packages_have_no_sidecar(self):
        self.assertEqual(batch.generated_lock_info(NAME, FILENAME, {'native':{'cargo_lock_sha256':SHA}}), {})
        self.assertEqual(batch.generated_lock_info(NAME, FILENAME, {'source':'a'*40}, prior=True), {})
        with self.assertRaises(RuntimeError):
            batch.generated_lock_info(NAME, FILENAME, {'lock_filename':'bad'}, prior=True)

    def test_generated_receipt_binds_exact_package_filename(self):
        meta = {'lock_origin':'generated','native':{'cargo_lock_sha256':SHA}}
        info = batch.generated_lock_info(NAME, FILENAME, meta)
        self.assertEqual(info, {'lock_origin':'generated','lock_filename':FILENAME+'.Cargo.lock','cargo_lock_sha256':SHA})
        self.assertEqual(batch.generated_lock_info(NAME,FILENAME,info,prior=True),info)
        with self.assertRaises(RuntimeError):
            batch.generated_lock_info(NAME, FILENAME, {**info,'lock_filename':'../../Cargo.lock'}, prior=True)
        with self.assertRaises(RuntimeError):
            batch.generated_lock_info('bundle-portal',FILENAME,meta)

    def test_compositor_receipt(self):
        meta = {'lock_origin':'generated','compositor':{'cargo_lock_sha256':SHA}}
        path = 'lawn-compositor-0.1.1.r21.aaaaaaaaaaaa-1-x86_64.pkg.tar.zst'
        self.assertEqual(batch.generated_lock_info('lawn-compositor',path,meta)['cargo_lock_sha256'],SHA)

    def test_exact_tree_lock_presence_and_no_error_fallback(self):
        repo='os-medusa/lawn-settings'; source='a'*40; tree='b'*40
        def reply(repo_actual, path):
            self.assertEqual(repo_actual, repo)
            if path == 'git/commits/' + source: return {'tree':{'sha':tree}}
            self.assertEqual(path, 'git/trees/' + tree)
            return {'sha':tree,'truncated':False,'tree':[]}
        with patch.object(batch.sync,'gh',side_effect=reply):
            self.assertFalse(batch.sync.source_has_lock(repo,source))
        with patch.object(batch.sync,'gh',side_effect=[{'tree':{'sha':tree}},{'sha':tree,'truncated':False,
                                  'tree':[{'path':'Cargo.lock','type':'blob','mode':'100644'}]}]):
            self.assertTrue(batch.sync.source_has_lock(repo,source))
        with patch.object(batch.sync,'gh',side_effect=[{'tree':{'sha':tree}},{'sha':tree,'truncated':True,'tree':[]}]):
            with self.assertRaises(RuntimeError): batch.sync.source_has_lock(repo,source)
        with patch.object(batch.sync,'gh',side_effect=RuntimeError('network error')):
            with self.assertRaises(RuntimeError): batch.sync.source_has_lock(repo,source)

    def test_plan_uses_generated_bytes_and_bumps_only_on_change(self):
        source='a'*40; toolkit='b'*40; framework='c'*40
        old={'source':source,'toolkit':toolkit,'framework':framework,'version':'0.1.0.r5.aaaaaaaaaaaa-1',
             'lock_origin':'generated','native':{'cargo_lock_sha256':SHA}}
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            receipt=write_generated_lock(root,NAME,source,LOCK,toolkit=toolkit,framework=framework)
            record={'source':source,'state':'generated',**{k:receipt[k] for k in ('toolkit','framework','cargo_lock_sha256')}}
            snapshot={NAME:record}
            with patch.object(batch.sync,'source_has_lock',return_value=False):
                self.assertIsNone(batch.selected_source_metadata(NAME,old,source,snapshot,root))
                def build_meta(name, previous, source_actual, proof, read, refs):
                    self.assertEqual(read('os-medusa/'+name,source_actual,'Cargo.lock'),LOCK)
                    self.assertEqual(refs,{'toolkit':toolkit,'framework':framework})
                    return {**old,'version':'0.1.0.r6.aaaaaaaaaaaa-1'}
                outdated={**old,'native':{'cargo_lock_sha256':'0'*64}}
                with patch.object(batch.sync,'build_metadata',side_effect=build_meta):
                    result=batch.selected_source_metadata(NAME,outdated,source,snapshot,root)
                    self.assertEqual(result['version'],'0.1.0.r6.aaaaaaaaaaaa-1')
                for invalid in (None,{NAME:{**record,'source':'d'*40}},{NAME:{**record,'cargo_lock_sha256':'0'*64}}):
                    with self.assertRaises(RuntimeError): batch.selected_source_metadata(NAME,old,source,invalid,root)
            with patch.object(batch.sync,'source_has_lock',return_value=True):
                with self.assertRaises(RuntimeError): batch.selected_source_metadata(NAME,old,source,snapshot,root)

    def test_sidecar_must_match_generated_lock(self):
        meta = {'lock_origin':'generated','native':{'cargo_lock_sha256':SHA}}
        info = batch.generated_lock_info(NAME,FILENAME,meta)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            path = folder / info['lock_filename']
            path.write_bytes(LOCK)
            batch.verify_lock_sidecar(folder,info)
            path.write_bytes(LOCK + b'# changed')
            with self.assertRaises(RuntimeError): batch.verify_lock_sidecar(folder,info)
            path.unlink()
            with self.assertRaises(OSError): batch.verify_lock_sidecar(folder,info)


if __name__ == '__main__': unittest.main(verbosity=2)
