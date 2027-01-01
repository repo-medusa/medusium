#!/usr/bin/env python3
"""Cutefish-style incremental build, signed cache/fallback, one publication."""
import copy
import hashlib
import importlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid

import promote as p
sync = importlib.import_module("sync-lawn-main")
ROOT = Path(__file__).resolve().parent.parent
KEY = ROOT / 'ci/medusium-key.asc'
META_NAME = 'lawn-desktop'
META_DEPENDS = frozenset({'lawn-compositor', 'lawn-dock', 'lawn-panel', 'lawn-launcher', 'lawn-settings'})
META_RECIPE = ROOT / 'packaging/lawn-desktop/PKGBUILD'
META_VERSION = '0.0.1-1'
# The metapackage has no upstream source tree; bind provenance to its recipe.
META_SOURCE = hashlib.sha1(f'blob {META_RECIPE.stat().st_size}\0'.encode() + META_RECIPE.read_bytes()).hexdigest()
CATALOG = {**p.PACKAGES, META_NAME: {'version': META_VERSION, 'source': META_SOURCE, 'source_kind': 'recipe-blob'}}
NAMES = ('bundle-portal', *sync.ORDER, META_NAME)
FILENAME = re.compile(r'[a-z0-9.-]+-x86_64\.pkg\.tar\.zst')
PROOF = 'lawn-provenance.json'


def plan():
    result = copy.deepcopy(p.PLAN)
    failed = False
    for name in sync.ORDER:
        try:
            old = p.LAWN.get(name)
            source = sync.main_sha('os-medusa/' + name)
            if old and old['source'] == source:
                continue
            if old:
                ancestry = sync.gh('os-medusa/' + name, f'compare/{old["source"]}...{source}?per_page=1')
                p.require(ancestry.get('status') == 'ahead' and ancestry.get('behind_by') == 0,
                          'Source main is not a fast-forward')
            proof = {'source': source, 'result': 'not-run', 'policy': 'build-only'}
            new = sync.build_metadata(name, old, source, proof)
            new.update(workflow='.github/workflows/build-packages.yml', job='build', integrated=True)
            result['lawn'][name] = new
            if name == 'lawn-compositor':
                (ROOT/'packaging/lawn-compositor/source-revision').write_text(source+'\n')
                (ROOT/'packaging/lawn-compositor/source-qualification.json').write_text(json.dumps(proof,indent=2)+'\n')
            print(f'{name}: {source[:12]} -> {new["version"]}', flush=True)
        except Exception as error:
            failed = True
            print(f'::warning::{name}: cannot update source pin: {error}', flush=True)
    if result != p.PLAN:
        sync.PLAN_PATH.write_text(json.dumps(result,indent=2)+'\n')
    with open(os.environ['GITHUB_OUTPUT'],'a') as out:
        print(f'plan_failed={str(failed).lower()}',file=out)


def database(path):
    result = {}
    with tarfile.open(path, 'r:*') as archive:
        for member in archive:
            if not member.isfile() or not member.name.endswith('/desc'):
                continue
            f = archive.extractfile(member)
            d = p.parse_desc(f.read())
            name, version, filename, digest = (d[k][0] for k in ('%NAME%','%VERSION%','%FILENAME%','%SHA256SUM%'))
            p.require(name in NAMES and name not in result and FILENAME.fullmatch(filename)
                      and filename == f'{name}-{version}-x86_64.pkg.tar.zst'
                      and p.HEX.fullmatch(digest), 'Malformed signed package database')
            result[name] = {'version':version,'filename':filename,'sha256':digest}
    p.require('bundle-portal' in result, 'Signed database lost Bundle Portal')
    return result


def fetch_signed(name, folder, verifier, query=''):
    p.fetch('x86_64/'+name+query, folder/name)
    p.fetch('x86_64/'+name+'.sig'+query, folder/(name+'.sig'))
    verifier.verify(folder/name)


