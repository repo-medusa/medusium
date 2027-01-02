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
import tomllib
import uuid

import promote as p
import bundle_full
from resolved_lock import read_generated_lock, read_lock_file
sync = importlib.import_module("sync-lawn-main")
ROOT = Path(__file__).resolve().parent.parent
KEY = ROOT / 'ci/medusium-key.asc'
META_NAME = 'lawn-desktop'
RETIRED_SHELL = frozenset({'lawn-dock', 'lawn-panel', 'lawn-launcher'})
META_DEPENDS = frozenset({'compositor', 'lawn-shell', 'lawn-settings'})
META_LOGICAL_DEPENDS = frozenset({'lawn-compositor', 'lawn-shell', 'lawn-settings'})
CANONICAL_DESKTOP = META_LOGICAL_DEPENDS | {META_NAME}
META_RECIPE = ROOT / 'packaging/lawn-desktop/PKGBUILD'
META_VERSION = '0.0.2-1'
# The metapackage has no upstream source tree; bind provenance to its recipe.
META_SOURCE = hashlib.sha1(f'blob {META_RECIPE.stat().st_size}\0'.encode() + META_RECIPE.read_bytes()).hexdigest()
CATALOG = {**p.PACKAGES, **bundle_full.catalog(p.PLAN["bundle_suite"]), META_NAME: {'version': META_VERSION, 'source': META_SOURCE, 'source_kind': 'recipe-blob'}}
NAMES = (*bundle_full.SUITE, *sync.ORDER, META_NAME)
FILENAME = re.compile(r'[a-z0-9.-]+-x86_64\.pkg\.tar\.zst')
PROOF = 'lawn-provenance.json'


def selected_source_metadata(name, old, source, snapshot, resolved_root):
    p.require(name in sync.ORDER,'Retired or unknown source package')
    repo = sync.source_repo(name)
    if snapshot is not None:
        record = snapshot.get(name, {})
        p.require(record.get('source') == source and record.get('state') in ('source','generated'),
                  'Dependency resolution is incomplete or source main advanced')
    else:
        record = {'state':'source'}
    tracked = sync.source_has_lock(repo, source)
    p.require(tracked == (record['state']=='source'), 'Resolved lock origin differs from exact source tree')
    actual = (sync.compositor_package_name(sync.source_file(repo, source, 'packaging/arch/PKGBUILD'))
              if name == 'lawn-compositor' else name)
    old_actual = p.actual_package_name(name, old) if old else name
    p.require(old_actual != 'compositor' or actual == 'compositor', 'Refusing compositor package name reversal')
    proof = {'source': source, 'result': 'not-run', 'policy': 'build-only'}
    if tracked:
        if old and old['source'] == source and old_actual == actual:
            return None
        new = sync.build_metadata(name, old, source, proof)
        p.require(p.actual_package_name(name,new)==actual, 'Package name changed during planning')
        new.pop('lock_origin',None)
        return new
    p.require(snapshot is not None and record['state']=='generated', 'No generated lock receipt')
    refs = {k:record[k] for k in ('toolkit','framework')}
    receipt,data = read_generated_lock(resolved_root,name,source,**refs,
                                       expected_sha256=record['cargo_lock_sha256'])
    # When the manifest has not changed, a newer package generation must not
    # silently rewind a moving dependency (literal pins cannot change).
    if old and old['source']==source:
        for key,dependency_repo in (('toolkit',sync.TOOLKIT_REPO),('framework',sync.FRAMEWORK_REPO)):
            previous,selected=old.get(key),refs[key]
            if previous is not None and selected is not None and previous!=selected:
                sync.require_ancestor(dependency_repo,previous,selected,'Selected '+key)
    def read(r,sha,path):
        if (r,sha,path)==(repo,source,'Cargo.lock'):
            return data
        return sync.source_file(r,sha,path)
    key = 'compositor' if name == 'lawn-compositor' else 'native'
    # A current source/lock does not allow changing an already planned
    # package's required source-owned notice under the same version.
    notice_current=(name!='lawn-settings' or (old or {}).get('native',{}).get('notices',{}).get(p.LAUNCHER_SELECTION_NOTICE)
                    ==p.LAUNCHER_SELECTION_NOTICE_SHA)
    if notice_current and old and old['source']==source and old_actual==actual and old.get('lock_origin')=='generated' and (
        old[key]['cargo_lock_sha256']==receipt['cargo_lock_sha256'] and
        old.get('toolkit')==refs['toolkit'] and old.get('framework')==refs['framework']):
        return None
    new = sync.build_metadata(name,old,source,proof,read,refs)
    p.require(new[key]['cargo_lock_sha256']==receipt['cargo_lock_sha256'] and
              new.get('toolkit')==refs['toolkit'] and new.get('framework')==refs['framework'] and
              p.actual_package_name(name,new)==actual,
              'Generated lock/metadata identity mismatch')
    new['lock_origin']='generated'
    return new


