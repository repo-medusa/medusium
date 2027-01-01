#!/usr/bin/env python3
import importlib,io,json,struct,subprocess,tarfile,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
import lawn_calculator as c
import promote as p

batch=importlib.import_module('batch-release')
SOURCE='a'*40
TOOLKIT='b'*40

def lock():
    rows=['version = 4','[[package]]','name = "lawn-calculator"','version = "1.0.0"',
          '[[package]]','name = "lawn-toolkit"','version = "0.1.0"',
          '[[package]]','name = "gpui-fast-linux"','version = "0.1.24"']
    for n,sha in c.GPUI_ARCHIVES.items():
        rows+=['[[package]]',f'name = "{n}"','version = "0.1.24"',
               'source = "registry+https://github.com/rust-lang/crates.io-index"',f'checksum = "{sha}"']
    return ('\n'.join(rows)+'\n').encode()

class CalculatorTests(unittest.TestCase):
    def test_inventory_and_version(self):
        self.assertEqual(batch.sync.source_repo(c.NAME),c.REPO)
        self.assertIn(c.NAME,batch.NAMES)
        self.assertNotIn(c.NAME,batch.META_DEPENDS)
        self.assertEqual(batch.sync.next_version('1.0.0.r1.aaaaaaaaaaaa-1','b'*40),'1.0.0.r2.bbbbbbbbbbbb-1')
        c.validate_lock(lock())
        with self.assertRaises(RuntimeError):c.validate_lock(lock().replace(b'0.1.24',b'0.1.25',1))

    def test_desktop_reproduced_from_catalogs(self):
        base=b'[Desktop Entry]\nExec=ru.medusium.lawn.Calculator\n'
        catalogs={n:b'' for n in c.LOCALES}
        catalogs['ru']='msgid "Calculator"\nmsgstr "Калькулятор"\n'.encode()
        self.assertEqual(c.desktop_bytes(base,catalogs),base+'Name[ru]=Калькулятор\n'.encode())
        with self.assertRaises(RuntimeError):c.desktop_bytes(base.replace(b'ru.medusium.lawn.Calculator',b'other'),catalogs)

    def test_stage_exact_cargo_build_script_artifact(self):
        desktop=b'[Desktop Entry]\nExec=ru.medusium.lawn.Calculator\n'
        meta={'source':SOURCE,'toolkit':TOOLKIT,'version':'1.0.0.r1.aaaaaaaaaaaa-1',
              'native':{'cargo_lock_sha256':c.digest(lock()),'desktop_sha256':c.digest(desktop),
                        'patch_sha256':'c'*64,'gpui_archive_sha256':c.LINUX_SHA,
                        'notices':{n:c.LICENSE_SHA for n in c.notices()}}}
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); out=root/'real';out.mkdir()
            (out/c.DESKTOP).write_bytes(desktop)
            messages=root/'cargo.jsonl';dest=root/'staged.desktop'
            print_id='path+file:///build/src/calculator#lawn-calculator@1.0.0'
            rows=[{'reason':'build-script-executed','package_id':'other#gpui-fast@0.1.24','out_dir':'/not/used'},
                  {'reason':'build-script-executed','package_id':print_id,'out_dir':str(out)}]
            def write():
                messages.write_text(''.join(json.dumps(row)+'\n' for row in rows))
            write();c.stage_desktop(meta,messages,dest)
            self.assertEqual(dest.read_bytes(),desktop)
            (out/c.DESKTOP).write_bytes(b'forged')
            with self.assertRaises(RuntimeError):c.stage_desktop(meta,messages,dest)
            (out/c.DESKTOP).write_bytes(desktop)
            other=root/'other';other.mkdir();(other/c.DESKTOP).write_bytes(desktop)
            rows.append({'reason':'build-script-executed','package_id':print_id,'out_dir':str(other)})
            write()
            with self.assertRaises(RuntimeError):c.stage_desktop(meta,messages,dest)

    def test_archive_identity_and_no_legacy_alias(self):
        desktop=b'[Desktop Entry]\nExec=ru.medusium.lawn.Calculator\n'
        prefix='usr/share/lawn-calculator/'
        notices_prefix='usr/share/licenses/lawn-calculator/'
        files={notices_prefix+n:b'fixture-notice' for n in c.notices()}
        notice_hash=c.digest(b'fixture-notice')
        meta={'source':SOURCE,'toolkit':TOOLKIT,'version':'1.0.0.r1.aaaaaaaaaaaa-1',
              'native':{'cargo_lock_sha256':c.digest(lock()),'desktop_sha256':c.digest(desktop),
                        'patch_sha256':'c'*64,'gpui_archive_sha256':c.LINUX_SHA,'notices':{n:notice_hash for n in c.notices()}}}
        with patch.object(c,'LICENSE_SHA',notice_hash):
            fields={'pkgname':[c.NAME],'pkgbase':[c.NAME],'pkgver':[meta['version']],'arch':['x86_64'],
                    'depend':sorted(c.DEPS),'license':sorted(c.LICENSES)}
            files['.PKGINFO']=''.join(f'{k} = {v}\n' for k,vs in fields.items() for v in vs).encode()
            files.update({'.BUILDINFO':b'fixture','.MTREE':b'fixture',prefix+'Cargo.lock':lock(),prefix+'build-receipt.json':c.receipt(meta),
                          'usr/share/applications/'+c.DESKTOP:desktop})
            binary='usr/bin/'+c.APP_ID
            files[binary]=b"\x7fELF\x02\x01\x01"+bytes(9)+struct.pack("<HHIQQQIHHHHHH",3,62,1,0x1000,64,0,0,64,56,1,0,0,0)+bytes(56)
            with tempfile.TemporaryDirectory() as tmp:
                tar=Path(tmp)/'payload.tar'
                pkg=Path(tmp)/p.filename(c.NAME,{c.NAME:meta})
                def make(payload):
                    with tarfile.open(tar,'w') as out:
                        for k,body in payload.items():
                            member=tarfile.TarInfo(k);member.size=len(body);member.mode=0o755 if k==binary else 0o644
                            out.addfile(member,io.BytesIO(body))
                    subprocess.run(['zstd','-q','-f',str(tar),'-o',str(pkg)],check=True)
                make(files)
                p.verify_package(pkg,c.NAME,{c.NAME:meta})
                make({**files,'usr/bin/cutefish-calculator':b'extra'})
                with self.assertRaises(RuntimeError):p.verify_package(pkg,c.NAME,{c.NAME:meta})
                make({**files,'usr/share/applications/'+c.DESKTOP:desktop+b'Exec=other\n'})
                with self.assertRaises(RuntimeError):p.verify_package(pkg,c.NAME,{c.NAME:meta})

if __name__=='__main__':
    unittest.main(verbosity=2)
