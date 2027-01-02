"""Source-bound admission for the split, atomic Bundle package suite."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tarfile

from resolved_lock import require

REPO = 'fakelog/Bundle'
META = 'bundle'
SUITE = ('bundle-cli', 'bundle-runtime', 'bundle-portal', 'bundle-manager', META)
RUST_COMPONENTS = set(SUITE) - {META, 'bundle-manager'}
HEX = re.compile(r'[0-9a-f]{64}')
REV = re.compile(r'[0-9a-f]{40}')
UPSTREAM = re.compile(r'\d+\.\d+\.\d+')
HOST_DEPS = {'glibc', 'libgcc', 'bubblewrap>=0.12.0', 'erofsfuse', 'openssl',
             'xdg-desktop-portal', 'xdg-desktop-portal-gtk', 'xdg-dbus-proxy>=0.1.9',
             'shared-mime-info', 'desktop-file-utils'}
PORTAL_ASSETS = {'usr/share/dbus-1/services/io.github.fakelog.Bundle.Portal.service',
                 'usr/share/applications/io.github.fakelog.Bundle.Portal.desktop',
                 'usr/share/applications/io.github.fakelog.Bundle.Notifications.desktop',
                 'usr/share/mime/packages/io.github.fakelog.Bundle.xml'}
SNAPSHOT_FIELDS = {'source','source_tree','upstream_version','rust','cargo_lock_sha256','fixed_files','notices'}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def validate(snapshot, *, planned=True):
    keys = SNAPSHOT_FIELDS | ({'version','generation'} if planned else set())
    require(set(snapshot) == keys, 'Invalid Bundle snapshot fields')
    s = snapshot
    require(REV.fullmatch(s['source']) and REV.fullmatch(s['source_tree'])
            and UPSTREAM.fullmatch(s['upstream_version']) and UPSTREAM.fullmatch(s['rust'])
            and HEX.fullmatch(s['cargo_lock_sha256']), 'Invalid Bundle source/version/lock')
    require(set(s['fixed_files']) == PORTAL_ASSETS | {'LICENSE','Cargo.lock'}
            and all(HEX.fullmatch(h) for h in s['fixed_files'].values())
            and s['fixed_files']['Cargo.lock'] == s['cargo_lock_sha256'], 'Incomplete Bundle fixed file receipt')
    require(0 < len(s['notices']) < 3000 and all(re.fullmatch(r'[A-Za-z0-9_.+/-]+',k) and
                len(k)<300 and all(p not in ('','.','..') for p in k.split('/')) and '/' in k and HEX.fullmatch(h)
                for k,h in s['notices'].items()), 'Invalid Bundle notice manifest')
    if planned:
        require(type(s['generation']) is int and s['generation'] > 0 and
                s['version'] == version(s,s['generation']), 'Invalid Bundle package version')
    return s


def version(snapshot, generation):
    return f"{snapshot['upstream_version']}.r{generation}.{snapshot['source'][:12]}-1"


def next_plan(old, snapshot):
    validate(old);validate(snapshot,planned=False)
    if old['source'] == snapshot['source']:
        require(all(old[k]==snapshot[k] for k in SNAPSHOT_FIELDS),'Bundle receipt changed without source revision')
        return old
    require(tuple(map(int,snapshot['upstream_version'].split('.'))) >=
            tuple(map(int,old['upstream_version'].split('.'))),'Refusing Bundle upstream version rewind')
    generation=old['generation']+1
    return validate({**snapshot,'generation':generation,'version':version(snapshot,generation)})


def catalog(snapshot):
    validate(snapshot)
    return {name:{'source':snapshot['source'],'version':snapshot['version'],
                  'license_profile':'MIT','bundle_suite':snapshot} for name in SUITE}


def deps(name,s):
    v=s['version']
    if name in ('bundle-cli','bundle-portal'): return HOST_DEPS
    if name=='bundle-runtime': return set()
    if name=='bundle-manager': return {'glibc','libgcc','qt6-base','qt6-wayland','bundle-cli='+v}
    require(name==META,'Unknown Bundle component')
    return {n+'='+v for n in ('bundle-cli','bundle-portal','bundle-manager')}


def binary(name):
    require(name in SUITE and name!=META,'Unknown Bundle executable owner')
    return 'usr/bin/'+('bundle' if name=='bundle-cli' else name)


def common_paths(name):
    return (f'usr/share/licenses/{name}/LICENSE',f'usr/share/{name}/Cargo.lock',
            f'usr/share/{name}/build-receipt.json',f'usr/share/licenses/{name}/third-party/')


def receipt(name,s):
    validate(s)
    return (json.dumps({'component':name,'source':s['source'],'version':s['version'],
                        'source_tree':s['source_tree'],'rust':s['rust'],
                        'cargo_lock_sha256':s['cargo_lock_sha256'],
                        'notices_sha256':digest(json.dumps(s['notices'],sort_keys=True).encode())},
                        sort_keys=True,indent=2)+'\n').encode()


def stage(s,dest,cargo,rust_docs,name):
    validate(s);require(name in SUITE and name!=META,'Cannot stage files in metapackage')
    # Source directory is the checked-out upstream repository (PKGBUILD cd).
    license_file,lock_file,receipt_file,prefix=common_paths(name)
    for rel,source in ((license_file,'LICENSE'),(lock_file,'Cargo.lock')):
        p=Path(source); data=p.read_bytes()
        require(p.is_file() and not p.is_symlink() and digest(data)==s['fixed_files'][source],
                'Unexpected Bundle source fixed file: '+source)
        out=dest/rel;out.parent.mkdir(parents=True,exist_ok=True);out.write_bytes(data);out.chmod(0o644)
    if name=='bundle-portal':
        for rel in PORTAL_ASSETS:
            p=dest/rel
            require(p.is_file() and not p.is_symlink() and digest(p.read_bytes())==s['fixed_files'][rel],
                    'Unexpected Bundle installed fixed file: '+rel)
    if name in RUST_COMPONENTS:
        for rel, hash_ in s['notices'].items():
            first,tail=rel.split('/',1)
            if first=='rust-'+s['rust']: candidates=[rust_docs/tail]
            else: candidates=list((cargo/'registry/src').glob(f'*/{first}/{tail}'))
            candidates=[p for p in candidates if p.is_file() and not p.is_symlink()]
            require(len(candidates)==1 and digest(candidates[0].read_bytes())==hash_,
                    'Missing, ambiguous or changed Bundle notice: '+rel)
            out=dest/prefix/rel;out.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(candidates[0],out);out.chmod(0o644)
    out=dest/receipt_file;out.write_bytes(receipt(name,s));out.chmod(0o644)


def verify_static(data):
    phoff=int.from_bytes(data[32:40],'little');phnum=int.from_bytes(data[56:58],'little')
    for i in range(phnum):
        kind,_,offset,_,_,size,_,_=struct.unpack_from('<IIQQQQQQ',data,phoff+i*56)
        require(kind!=3,'Bundle portable ELF contains an interpreter')
        if kind==2:
            require(offset+size<=len(data) and size%16==0,'Malformed Bundle dynamic table')
            for pos in range(offset,offset+size,16):
                tag,_=struct.unpack_from('<qQ',data,pos)
                require(tag!=1,'Bundle portable ELF has DT_NEEDED')
                if tag==0:break


def verify_package(path, info, name, s, verify_elf):
    validate(s);require(name in SUITE,'Unknown Bundle package')
    def exact(key,expected):
        rows=re.findall(rf'^{key} = (.*)$',info,re.M)
        require(len(rows)==len(expected) and set(rows)==expected,'Unexpected Bundle '+key)
    exact('pkgbase',{META});exact('depend',deps(name,s));exact('license',{'MIT'})
    for key in ('conflict','provides','replaces','backup','install'):exact(key,set())
    optional=re.findall(r'^optdepend = (.*)$',info,re.M)
    if name in (META,'bundle-cli'):
        require(any(x.startswith('bundle-runtime='+s['version']+': ') for x in optional),
                'Missing version-bound optional packaging runtime')
    if name==META:require(len(optional)==1,'Unexpected Bundle metapackage optdepends')
    expected={'.PKGINFO','.BUILDINFO','.MTREE'};hashes={};bin_path=None;rec=None
    if name!=META:
        bin_path=binary(name);lic,lock,rec,prefix=common_paths(name)
        hashes={lic:s['fixed_files']['LICENSE'],lock:s['cargo_lock_sha256']}
        if name=='bundle-portal':hashes.update({f:s['fixed_files'][f] for f in PORTAL_ASSETS})
        if name in RUST_COMPONENTS:hashes.update({prefix+k:v for k,v in s['notices'].items()})
        expected|={bin_path,rec}|set(hashes)
    dirs={str(p) for f in expected for p in Path(f).parents if str(p)!='.'}
    files=set();seen=set();total=0
    with subprocess.Popen(['zstd','-dc','--',str(path)],stdout=subprocess.PIPE) as proc:
        with tarfile.open(fileobj=proc.stdout,mode='r|',ignore_zeros=True) as archive:
            for m in archive:
                key=m.name.rstrip('/')
                require(key not in seen and m.uid==m.gid==0 and not m.pax_headers,'Unexpected Bundle package envelope')
                seen.add(key)
                if m.isdir():
                    require(key in dirs and m.mode==0o755,'Unexpected Bundle directory');continue
                require(m.type in (tarfile.REGTYPE,tarfile.AREGTYPE) and key in expected
                        and m.mode==(0o755 if key==bin_path else 0o644) and 0<m.size<=64*1024**2,
                        'Unexpected Bundle file or mode: '+key)
                total+=m.size;require(total<=256*1024**2,'Excess Bundle payload');files.add(key)
                if key==bin_path:
                    stream=archive.extractfile(m);header=stream.read(64);verify_elf(header,m.size,key)
                    if name in ('bundle-cli','bundle-runtime'):verify_static(header+stream.read())
                elif key==rec:require(archive.extractfile(m).read()==receipt(name,s),'Wrong Bundle build receipt')
                elif key in hashes:require(digest(archive.extractfile(m).read())==hashes[key],'Altered Bundle fixed file/notice: '+key)
        require(proc.wait()==0,'Invalid Bundle compressed payload')
    require(files==expected,'Incomplete Bundle package')


def legacy_portal(entry,plan):
    legacy=plan['bundle']
    return entry is not None and entry['version']==legacy['version'] and entry['sha256']==legacy['sha256'] and entry['filename']==f"bundle-portal-{legacy['version']}-x86_64.pkg.tar.zst"


def previous_suite(db, prior, plan):
    present=set(SUITE)&db.keys()
    if present=={'bundle-portal'} and legacy_portal(db['bundle-portal'],plan): return None
    require(present==set(SUITE),'Incomplete previous signed Bundle suite')
    s=validate(prior['bundle']['bundle_suite'])
    for name in SUITE:
        row=prior[name]
        require(row.get('bundle_suite')==s and row['version']==s['version'] and row['source']==s['source']
                and db[name]['version']==s['version'] and row.get('license_profile')=='MIT',
                'Mixed previous Bundle suite generations')
    return s


if __name__=='__main__':
    action,plan,*args=sys.argv[1:];s=validate(json.loads(Path(plan).read_text())['bundle_suite'])
    if action=='pins' and not args:
        for value in (s['source'],s['version'],s['rust'],s['source_tree'],s['cargo_lock_sha256'],s['upstream_version']):print(value)
    elif action=='stage' and len(args)==4:stage(s,*(Path(a) for a in args[:3]),args[3])
    else:raise SystemExit('usage: bundle_full.py pins PLAN | stage PLAN DEST CARGO_HOME RUST_DOCS COMPONENT')
