#!/usr/bin/env python3
import io, json, struct, tempfile, tarfile, subprocess, unittest
from pathlib import Path
from unittest.mock import patch
import importlib
import lawn_optional_app as app
import promote as p
from resolved_lock import write_generated_lock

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

    def test_host_overlay_requires_all_nine_exact_inputs(self):
        files = app.HOST_OVERLAY_FILES
        self.assertEqual(len(files), 9)
        self.assertEqual(app.overlay_paths(app.SCANNER_TOOLKIT), app.OVERLAY_FILES)
        for path in files:
            with self.subTest(path=path):
                for wrong in ({k:v for k,v in files.items() if k != path}, {**files, path:'f'*64}):
                    with self.assertRaises(RuntimeError): app.check_overlay_files(app.HOST_TOOLKIT, wrong)
        with self.assertRaises(RuntimeError):
            app.check_overlay_files(app.HOST_TOOLKIT, {**files, 'patches/unused.patch':'a'*64})
        for rev in (app.SCANNER_TOOLKIT, TOOLKIT):
            with self.assertRaises(RuntimeError): app.check_overlay_files(rev, files)
        with self.assertRaises(RuntimeError):
            app.check_overlay_files(app.HOST_TOOLKIT, app.SCANNER_OVERLAY_FILES)

    def test_host_overlay_exact_registry_nodes_and_edges(self):
        k = app.HOST_TOOLKIT
        nodes = (f'[[package]]\nname="bitflags"\nversion="1.3.2"\n'
                 f'[[package]]\nname="bitflags"\nversion="{app.BITFLAGS_VERSION}"\n'
                 f'source="{app.REGISTRY}"\nchecksum="{app.BITFLAGS_SHA}"\n').encode()
        before = lock(toolkit=k, scanner=True) + nodes
        dep = f'"bitflags {app.BITFLAGS_VERSION}", '.encode()
        after = lock(True, toolkit=k, scanner=True, edge=True).replace(
            b'["wayland-client"', b'[' + dep + b'"wayland-client"') + nodes

        def check(a,b):
            app.check_overlay_lock(a,b,k,app.HOST_OVERLAY_FILES)
        check(before, after)
        for bad in (after.replace(dep, b''), after.replace(dep,b'"bitflags", '),
                    after.replace(dep,b'"bitflags 1.3.2", '), after.replace(dep,dep+dep),
                    after.replace(dep,dep+b'"unexpected", '), after.replace(b', "wayland-scanner"',b''),
                    after.replace(b'["bitflags',b'["other", "bitflags')):
            with self.subTest(bad=bad), self.assertRaises(RuntimeError): check(before,bad)
        for suffix in (nodes.replace(app.BITFLAGS_SHA.encode(),b'a'*64),
                       nodes.replace(app.REGISTRY.encode(),b'other-registry'),
                       nodes.replace(app.BITFLAGS_VERSION.encode(),b'2.99.0'),
                       nodes+b'[[package]]\nname="bitflags"\nversion="2.11.1"\n', b''):
            with self.subTest(suffix=suffix), self.assertRaises(RuntimeError):
                check(before.removesuffix(nodes)+suffix,after.removesuffix(nodes)+suffix)
        for rev,files in ((app.SCANNER_TOOLKIT,app.SCANNER_OVERLAY_FILES),(TOOLKIT,None)):
            with self.assertRaises(RuntimeError):
                app.check_overlay_lock(before.replace(k.encode(),rev.encode()),
                                       after.replace(k.encode(),rev.encode()),rev,files)

    def test_inherited_overlay_is_a_distinct_exact_profile(self):
        self.assertEqual(len(app.INHERITED_OVERLAY_FILES), 11)
        self.check_scoped_overlay_profile(app.INHERITED_TOOLKIT, app.INHERITED_OVERLAY_FILES)

    def test_passive_overlay_is_a_distinct_exact_profile(self):
        self.assertEqual(len(app.PASSIVE_OVERLAY_FILES), 13)
        self.check_scoped_overlay_profile(app.PASSIVE_TOOLKIT, app.PASSIVE_OVERLAY_FILES)

    def test_geometry_overlay_is_a_distinct_exact_profile(self):
        self.assertEqual(len(app.GEOMETRY_OVERLAY_FILES), 15)
        self.check_scoped_overlay_profile(app.GEOMETRY_TOOLKIT, app.GEOMETRY_OVERLAY_FILES)

    def test_readers_overlay_is_a_distinct_exact_profile(self):
        self.assertEqual(len(app.READERS_OVERLAY_FILES), 17)
        self.check_scoped_overlay_profile(app.READERS_TOOLKIT, app.READERS_OVERLAY_FILES)

    def test_frame_overlay_is_a_distinct_exact_profile(self):
        self.assertEqual(len(app.FRAME_OVERLAY_FILES), 19)
        self.check_scoped_overlay_profile(app.FRAME_TOOLKIT, app.FRAME_OVERLAY_FILES)

    def test_panel_overlay_is_a_distinct_exact_profile(self):
        self.assertEqual(len(app.PANEL_OVERLAY_FILES), 21)
        self.check_scoped_overlay_profile(app.PANEL_TOOLKIT, app.PANEL_OVERLAY_FILES)

    def test_dock_overlay_is_a_distinct_exact_profile(self):
        self.assertEqual(len(app.DOCK_OVERLAY_FILES), 23)
        self.check_scoped_overlay_profile(app.DOCK_TOOLKIT, app.DOCK_OVERLAY_FILES)

    def test_panel_v2_overlay_is_a_distinct_exact_profile(self):
        self.assertEqual(len(app.PANEL_V2_OVERLAY_FILES), 25)
        self.check_scoped_overlay_profile(app.PANEL_V2_TOOLKIT, app.PANEL_V2_OVERLAY_FILES)

    def test_native_root_overlay_is_a_distinct_exact_profile(self):
        old,new=app.PANEL_V2_OVERLAY_FILES,app.NATIVE_ROOT_OVERLAY_FILES
        self.assertEqual(set(old),set(new))
        self.assertEqual(len(new),25)
        self.assertEqual({p for p in new if old[p]!=new[p]}, {
            'scripts/prepare-gpui-presentation.py',
            'patches/gpui-fast-linux-0.1.24-panel-optional-readers.patch',
        })
        self.check_scoped_overlay_profile(app.NATIVE_ROOT_TOOLKIT,new)

    def test_transient_overlay_exact_profile(self):
        old,new=app.NATIVE_ROOT_OVERLAY_FILES,app.TRANSIENT_OVERLAY_FILES
        self.assertEqual(len(new),29)
        self.assertEqual(set(new)-set(old), {
            'patches/gpui-fast-0.1.24-edge-placement.patch',
            'patches/gpui-fast-linux-0.1.24-edge-placement.patch',
            'patches/gpui-fast-0.1.24-transient.patch',
            'patches/gpui-fast-linux-0.1.24-transient.patch',
        })
        self.assertEqual({p for p in old if old[p]!=new[p]}, {'scripts/prepare-gpui-presentation.py'})
        self.check_scoped_overlay_profile(app.TRANSIENT_TOOLKIT,new)

    def check_scoped_overlay_profile(self, k, files):
        self.assertEqual(len(app.HOST_OVERLAY_FILES), 9)
        self.assertEqual(len(app.SCANNER_OVERLAY_FILES), 4)
        self.assertEqual(app.overlay_paths(k), frozenset(files))
        app.check_overlay_files(k, files)
        nodes = (f'[[package]]\nname="bitflags"\nversion="1.3.2"\n'
                 f'[[package]]\nname="bitflags"\nversion="{app.BITFLAGS_VERSION}"\n'
                 f'source="{app.REGISTRY}"\nchecksum="{app.BITFLAGS_SHA}"\n').encode()
        before = lock(toolkit=k, scanner=True) + nodes
        dep = f'"bitflags {app.BITFLAGS_VERSION}", '.encode()
        after = lock(True,toolkit=k,scanner=True,edge=True).replace(
            b'["wayland-client"', b'['+dep+b'"wayland-client"') + nodes
        app.check_overlay_lock(before,after,k,files)
        for path in files:
            for wrong in ({p:v for p,v in files.items() if p != path},
                          {**files,path:'f'*64}):
                with self.subTest(path=path), self.assertRaises(RuntimeError):
                    app.check_overlay_lock(before,after,k,wrong)
        other_profiles = {rev: profile for rev, profile in app.QUALIFIED_OVERLAYS.items() if rev != k}
        for wrong in (None, *other_profiles.values(), {**files,'patches/unapproved.patch':'f'*64}):
            with self.assertRaises(RuntimeError):
                app.check_overlay_lock(before,after,k,wrong)
        for rev in (*other_profiles, TOOLKIT):
            with self.assertRaises(RuntimeError):
                app.check_overlay_lock(before.replace(k.encode(),rev.encode()),
                                       after.replace(k.encode(),rev.encode()),rev,files)
        for bad in (after.replace(dep,b''), after.replace(dep,b'"bitflags", '),
                    after.replace(dep,b'"bitflags 1.3.2", '), after.replace(dep,dep+dep),
                    after.replace(dep,dep+b'"unexpected", '),
                    after.replace(b', "wayland-scanner"',b''),
                    after + b'[[package]]\nname="extra"\nversion="1.0.0"\n'):
            with self.assertRaises(RuntimeError):
                app.check_overlay_lock(before,bad,k,files)
        for suffix in (nodes.replace(app.BITFLAGS_SHA.encode(),b'a'*64),
                       nodes.replace(app.REGISTRY.encode(),b'wrong-registry'),
                       nodes.replace(app.BITFLAGS_VERSION.encode(),b'2.99.0'),
                       nodes + b'[[package]]\nname="bitflags"\nversion="2.11.1"\n'):
            with self.assertRaises(RuntimeError):
                app.check_overlay_lock(before.removesuffix(nodes)+suffix,
                                       after.removesuffix(nodes)+suffix,k,files)

    def test_lockless_shell_planner_uses_resolver_bytes_and_versioned_files(self):
        name = 'lawn-shell'
        sync = batch.sync
        for toolkit in (app.HOST_TOOLKIT, app.INHERITED_TOOLKIT, app.PASSIVE_TOOLKIT, app.GEOMETRY_TOOLKIT, app.READERS_TOOLKIT, app.FRAME_TOOLKIT, app.PANEL_TOOLKIT, app.DOCK_TOOLKIT, app.PANEL_V2_TOOLKIT, app.NATIVE_ROOT_TOOLKIT, app.TRANSIENT_TOOLKIT):
            canonical = lock(toolkit=toolkit, scanner=True)
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                receipt = write_generated_lock(root, name, SOURCE, canonical, toolkit=toolkit)
                snapshot = {name: {**receipt, 'state':'generated'}}
                # Synthetic source blobs stand in for exact Git objects only here.
                # A request to upstream for the missing Cargo.lock is a test failure.
                files = {p:p.encode() for p in app.overlay_paths(toolkit)}
                hashes = {p:app.digest(data) for p,data in files.items()}
                requested = []
                def read(repo,sha,path):
                    self.assertNotEqual(path, 'Cargo.lock')
                    if repo == sync.TOOLKIT_REPO:
                        self.assertEqual(sha,toolkit)
                        if path != 'LICENSE':
                            requested.append(path)
                            return files[path]
                    else:
                        self.assertEqual((repo,sha),(sync.source_repo(name),SOURCE))
                        if path == 'Cargo.toml':
                            return (b'[package]\nname="lawn-shell"\nlicense="GPL-3.0-only"\n'
                                    b'[dependencies.lawn-toolkit]\ngit="https://github.com/os-medusa/lawn-toolkit.git"\nbranch="main"\n')
                    return path.encode()
                with patch.object(sync,'source_has_lock',return_value=False), patch.object(sync,'source_file',side_effect=read), \
                        patch.object(sync,'main_sha',return_value=toolkit), patch.dict(app.QUALIFIED_OVERLAYS,{toolkit:hashes}):
                    meta = batch.selected_source_metadata(name,None,SOURCE,snapshot,root)
                    self.assertEqual(meta['lock_origin'],'generated')
                    self.assertEqual(meta['native']['cargo_lock_sha256'],app.digest(canonical))
                    self.assertEqual(meta['native']['overlay_files'],hashes)
                    self.assertCountEqual(requested,files)
                    for val in (None, {name:{**snapshot[name], 'source':TOOLKIT}},
                                {name:{**snapshot[name], 'toolkit':TOOLKIT}},
                                {name:{**snapshot[name], 'cargo_lock_sha256':'f'*64}}):
                        with self.assertRaises(RuntimeError):
                            batch.selected_source_metadata(name,None,SOURCE,val,root)


    def test_canonical_shell_required_auth_still_optional(self):
        self.assertTrue(set(app.NAMES)<=set(batch.NAMES))
        self.assertEqual(set(app.NAMES)&batch.META_DEPENDS,{'lawn-shell'})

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
