#!/usr/bin/env python3
"""Migration checks without running or installing the compositor."""
import copy
import importlib
import hashlib
import subprocess
import io
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import promote as p

batch = importlib.import_module('batch-release')
NAME = 'lawn-compositor'
VERSION = '0.1.1.r50.aaaaaaaaaaaa-1'
SOURCE = 'a'*40
SHA = 'f'*64


class RenameTests(unittest.TestCase):
    def meta(self, canonical):
        obj = copy.deepcopy(p.LAWN[NAME])
        obj.pop('package_name', None)
        obj.update(version=VERSION, source=SOURCE)
        if canonical:
            obj['package_name'] = 'compositor'
        return obj

    def test_physical_names_and_payload_profiles(self):
        old, new = self.meta(False), self.meta(True)
        self.assertEqual(p.filename(NAME,{NAME:old}), f'{NAME}-{VERSION}-x86_64.pkg.tar.zst')
        self.assertEqual(p.filename(NAME,{NAME:new}), f'compositor-{VERSION}-x86_64.pkg.tar.zst')
        self.assertEqual(p.compositor_elfs(old), p.COMPOSITOR_ELFS)
        self.assertEqual(p.compositor_links(old), p.COMPOSITOR_LINKS)
        self.assertEqual(p.compositor_elfs(new), (p.COMPOSITOR_ELFS-{'usr/bin/lawn-compositor'})|{'usr/bin/compositor'})
        self.assertEqual(p.compositor_links(new), {**p.COMPOSITOR_LINKS, 'usr/bin/lawn-compositor':'compositor'})
        with self.assertRaises(RuntimeError):
            p.actual_package_name('lawn-settings',{'package_name':'compositor'})
        with self.assertRaises(RuntimeError):
            p.actual_package_name(NAME,{'package_name':'compositor-foo'})
        hashes={'usr/bin/compositor': SHA, 'usr/bin/lawn-compositor': 'a'*64}
        self.assertEqual(p.compositor_static_digest(hashes, new),p.compositor_layout_digest(['usr/bin/lawn-compositor\t'+'a'*64+'\n']))
        self.assertEqual(p.compositor_static_digest(hashes, old),p.compositor_layout_digest(['usr/bin/compositor\t'+SHA+'\n']))

    def make_db(self,path,actuals):
        with tarfile.open(path,'w:gz') as tar:
            for actual,version in [('bundle-portal','0.4.0-1'),*actuals]:
                fields={'NAME':actual,'VERSION':version,'FILENAME':f'{actual}-{version}-x86_64.pkg.tar.zst','SHA256SUM':SHA}
                content=''.join(f'%{k}%\n{v}\n\n' for k,v in fields.items()).encode()
                info=tarfile.TarInfo(f'{actual}-{version}/desc')
                info.size=len(content)
                tar.addfile(info,io.BytesIO(content))

    def test_database_maps_alias_and_rejects_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'medusium.db'
            for actual in (NAME,'compositor'):
                self.make_db(path,[(actual,VERSION)])
                db=batch.database(path)
                self.assertEqual(set(db),{'bundle-portal',NAME})
                self.assertEqual(p.actual_package_name(NAME,db[NAME]),actual)
                self.assertEqual(db[NAME]['filename'],f'{actual}-{VERSION}-x86_64.pkg.tar.zst')
            self.make_db(path,[(NAME,VERSION),('compositor','0.1.1.r51.bbbbbbbbbbbb-1')])
            with self.assertRaises(RuntimeError):
                batch.database(path)

    def test_signed_cache_binding(self):
        for canonical in (False,True):
            meta=self.meta(canonical)
            entry={k:meta[k] for k in ('version','package_name') if k in meta}
            entry.update(filename=p.filename(NAME,{NAME:meta}), sha256=SHA)
            known={**entry,'source':SOURCE}
            batch.check_provenance_entry(NAME,known,entry)
            for bad in ({**known,'package_name':NAME if canonical else 'compositor'},
                        {**known,'filename':'wrong'}, {**known,'version':'wrong'}, {**known,'sha256':'0'*64}):
                with self.assertRaises(RuntimeError):
                    batch.check_provenance_entry(NAME,bad,entry)

    def test_same_source_name_migration_is_new_generation(self):
        old=self.meta(False)
        new=self.meta(True)
        new['version']='0.1.1.r51.aaaaaaaaaaaa-1'
        with patch.object(batch.sync,'source_has_lock',return_value=True), \
             patch.object(batch.sync,'source_file',return_value=b'pkgname=compositor\n'), \
             patch.object(batch.sync,'build_metadata',return_value=new) as build:
            result=batch.selected_source_metadata(NAME,old,SOURCE,None,None)
            self.assertEqual(result['package_name'],'compositor')
            self.assertEqual(result['version'],new['version'])
            build.assert_called_once()
            batch.require_newer(NAME,result['version'],old['version'])
            build.reset_mock()
            self.assertIsNone(batch.selected_source_metadata(NAME,new,SOURCE,None,None))
            build.assert_not_called()
        with patch.object(batch.sync,'source_has_lock',return_value=True), \
             patch.object(batch.sync,'source_file',return_value=b'pkgname=lawn-compositor\n'):
            with self.assertRaises(RuntimeError):
                batch.selected_source_metadata(NAME,new,SOURCE,None,None)
        for source in (b'pkgname=unrelated\n',b'pkgname=compositor\npkgname=lawn-compositor\n',b'# missing\n'):
            with self.assertRaises(RuntimeError):
                batch.sync.compositor_package_name(source)

    def test_canonical_archive_and_compatibility_link(self):
        fixture = importlib.import_module('test-promotion')
        meta = {'version':VERSION,'source':SOURCE,'toolkit':'b'*40,'package_name':'compositor','compositor':{}}
        data,modes,types = fixture.compositor_fixture_payload(meta)
        old,new='usr/bin/lawn-compositor','usr/bin/compositor'
        data[new]=data.pop(old)
        modes[new]=modes.pop(old)
        data[old]=b''
        modes[old]=0o777
        types[old]=tarfile.SYMTYPE
        data['.PKGINFO']=data['.PKGINFO'].replace(b'pkgname = lawn-compositor',b'pkgname = compositor').replace(b'pkgbase = lawn-compositor',b'pkgbase = compositor')
        data['.PKGINFO']+=f'provides = {NAME}={VERSION.rsplit("-",1)[0]}\nconflict = {NAME}\nreplaces = {NAME}\n'.encode()
        data[p.COMPOSITOR_FILE_SUMS]=''.join(
            f'{hashlib.sha256(body).hexdigest()}  ./{name}\n'
            for name,body in sorted(data.items())
            if name not in types and name not in p.COMPOSITOR_META and name != p.COMPOSITOR_FILE_SUMS).encode()
        links=p.compositor_links(meta)
        layout=[f'{name}\t{"l" if name in types else "f"}\t{modes.get(name,0o644):04o}\t{links.get(name,"")}\n' for name in data]
        hashes={name:hashlib.sha256(body).hexdigest() for name,body in data.items() if name not in types}
        meta['compositor']={**{name:'a'*64 for name in p.COMPOSITOR_SOURCE_FILES},
            'layout_sha256':p.compositor_layout_digest(layout),'fixed_payload_sha256':p.compositor_static_digest(hashes,meta)}
        with tempfile.TemporaryDirectory() as tmp:
            archive=Path(tmp)/p.filename(NAME,{NAME:meta})
            def build(link):
                tar=Path(tmp)/'payload.tar'
                with tarfile.open(tar,'w') as out:
                    for name,body in data.items():
                        member=tarfile.TarInfo(name)
                        member.mode=modes.get(name,0o644)
                        member.size=len(body)
                        if name in types:
                            member.type=types[name]
                            member.linkname=link if name==old else links[name]
                            member.size=0
                        out.addfile(member,io.BytesIO(body))
                subprocess.run(['zstd','-q','-f',str(tar),'-o',str(archive)],check=True)
            build('compositor')
            p.verify_package(archive,NAME,{NAME:meta})
            build('wrong')
            with self.assertRaisesRegex(RuntimeError,'symlink'):
                p.verify_package(archive,NAME,{NAME:meta})

    def test_exact_pkginfo_alias_fields(self):
        for canonical in (False,True):
            meta=self.meta(canonical)
            actual=p.actual_package_name(NAME,meta)
            fields={'pkgbase':[actual], 'depend':sorted(p.COMPOSITOR_DEPENDS), 'license':sorted(p.compositor_license_fields(meta)),
                    'backup':['etc/pam.d/lawn-auth'], 'makedepend':['rustup','git','pkgconf','gettext','desktop-file-utils','wayland-protocols','python'],
                    'optdepend':['cutefish-core: existing shared system appearance, AppRuntime, policy agent and recorder','xdg-desktop-portal-cutefish: existing capture portal','cutefish-icon-theme: original desktop icons','cutefish-wallpapers: default wallpaper','cutefish-qt-plugins: compatible Qt appearance','cutefish-filemanager: external native desktop/file manager'],
                    'xdata':['pkgtype=pkg']}
            if canonical:
                fields.update(provides=[f'{NAME}={VERSION.rsplit("-",1)[0]}'], conflict=[NAME], replaces=[NAME])
            def info(data):
                return ''.join(f'{key} = {value}\n' for key,values in data.items() for value in values)
            p.verify_compositor_pkginfo(info(fields),meta)
            for key,value in [('provides',['unrelated']),('conflict',['unrelated']),('replaces',['unrelated']),('install',['unexpected']),('pkgbase',['wrong'])]:
                with self.assertRaises(RuntimeError):
                    p.verify_compositor_pkginfo(info({**fields,key:value}),meta)
            if canonical:
                for key in ('provides','conflict','replaces'):
                    bad=copy.deepcopy(fields)
                    bad.pop(key)
                    with self.assertRaises(RuntimeError):
                        p.verify_compositor_pkginfo(info(bad),meta)
                    bad=copy.deepcopy(fields)
                    bad[key]+=bad[key]
                    with self.assertRaises(RuntimeError):
                        p.verify_compositor_pkginfo(info(bad),meta)


if __name__=='__main__':
    unittest.main(verbosity=2)