def fetch_base(folder, verifier, provenance=True):
    # Pages may briefly serve a database and detached signature from different
    # deployments. Retry the complete pair with a fresh URL; never admit a bad
    # signature or mismatched signed source catalog.
    for attempt in range(5):
        try:
            with tempfile.TemporaryDirectory() as tmp:
                candidate=Path(tmp)
                query='?snapshot='+uuid.uuid4().hex
                fetch_signed('medusium.db',candidate,verifier,query)
                db=database(candidate/'medusium.db')
                names=['medusium.db']
                if provenance:
                    fetch_signed(PROOF,candidate,verifier,query)
                    prior=json.loads((candidate/PROOF).read_text())['packages']
                    p.require(set(prior)==set(db)-{'bundle-portal'},'Signed source catalog differs from database')
                    for name,info in prior.items():
                        p.require(info['filename']==db[name]['filename'] and info['sha256']==db[name]['sha256'],
                                  'Signed source catalog differs from database')
                    names.append(PROOF)
                for name in names:
                    for suffix in ('','.sig'):
                        shutil.copyfile(candidate/(name+suffix),folder/(name+suffix))
                return db
        except (subprocess.CalledProcessError, RuntimeError, OSError) as error:
            if attempt==4: raise
            print(f'::warning::Refreshing inconsistent Pages snapshot: {error}',flush=True)
            time.sleep(2**(attempt+1))


def validate_cached(folder, entry, verifier):
    path = folder / entry['filename']
    verifier.verify(path)
    p.check_sha(path, entry['sha256'])


def package_filename(name):
    return p.filename(name, CATALOG)


def verify_package(path, name):
    p.verify_package(path, name, CATALOG)
    if name != META_NAME:
        return
    info = p.command('tar', '--zstd', '-xOf', str(path), '.PKGINFO')
    deps = re.findall(r'^depend = (.*)$', info, re.M)
    p.require(len(deps) == len(META_DEPENDS) and set(deps) == META_DEPENDS,
              'Unexpected metapackage dependencies')
    p.require(not re.search(r'^(?:optdepend|provides|conflict|replaces|backup|install) = ', info, re.M),
              'Unexpected metapackage metadata')
    files = p.command('tar', '--zstd', '-tf', str(path)).splitlines()
    p.require(set(files) == {'.PKGINFO', '.BUILDINFO', '.MTREE'},
              'Metapackage must contain only package metadata')


def require_newer(name, desired, previous):
    if name == META_NAME:
        numeric = lambda version: tuple(map(int, re.fullmatch(r'(\d+)\.(\d+)\.(\d+)-(\d+)', version).groups()))
        p.require(numeric(desired) > numeric(previous), 'Refusing metapackage downgrade')
    else:
        gen = lambda version: int(re.search(r'\.r(\d+)\.', version)[1])
        p.require(gen(desired) > gen(previous), 'Refusing package downgrade')


def compile_package(name, folder):
    script, args = {
        'lawn-launcher': ('build-lawn-launcher.sh', []),
        'lawn-dock': ('build-lawn-shell.sh', ['dock']),
        'lawn-panel': ('build-lawn-shell.sh', ['panel']),
        'lawn-settings': ('build-lawn-settings.sh', []),
        'lawn-compositor': ('build-lawn-preview.sh', []),
        META_NAME: ('build-lawn-meta.sh', []),
    }[name]
    subprocess.run(['docker','run','--rm','-v',f'{ROOT}/packaging:/src/packaging:ro',
                    '-v',f'{ROOT}/ci:/src/ci:ro','-v',f'{folder.resolve()}:/out',
                    'archlinux:base','bash','/src/ci/'+script,*args],check=True)
    filename = package_filename(name)
    p.require([x.name for x in folder.glob('*.pkg.tar.zst')] == [filename], 'Wrong built package')
    verify_package(folder/filename, name)
    for child in folder.iterdir():
        if child.name != filename:
            if child.is_dir(): shutil.rmtree(child)
            else: child.unlink()
    return filename


def build():
    out = Path('incoming').resolve()
    out.mkdir()
    base=out/'base'
    base.mkdir()
    verifier=p.Verifier(KEY)
    try:
        old=fetch_base(base,verifier)
        status={}
        for name in NAMES:
            print(f'::group::{name}',flush=True)
            previous=old.get(name)
            desired=CATALOG.get(name)
            folder=out/name
            folder.mkdir()
            state='failed'
            filename=''
            if desired and (not previous or previous['filename'] != package_filename(name)) and name != 'bundle-portal':
                try:
                    if previous:
                        # Numeric generation is monotonic; never downgrade a signed feed.
                        require_newer(name, desired['version'], previous['version'])
                    if name == META_NAME:
                        p.require(all(status[dep]['state'] != 'failed' for dep in META_DEPENDS),
                                  'Metapackage dependencies are not available')
                    filename=compile_package(name,folder)
                    state='built'
                except Exception as error:
                    print(f'::warning::{name} build failed: {error}',flush=True)
                    shutil.rmtree(folder); folder.mkdir()
            if state!='built' and previous:
                # Do not replace an existing signed package with unsigned bytes.
                filename=previous['filename']
                fetch_signed(filename,folder,verifier)
                validate_cached(folder,previous,verifier)
                state='cached' if desired and filename==package_filename(name) else 'fallback'
            if name=='bundle-portal':
                p.require(state=='cached','Bundle Portal must retain its pinned release')
                p.check_sha(folder/filename,p.PLAN['bundle']['sha256'])
                p.check_sha(folder/(filename+'.sig'),p.PLAN['bundle']['signature_sha256'])
            status[name]={'state':state,'filename':filename}
            print(f'{name}: {state} {filename}',flush=True)
            print('::endgroup::',flush=True)
        (out/'status.json').write_text(json.dumps(status,indent=2)+'\n')
    finally:
        verifier.close()


