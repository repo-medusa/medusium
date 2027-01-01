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


def lock(overlay=False, *, toolkit=TOOLKIT, scanner=False, edge=False):
    rows=['version = 4']
    for n in ('lawn-toolkit','lawn-locale-icu'):
        rows+=['[[package]]',f'name = "{n}"','version = "0.1.0"',f'source = "{app.TOOLKIT_SOURCE+toolkit}"']
    for n,checksum in app.OVERLAY.items():
        rows+=['[[package]]',f'name = "{n}"','version = "0.1.24"']
        if scanner and n=='gpui-fast-linux':
            rows+=['dependencies = ["wayland-client"'+(', "wayland-scanner"' if edge else '')+']']
        if not overlay:
            rows+=['source = "registry+https://github.com/rust-lang/crates.io-index"',f'checksum = "{checksum}"']
    rows+=['[[package]]','name = "gpui-base"','version = "1.1.0"']
    if scanner:
        rows+=['[[package]]','name = "wayland-scanner"',f'version = "{app.SCANNER_VERSION}"',
               f'source = "{app.REGISTRY}"',f'checksum = "{app.SCANNER_SHA}"']
    return ('\n'.join(rows)+'\n').encode()

class AppTests(unittest.TestCase):
    def fixture(self,name,scanner=False):
        toolkit=app.SCANNER_TOOLKIT if scanner else TOOLKIT
        canonical=lock(toolkit=toolkit,scanner=scanner)
        meta={'source':SOURCE,'toolkit':toolkit,'version':'0.1.0.r1.aaaaaaaaaaaa-1',
              'native':{'cargo_lock_sha256':app.digest(canonical),'features':app.FEATURES[name]}}
        files={f'usr/share/licenses/{name}/'+n:n.encode() for n in app.notices(name)}
        notices={n:app.digest(n.encode()) for n in app.notices(name)}
        # Inject synthetic independently-pinned notice bytes for the fixture only.
        native=meta['native']
        native['notices']=notices
        if name=='lawn-shell':
            native['overlay_files']=dict(app.SCANNER_OVERLAY_FILES) if scanner else {n:'a'*64 for n in app.OVERLAY_FILES}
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

    def test_qualified_scanner_edge_exact_provenance(self):
        k=app.SCANNER_TOOLKIT
        files=dict(app.SCANNER_OVERLAY_FILES)
        before=lock(toolkit=k,scanner=True)
        after=lock(True,toolkit=k,scanner=True,edge=True)
        app.check_overlay_lock(before,after,k,files)
        # No scanner delta under an arbitrary historical/foreign Toolkit pin,
        # even when given the reviewed file hashes.
        with self.assertRaises(RuntimeError):
            app.check_overlay_lock(lock(scanner=True),lock(True,scanner=True,edge=True),TOOLKIT,files)
        # Exact source commit alone is insufficient; all four file bytes
        # must be independently pinned in the existing build receipt.
        wrong=dict(files);wrong[next(iter(wrong))]='f'*64
        for receipt in (None,wrong):
            with self.assertRaises(RuntimeError):
                app.check_overlay_lock(before,after,k,receipt)
        with self.assertRaises(RuntimeError):
            app.check_overlay_lock(before,lock(True,toolkit=k,scanner=True),k,files)
        # Historical overlays still accept identical dependency graphs,
        # including an existing but not directly referenced scanner node.
        app.check_overlay_lock(lock(scanner=True),lock(True,scanner=True),TOOLKIT)

    def test_scanner_edge_does_not_allow_other_graph_changes(self):
        k=app.SCANNER_TOOLKIT
        files=app.SCANNER_OVERLAY_FILES
        before=lock(toolkit=k,scanner=True)
        after=lock(True,toolkit=k,scanner=True,edge=True)
        # Additional/removed node, extra edge, edge duplicated, or another
        # changed row all fail independently of provenance.
        for modified in (
            after+b'[[package]]\nname = "extra"\nversion = "1.0.0"\n',
            after.replace(b'name = "wayland-scanner"',b'name = "other-scanner"',1),
            after.replace(b'"wayland-client", "wayland-scanner"',b'"wayland-client", "wayland-scanner", "extra"'),
            after.replace(b'"wayland-client", "wayland-scanner"',b'"wayland-client", "wayland-scanner", "wayland-scanner"'),
            after.replace(b'"wayland-client", "wayland-scanner"',b'"wayland-scanner"'),
            after.replace(b'name = "gpui-fast-wgpu"\nversion = "0.1.24"',b'name = "gpui-fast-wgpu"\nversion = "0.1.24"\ndependencies=["wayland-scanner"]'),
            after.replace(app.SCANNER_SHA.encode(),b'0'*64),
        ):
            with self.assertRaises(RuntimeError):
                app.check_overlay_lock(before,modified,k,files)
        # Even when the scanner modification occurs identically on both
        # sides, reject version/source/checksum mismatch and extra identity.
        for old,new in (
            (before.replace(app.SCANNER_SHA.encode(),b'0'*64),after.replace(app.SCANNER_SHA.encode(),b'0'*64)),
            (before.replace(b'0.31.11',b'0.31.12'),after.replace(b'0.31.11',b'0.31.12')),
            (before.replace(
                b'checksum = "'+app.SCANNER_SHA.encode()+b'"',b'checksum = "'+app.SCANNER_SHA.encode()+b'"\n[[package]]\nname="wayland-scanner"\nversion="0.31.10"'),
             after.replace(b'checksum = "'+app.SCANNER_SHA.encode()+b'"',b'checksum = "'+app.SCANNER_SHA.encode()+b'"\n[[package]]\nname="wayland-scanner"\nversion="0.31.10"')),
            (before.replace(b'dependencies = ["wayland-client"]',b'dependencies = ["wayland-client", "wayland-scanner"]'),after),
        ):
            with self.assertRaises(RuntimeError): app.check_overlay_lock(old,new,k,files)
        # Wrong scanner source while its selected checksum stays the same.
        old=before.replace(b'name = "wayland-scanner"\nversion = "0.31.11"\nsource = "'+app.REGISTRY.encode(),b'name = "wayland-scanner"\nversion = "0.31.11"\nsource = "registry+https://other.example')
        new=after.replace(b'name = "wayland-scanner"\nversion = "0.31.11"\nsource = "'+app.REGISTRY.encode(),b'name = "wayland-scanner"\nversion = "0.31.11"\nsource = "registry+https://other.example')
        with self.assertRaises(RuntimeError): app.check_overlay_lock(old,new,k,files)

    def test_new_apps_not_automatic_desktop_dependencies(self):
        self.assertTrue(set(app.NAMES)<=set(batch.NAMES))
        self.assertFalse(set(app.NAMES)&batch.META_DEPENDS)

    def test_optional_archive_exact_nonactivation_envelope(self):
        for name,scanner in [(n,False) for n in app.NAMES]+[("lawn-shell",True)]:
            meta, files=self.fixture(name,scanner)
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
                files[prefix+'canonical.Cargo.lock']=lock(toolkit=meta['toolkit'],scanner=scanner)
                files[prefix+'build-receipt.json']=app.receipt(name,meta)
                if name=='lawn-shell':
                    files[prefix+'overlay.Cargo.lock']=lock(True,toolkit=meta['toolkit'],scanner=scanner,edge=scanner)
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