def select_source_snapshot(name, old, snapshot):
    """Keep the resolver's exact snapshot if upstream advanced normally."""
    repo=sync.source_repo(name)
    head=sync.main_sha(repo)
    if snapshot is None:
        source=head
    else:
        record=snapshot.get(name,{})
        p.require(record.get('state') in ('source','generated'),'Dependency resolution is incomplete')
        source=record.get('source')
        sync.require_ancestor(repo,source,head,'Resolved source')
    if old:
        sync.require_ancestor(repo,old['source'],source,'Source plan')
    return source


def select_bundle_plan(old, snapshot_path):
    row=json.loads(snapshot_path.read_text())
    p.require(row.get('state')=='resolved','Bundle dependency resolution failed')
    source={k:v for k,v in row.items() if k!='state'}
    bundle_full.validate(source,planned=False)
    selected=source['source']
    sync.require_ancestor(bundle_full.REPO,selected,sync.main_sha(bundle_full.REPO),'Resolved Bundle source')
    sync.require_ancestor(bundle_full.REPO,old['source'],selected,'Bundle source plan')
    tree=sync.gh(bundle_full.REPO,'git/commits/'+selected).get('tree',{}).get('sha')
    p.require(tree==source['source_tree'],'Bundle resolved tree changed')
    paths={
        'Cargo.lock':'Cargo.lock','LICENSE':'LICENSE',
        'usr/share/dbus-1/services/io.github.fakelog.Bundle.Portal.service':'packaging/bundle-portal/io.github.fakelog.Bundle.Portal.service',
        'usr/share/applications/io.github.fakelog.Bundle.Portal.desktop':'packaging/bundle-portal/io.github.fakelog.Bundle.Portal.desktop',
        'usr/share/applications/io.github.fakelog.Bundle.Notifications.desktop':'packaging/bundle-portal/io.github.fakelog.Bundle.Notifications.desktop',
        'usr/share/mime/packages/io.github.fakelog.Bundle.xml':'crates/bundle-xdg/src/bundle-package.xml',
    }
    for name,path in paths.items():
        p.require(bundle_full.digest(sync.source_file(bundle_full.REPO,selected,path))==source['fixed_files'][name],
                  'Bundle source receipt changed: '+path)
    manifest=tomllib.loads(sync.source_file(bundle_full.REPO,selected,'Cargo.toml').decode())
    p.require(manifest['workspace']['package']['version']==source['upstream_version'],'Bundle upstream version changed')
    return bundle_full.next_plan(old,source)


