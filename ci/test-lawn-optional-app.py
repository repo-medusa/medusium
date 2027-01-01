#!/usr/bin/env python3
import io, json, struct, tempfile, tarfile, subprocess, unittest
from pathlib import Path
from unittest.mock import patch
import importlib
import lawn_optional_app as app
import promote as p

batch=importlib.import_module('batch-release')
SOURCE='a'*40
TOOLKIT='b'*40


def lock(overlay=False):
    rows=['version = 4']
    for n in ('lawn-toolkit','lawn-locale-icu'):
        rows+=['[[package]]',f'name = "{n}"','version = "0.1.0"',f'source = "{app.TOOLKIT_SOURCE+TOOLKIT}"']
    for n,checksum in app.OVERLAY.items():
        rows+=['[[package]]',f'name = "{n}"','version = "0.1.24"']
        if not overlay:
            rows+=['source = "registry+https://github.com/rust-lang/crates.io-index"',f'checksum = "{checksum}"']
    rows+=['[[package]]','name = "gpui-base"','version = "1.1.0"']
    return ('\n'.join(rows)+'\n').encode()

class AppTests(unittest.TestCase):
    def fixture(self,name):
        canonical=lock()
        meta={'source':SOURCE,'toolkit':TOOLKIT,'version':'0.1.0.r1.aaaaaaaaaaaa-1',
              'native':{'cargo_lock_sha256':app.digest(canonical),'features':app.FEATURES[name]}}
        files={f'usr/share/licenses/{name}/'+n:n.encode() for n in app.notices(name)}
        notices={n:app.digest(n.encode()) for n in app.notices(name)}
        # Inject synthetic independently-pinned notice bytes for the fixture only.
        native=meta['native']
        native['notices']=notices
        if name=='lawn-shell':
            native['overlay_files']={n:'a'*64 for n in app.OVERLAY_FILES}
        else:
            native['po_sha256']=app.digest(b'po')
        return meta,files

    def test_overlay_only_three_source_identities_change(self):
        app.check_overlay_lock(lock(),lock(True),TOOLKIT)
        app.check_canonical_lock(lock().replace(b'lawn-toolkit.git?',b'lawn-toolkit?'),TOOLKIT)
        with self.assertRaises(RuntimeError):
            app.check_canonical_lock(lock().replace(b'lawn-toolkit.git?',b'lawn-toolkit?',1),TOOLKIT)
        with self.assertRaises(RuntimeError):
            app.check_overlay_lock(lock(),lock(),TOOLKIT)
        with self.assertRaises(RuntimeError):
            app.check_overlay_lock(lock(),lock(True).replace(b'1.1.0',b'1.2.0'),TOOLKIT)
        with self.assertRaises(RuntimeError):
            app.check_canonical_lock(lock(),SOURCE)

    def test_new_apps_not_automatic_desktop_dependencies(self):
        self.assertTrue(set(app.NAMES)<=set(batch.NAMES))
        self.assertFalse(set(app.NAMES)&batch.META_DEPENDS)

    def test_optional_archive_exact_nonactivation_envelope(self):
        for name in app.NAMES:
            meta, files=self.fixture(name)
            # The real verifier pins GPL/GPUI notices. For the synthetic tar,
            # normalize only synthetic fixture license bytes to match exact hashes.
            for c in (*app.OVERLAY,'gpui-fast-platform'):
                notice=f'{c}/LICENSE'
                files[f'usr/share/licenses/{name}/'+notice]=b'gpui'
                meta['native']['notices'][notice]=app.digest(b'gpui')
            base='gpui-base/LICENSE-APACHE'
            files[f'usr/share/licenses/{name}/'+base]=b'base'
            meta['native']['notices'][base]=app.digest(b'base')
            with patch.object(app,'GPUI_LICENSE_SHA',app.digest(b'gpui')), patch.object(app,'BASE_LICENSE_SHA',app.digest(b'base')):
                fields={'pkgname':[name],'pkgbase':[name],'pkgver':[meta['version']],'arch':['x86_64'],
                        'depend':sorted(app.depends(name)),'license':sorted(app.LICENSES)}
                files['.PKGINFO']=''.join(f'{k} = {v}\n' for k,vs in fields.items() for v in vs).encode()
                files.update({'.BUILDINFO':b'fixture','.MTREE':b'fixture'})
                binary=f'usr/bin/{name}'
                files[binary]=b"\x7fELF\x02\x01\x01"+bytes(9)+struct.pack("<HHIQQQIHHHHHH",3,62,1,0x1000,64,0,0,64,56,1,0,0,0)+bytes(56)
                prefix=f'usr/share/{name}/'
                files[prefix+'canonical.Cargo.lock']=lock()
                files[prefix+'build-receipt.json']=app.receipt(name,meta)
                if name=='lawn-shell':
                    files[prefix+'overlay.Cargo.lock']=lock(True)
                else:
                    files[prefix+'po/ru.po']=b'po'
                    files['usr/share/locale/ru/LC_MESSAGES/lawn-auth.mo']=bytes.fromhex('de120495')+bytes(24)
                with tempfile.TemporaryDirectory() as tmp:
                    tar=Path(tmp)/'payload.tar'
                    pkg=Path(tmp)/p.filename(name,{name:meta})
                    def build(payload):
                        with tarfile.open(tar,'w') as out:
                            for k,body in payload.items():
                                member=tarfile.TarInfo(k);member.size=len(body);member.mode=0o755 if k==binary else 0o644
                                out.addfile(member,io.BytesIO(body))
                        subprocess.run(['zstd','-q','-f',str(tar),'-o',str(pkg)],check=True)
                    build(files)
                    p.verify_package(pkg,name,{name:meta})
                    build({**files,'etc/xdg/autostart/unapproved.desktop':b'fixture'})
                    with self.assertRaises(RuntimeError):p.verify_package(pkg,name,{name:meta})
                    build({**files,'.PKGINFO':files['.PKGINFO']+b'conflict = lawn-compositor\n'})
                    with self.assertRaises(RuntimeError):p.verify_package(pkg,name,{name:meta})
                    build({**files,prefix+'canonical.Cargo.lock':lock()+b'# modified'})
                    with self.assertRaises(RuntimeError):p.verify_package(pkg,name,{name:meta})

if __name__=='__main__':
    unittest.main(verbosity=2)