def stage():
    incoming=Path('incoming')
    site=Path('site')
    site.mkdir()
    repo=site/'x86_64'
    repo.mkdir()
    verifier=p.Verifier(KEY)
    try:
        base=incoming/'base'
        verifier.verify(base/'medusium.db')
        verifier.verify(base/PROOF)
        with tempfile.TemporaryDirectory() as tmp:
            live=Path(tmp)
            fetch_base(live,verifier,provenance=False)
            p.require(p.sha(live/'medusium.db')==p.sha(base/'medusium.db'),
                      'Signed database changed during build; rebuild against the new feed')
        old=database(base/'medusium.db')
        prior=json.loads((base/PROOF).read_text())['packages']
        status=json.loads((incoming/'status.json').read_text())
        p.require(set(status)==set(NAMES),'Incomplete build manifest')
        all_info={}
        sums=[]
        complete=os.environ.get('PLAN_FAILED')!='true'
        for name in NAMES:
            entry=status[name]
            state,filename=entry['state'],entry['filename']
            if state=='failed':
                p.require(name not in old and not filename,'Cannot drop previously published package')
                complete=False
                continue
            p.require(FILENAME.fullmatch(filename), 'Unsafe package filename')
            source=incoming/name/filename
            if name == META_NAME:
                p.require(META_DEPENDS <= all_info.keys(), 'Metapackage dependencies missing from publication')
            if state=='built':
                p.require(name!='bundle-portal' and filename==package_filename(name)
                          and (name not in old or filename!=old[name]['filename']), 'Unexpected package build')
                verify_package(source,name)
                meta=CATALOG[name]
                all_info[name]={k:meta[k] for k in ('source','version','toolkit','framework','license_profile','source_kind') if k in meta}
                all_info[name]['source_checks']={'result':'not-run','policy':'build-only'}
            else:
                p.require(state in ('cached','fallback') and name in old
                          and filename==old[name]['filename'],'Wrong signed cache/fallback')
                validate_cached(incoming/name,old[name],verifier)
                if name == META_NAME and state == 'cached':
                    verify_package(source, name)
                    p.require(prior[name]['source'] == META_SOURCE,
                              'Metapackage recipe changed without version bump')
                shutil.copyfile(str(source)+'.sig',repo/(filename+'.sig'))
                if name!='bundle-portal':
                    known=prior[name]
                    p.require(known['filename']==filename and known['sha256']==old[name]['sha256'],
                              'Signed provenance differs from signed database')
                    all_info[name]={k:known[k] for k in ('source','version','toolkit','framework','source_checks','license_profile','source_kind') if k in known}
                    all_info[name]['version']=old[name]['version']
                else:
                    p.check_sha(source,p.PLAN['bundle']['sha256'])
                    p.check_sha(Path(str(source)+'.sig'),p.PLAN['bundle']['signature_sha256'])
            if state=='fallback':
                complete=False
            shutil.copyfile(source,repo/filename)
            digest=p.sha(repo/filename)
            sums.append(f'{digest}  {filename}\n')
            if name!='bundle-portal':
                all_info[name].update(filename=filename,sha256=digest)
            print(f'{name}: {state} {filename}')
        for source,destination in ((KEY,site/'medusium-key.asc'),(ROOT/'install.sh',site/'install.sh'),
                                   (ROOT/'ci/index.html',site/'index.html')):
            shutil.copyfile(source,destination)
        p.check_sha(site/'install.sh',p.PLAN['installer_sha256'])
        (repo/'SHA256SUMS').write_text(''.join(sorted(sums)))
        (repo/PROOF).write_text(json.dumps({'qualification':'experimental','packages':all_info},indent=2,sort_keys=True)+'\n')
        (site/'revision').write_text((os.environ['MEDUSIUM_PLAN_HEAD'] if complete else 'incomplete')+'\n')
    finally:
        verifier.close()


if __name__=='__main__':
    {'plan':plan,'build':build,'stage':stage}[sys.argv[1]]()