def plan():
    result = copy.deepcopy(p.PLAN)
    failed = False
    canonical_failed = False
    bundle_accepted = False
    resolved_root=Path('resolved-locks')
    snapshot_path=resolved_root/'snapshot.json'
    snapshot=json.loads(snapshot_path.read_text()) if snapshot_path.is_file() else None
    try:
        new=select_bundle_plan(p.PLAN['bundle_suite'],resolved_root/'bundle-suite.json')
        bundle_accepted=True
        if new!=p.PLAN['bundle_suite']:
            result['bundle_suite']=new
            print(f"Bundle: {new['source'][:12]} -> {new['version']}",flush=True)
    except Exception as error:
        failed=True
        print(f'::warning::Bundle: cannot update source pin: {error}',flush=True)
    for name in sync.ORDER:
        try:
            old = p.LAWN.get(name)
            source = select_source_snapshot(name,old,snapshot)
            new = selected_source_metadata(name,old,source,snapshot,resolved_root)
            if new is None:
                continue
            new.update(workflow='.github/workflows/build-packages.yml', job='build', integrated=True)
            result['lawn'][name] = new
            print(f'{name}: {source[:12]} -> {new["version"]}', flush=True)
        except Exception as error:
            failed = True
            canonical_failed |= name in META_LOGICAL_DEPENDS
            print(f'::warning::{name}: cannot update source pin: {error}', flush=True)
    p.require(not canonical_failed,'Incomplete canonical desktop source plan')
    sync.require_desktop_sources(result['lawn'])
    if result != p.PLAN:
        selected=result['lawn']['lawn-compositor']
        (ROOT/'packaging/lawn-compositor/source-revision').write_text(selected['source']+'\n')
        (ROOT/'packaging/lawn-compositor/source-qualification.json').write_text(json.dumps(selected['source_checks'],indent=2)+'\n')
        sync.PLAN_PATH.write_text(json.dumps(result,indent=2)+'\n')
    with open(os.environ['GITHUB_OUTPUT'],'a') as out:
        print(f'plan_failed={str(failed).lower()}',file=out)
        print(f'bundle_plan_accepted={str(bundle_accepted).lower()}',file=out)


def database(path):
    result = {}
    with tarfile.open(path, 'r:*') as archive:
        for member in archive:
            if not member.isfile() or not member.name.endswith('/desc'):
                continue
            f = archive.extractfile(member)
            d = p.parse_desc(f.read())
            actual, version, filename, digest = (d[k][0] for k in ('%NAME%','%VERSION%','%FILENAME%','%SHA256SUM%'))
            name = p.logical_package_name(actual)
            p.require(name in set(NAMES)|RETIRED_SHELL and name not in result and FILENAME.fullmatch(filename)
                      and filename == f'{actual}-{version}-x86_64.pkg.tar.zst'
                      and p.HEX.fullmatch(digest), 'Malformed or duplicate signed package database')
            result[name] = {'version':version,'filename':filename,'sha256':digest}
            if actual != name:
                result[name]['package_name'] = actual
    p.require('bundle-portal' in result, 'Signed database lost Bundle Portal')
    return result


def fetch_signed(name, folder, verifier, query=''):
    p.fetch('x86_64/'+name+query, folder/name)
    p.fetch('x86_64/'+name+'.sig'+query, folder/(name+'.sig'))
    verifier.verify(folder/name)


def check_provenance_entry(name, info, entry):
    p.require(info['filename']==entry['filename'] and info['sha256']==entry['sha256']
              and info['version']==entry['version']
              and p.actual_package_name(name, info)==p.actual_package_name(name, entry),
              'Signed source catalog differs from database')


def validate_prior(db,prior):
    legacy=bundle_full.legacy_portal(db.get('bundle-portal'),p.PLAN)
    p.require(set(prior)==set(db)-({'bundle-portal'} if legacy else set()),'Signed source catalog differs from database')
    for name,info in prior.items():
        check_provenance_entry(name,info,db[name])
    bundle_full.previous_suite(db,prior,p.PLAN)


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
                    validate_prior(db,prior)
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
    if name in bundle_full.SUITE:
        info = p.command('tar', '--zstd', '-xOf', str(path), '.PKGINFO')
        bundle_full.verify_package(path,info,name,CATALOG[name]['bundle_suite'],p.verify_native_elf)
        return
    if name != META_NAME:
        return
    info = p.command('tar', '--zstd', '-xOf', str(path), '.PKGINFO')
    deps = re.findall(r'^depend = (.*)$', info, re.M)
    p.require(len(deps) == len(META_DEPENDS) and set(deps) == META_DEPENDS,
              'Unexpected metapackage dependencies')
    conflicts = re.findall(r'^conflict = (.*)$', info, re.M)
    p.require(len(conflicts)==len(RETIRED_SHELL) and set(conflicts)==RETIRED_SHELL,
              'Unexpected metapackage conflicts')
    p.require(not re.search(r'^(?:optdepend|provides|replaces|backup|install) = ', info, re.M),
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


def generated_lock_info(name, filename, meta, *, prior=False):
    """Return the signed/hash-bound sidecar receipt without changing old packages."""
    origin = meta.get('lock_origin', 'source')
    p.require(origin in ('source', 'generated'), 'Unknown lock origin')
    if origin == 'source':
        p.require('lock_filename' not in meta and 'cargo_lock_sha256' not in meta,
                  'Unexpected generated lock receipt for source-locked package')
        return {}
    p.require(name in sync.ORDER and FILENAME.fullmatch(filename), 'Unexpected lock sidecar owner')
    lock_filename = filename + '.Cargo.lock'
    if prior:
        digest = meta.get('cargo_lock_sha256', '')
        p.require(meta.get('lock_filename') == lock_filename, 'Signed lock filename differs from package')
    else:
        digest = meta['compositor' if name == 'lawn-compositor' else 'native']['cargo_lock_sha256']
    p.require(isinstance(digest, str) and p.HEX.fullmatch(digest), 'Invalid generated lock digest')
    return {'lock_origin': 'generated', 'lock_filename': lock_filename, 'cargo_lock_sha256': digest}


def verify_lock_sidecar(folder, info):
    if not info:
        return
    read_lock_file(folder / info['lock_filename'], info['cargo_lock_sha256'])


def compile_package(name, folder):
    script, args = {
        'lawn-settings': ('build-lawn-settings.sh', []),
        'lawn-compositor': ('build-lawn-preview.sh', []),
        'lawn-shell': ('build-lawn-optional-app.sh', ['lawn-shell']),
        'lawn-auth': ('build-lawn-optional-app.sh', ['lawn-auth']),
        'lawn-calculator': ('build-lawn-calculator.sh', []),
        META_NAME: ('build-lawn-meta.sh', []),
    }[name]
    filename = package_filename(name)
    meta = CATALOG[name]
    info = generated_lock_info(name, filename, meta)
    with tempfile.TemporaryDirectory() as tmp:
        extra = []
        if info:
            _, data = read_generated_lock(Path('resolved-locks'), name, meta['source'],
                                          toolkit=meta.get('toolkit'), framework=meta.get('framework'),
                                          expected_sha256=info['cargo_lock_sha256'])
            build_lock = Path(tmp) / 'Cargo.lock'
            build_lock.write_bytes(data)
            extra = ['-v', f'{build_lock}:/resolved/Cargo.lock:ro',
                     '-e', 'MEDUSIUM_RESOLVED_LOCK=/resolved/Cargo.lock']
        subprocess.run(['docker','run','--rm','-v',f'{ROOT}/packaging:/src/packaging:ro',
                        '-v',f'{ROOT}/ci:/src/ci:ro','-v',f'{folder.resolve()}:/out',
                        *extra,'archlinux:base','bash','/src/ci/'+script,*args],check=True)
        if info:
            shutil.copyfile(build_lock, folder/info['lock_filename'])
    p.require([x.name for x in folder.glob('*.pkg.tar.zst')] == [filename], 'Wrong built package')
    verify_package(folder/filename, name)
    verify_lock_sidecar(folder, info)
    keep = {filename} | ({info['lock_filename']} if info else set())
    for child in folder.iterdir():
        if child.name not in keep:
            if child.is_dir(): shutil.rmtree(child)
            else: child.unlink()
    return filename


def require_new_suite(desired, previous):
    bundle_full.validate(desired)
    if previous is None:
        return
    p.require(desired['generation']>previous['generation'] and desired['source']!=previous['source']
              and tuple(map(int,desired['upstream_version'].split('.')))>=tuple(map(int,previous['upstream_version'].split('.'))),
              'Refusing Bundle suite downgrade or same-source republish')


def compile_bundle_suite(out):
    with tempfile.TemporaryDirectory() as tmp:
        folder=Path(tmp)
        subprocess.run(['docker','run','--rm','-v',f'{ROOT}/packaging:/src/packaging:ro',
                        '-v',f'{ROOT}/ci:/src/ci:ro','-v',f'{folder}:/out',
                        'archlinux:base','bash','/src/ci/build-bundle.sh'],check=True)
        expected={package_filename(name) for name in bundle_full.SUITE}
        p.require({x.name for x in folder.iterdir()}==expected,'Wrong Bundle suite output set')
        for name in bundle_full.SUITE:
            verify_package(folder/package_filename(name),name)
        # No package becomes visible to batch until every component passed.
        for name in bundle_full.SUITE:
            shutil.copyfile(folder/package_filename(name),out/name/package_filename(name))


def check_legacy_portal(folder,entry,verifier):
    p.require(bundle_full.legacy_portal(entry,p.PLAN),'Unexpected legacy Bundle Portal')
    validate_cached(folder,entry,verifier)
    p.check_sha(folder/(entry['filename']+'.sig'),p.PLAN['bundle']['signature_sha256'])


def resolved_bundle_matches(desired):
    p.require(os.environ.get('BUNDLE_PLAN_ACCEPTED')=='true','Bundle snapshot not accepted by planner; retaining signed suite')
    row=json.loads(Path('resolved-locks/bundle-suite.json').read_text())
    p.require(row.get('state')=='resolved','Bundle resolution unavailable; retaining signed suite')
    snapshot={k:v for k,v in row.items() if k!='state'}
    bundle_full.validate(snapshot,planned=False)
    p.require(all(desired[k]==snapshot[k] for k in bundle_full.SNAPSHOT_FIELDS),
              'Bundle source snapshot differs from prepared plan; retaining signed suite')


def build_bundle_suite(out,old,prior,verifier):
    previous=bundle_full.previous_suite(old,prior,p.PLAN)
    desired=p.PLAN['bundle_suite'];status={}
    for name in bundle_full.SUITE:(out/name).mkdir()
    if previous!=desired:
        try:
            resolved_bundle_matches(desired)
            require_new_suite(desired,previous)
            compile_bundle_suite(out)
            return {name:{'state':'built','filename':package_filename(name)} for name in bundle_full.SUITE}
        except Exception as error:
            print(f'::warning::Bundle suite build failed: {error}',flush=True)
            for name in bundle_full.SUITE:
                shutil.rmtree(out/name);(out/name).mkdir()
    for name in bundle_full.SUITE:
        entry=old.get(name)
        if entry is None:
            status[name]={'state':'failed','filename':''};continue
        folder=out/name;filename=entry['filename']
        fetch_signed(filename,folder,verifier)
        if previous is None:check_legacy_portal(folder,entry,verifier)
        else:validate_cached(folder,entry,verifier)
        status[name]={'state':'cached' if previous==desired else 'fallback','filename':filename}
    return status


def validate_bundle_status(status,old,prior):
    previous=bundle_full.previous_suite(old,prior,p.PLAN)
    desired=p.PLAN['bundle_suite']
    built={name for name in bundle_full.SUITE if status[name]['state']=='built'}
    if built:
        p.require(os.environ.get('BUNDLE_PLAN_ACCEPTED')=='true','Unaccepted Bundle source plan at signing admission')
        p.require(built==set(bundle_full.SUITE),'Partial Bundle suite build')
        require_new_suite(desired,previous)
        p.require(all(status[name]['filename']==package_filename(name) for name in bundle_full.SUITE),
                  'Mixed Bundle suite build filenames')
    else:
        for name in bundle_full.SUITE:
            entry=old.get(name)
            expected={'state':'failed','filename':''} if entry is None else {
                'state':'cached' if previous==desired else 'fallback','filename':entry['filename']}
            p.require(status[name]==expected,'Mixed Bundle suite cache/fallback')


def build():
    out = Path('incoming').resolve()
    out.mkdir()
    base=out/'base'
    base.mkdir()
    verifier=p.Verifier(KEY)
    try:
        old=fetch_base(base,verifier)
        prior=json.loads((base/PROOF).read_text())['packages']
        status=build_bundle_suite(out,old,prior,verifier)
        for name in NAMES:
            if name in bundle_full.SUITE: continue
            print(f'::group::{name}',flush=True)
            previous=old.get(name)
            desired=CATALOG.get(name)
            folder=out/name
            folder.mkdir()
            state='failed'
            filename=''
            if desired and (not previous or previous['filename'] != package_filename(name)):
                try:
                    if previous:
                        # Numeric generation is monotonic; never downgrade a signed feed.
                        require_newer(name, desired['version'], previous['version'])
                    if name == META_NAME:
                        p.require(all(status[dep]['state'] in ('built','cached')
                                      and status[dep]['filename']==package_filename(dep)
                                      for dep in META_LOGICAL_DEPENDS),
                                  'Exact canonical metapackage dependencies are not available')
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
                info = generated_lock_info(name, filename, prior[name], prior=True)
                if info:
                    p.fetch('x86_64/'+info['lock_filename'], folder/info['lock_filename'])
                    verify_lock_sidecar(folder, info)
                state='cached' if desired and filename==package_filename(name) else 'fallback'
            status[name]={'state':state,'filename':filename}
            print(f'{name}: {state} {filename}',flush=True)
            print('::endgroup::',flush=True)
        (out/'status.json').write_text(json.dumps(status,indent=2)+'\n')
    finally:
        verifier.close()


def require_desktop_cohort(status):
    # No fallback or partial migration of the canonical desktop: if any
    # selected package failed, do not publish over the current signed feed.
    p.require(p.actual_package_name('lawn-compositor',CATALOG['lawn-compositor'])=='compositor',
              'Canonical compositor package required')
    for name in CANONICAL_DESKTOP:
        row=status.get(name,{})
        p.require(row.get('state') in ('built','cached')
                  and row.get('filename')==package_filename(name),
                  'Exact canonical desktop package failed: '+name)


def verify_cached_desktop(name,path,known,entry):
    desired=CATALOG[name]
    check_provenance_entry(name,known,entry)
    p.require(all(known.get(key)==desired.get(key) for key in
                  ('source','version','toolkit','framework','license_profile','source_kind'))
              and p.actual_package_name(name,known)==p.actual_package_name(name,desired),
              'Cached canonical package provenance differs from selected plan: '+name)
    p.require(generated_lock_info(name,path.name,known,prior=True)==generated_lock_info(name,path.name,desired),
              'Cached canonical package lock differs from selected plan: '+name)
    verify_package(path,name)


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
        validate_prior(old,prior)
        status=json.loads((incoming/'status.json').read_text())
        p.require(set(status)==set(NAMES),'Incomplete build manifest')
        validate_bundle_status(status,old,prior)
        require_desktop_cohort(status)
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
                p.require(META_LOGICAL_DEPENDS <= all_info.keys(), 'Metapackage dependencies missing from publication')
            if state=='built':
                p.require(filename==package_filename(name)
                          and (name not in old or filename!=old[name]['filename']), 'Unexpected package build')
                verify_package(source,name)
                meta=CATALOG[name]
                all_info[name]={k:meta[k] for k in ('source','version','toolkit','framework','license_profile','source_kind','package_name','bundle_suite') if k in meta}
                all_info[name]['source_checks']={'result':'not-run','policy':'build-only'}
                info = generated_lock_info(name, filename, meta)
            else:
                p.require(state in ('cached','fallback') and name in old
                          and filename==old[name]['filename'],'Wrong signed cache/fallback')
                validate_cached(incoming/name,old[name],verifier)
                if name in CANONICAL_DESKTOP and state=='cached':
                    verify_cached_desktop(name,source,prior[name],old[name])
                shutil.copyfile(str(source)+'.sig',repo/(filename+'.sig'))
                if name!='bundle-portal' or not bundle_full.legacy_portal(old[name],p.PLAN):
                    known=prior[name]
                    check_provenance_entry(name, known, old[name])
                    all_info[name]={k:known[k] for k in ('source','version','toolkit','framework','source_checks','license_profile','source_kind','package_name','bundle_suite') if k in known}
                    all_info[name]['version']=old[name]['version']
                    info = generated_lock_info(name, filename, known, prior=True)
                else:
                    check_legacy_portal(incoming/name,old[name],verifier)
                    info = {}
            if state=='fallback':
                complete=False
            shutil.copyfile(source,repo/filename)
            digest=p.sha(repo/filename)
            sums.append(f'{digest}  {filename}\n')
            if name in all_info:
                all_info[name].update(filename=filename,sha256=digest)
                if info:
                    verify_lock_sidecar(incoming/name, info)
                    shutil.copyfile(incoming/name/info['lock_filename'], repo/info['lock_filename'])
                    sums.append(f"{info['cargo_lock_sha256']}  {info['lock_filename']}\n")
                    all_info[name].update(info)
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
