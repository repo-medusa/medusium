#!/usr/bin/env python3
"""Select one ready main revision and advance the existing serialized signing plan.

The unsigned planner never reads a signing secret. It checks the live signed
base, exact source main ancestry, successful source CI and real evidence. It
writes the next monotone retirement record only; the existing build and
publisher independently validate the package and preserve the entire feed.
"""
import argparse
import base64
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import urllib.parse

import promote as p

ROOT = Path(__file__).resolve().parent.parent
PLAN_PATH = ROOT / 'ci/promotion-plan.json'
PLACEHOLDER = 'MEDUSIUM_APPROVED_BUILD_HEAD_REQUIRED'
REV = re.compile(r'[0-9a-f]{40}')
BASE_SHA = '3de2f30a2c48143ede7656e7aab45684e39734f2f9eb087f4df2c71ac520c594'
ORDER = ('lawn-dock', 'lawn-panel', 'lawn-compositor')
SHELL_FLOW = 'build-lawn-shell-preview.yml'
COMP_FLOW = 'build-lawn-preview.yml'


def require(ok, why):
    p.require(ok, why)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def gh(repo, relative):
    # The authenticated CLI reads only fixed repos and fixed endpoint paths;
    # no signing secret is in this workflow. Process output is parsed as data.
    return json.loads(subprocess.check_output(['gh', 'api', f'repos/{repo}/{relative}'], text=True))


def source_file(repo, sha, path):
    require(REV.fullmatch(sha) and not path.startswith('/') and '..' not in path.split('/'), 'Invalid source file')
    obj = gh(repo, 'contents/' + urllib.parse.quote(path, safe='/') + '?ref=' + sha)
    require(obj.get('type') == 'file' and obj.get('encoding') == 'base64' and obj.get('path') == path, 'Invalid source blob')
    data = base64.b64decode(obj['content'])
    require(len(data) == obj['size'], 'Truncated source blob')
    require(hashlib.sha1(f'blob {len(data)}\0'.encode() + data).hexdigest() == obj['sha'], 'Source blob mismatch')
    return data


def next_version(old, source):
    m = re.fullmatch(r'(0\.1\.[01])\.r([1-9][0-9]*)\.[0-9a-f]{12}-[1-9][0-9]*', old)
    require(m and REV.fullmatch(source), 'Unsupported package version/source format')
    return f'{m[1]}.r{int(m[2])+1}.{source[:12]}-1'


def main_sha(repo):
    ref = gh(repo, 'git/ref/heads/main')
    require(ref.get('ref') == 'refs/heads/main' and ref.get('object', {}).get('type') == 'commit', 'Not a main commit')
    source = ref['object']['sha']
    require(REV.fullmatch(source), 'Malformed main commit')
    return source


def inspect_source_run(repo, source, workflow, events, run, artifact_names=(), origin=None):
    if not (run.get('head_sha') == source and run.get('head_branch') == 'main'
            and run.get('head_repository', {}).get('full_name') == repo
            and run.get('path') == '.github/workflows/' + workflow and run.get('event') in events
            and (origin is None or run.get('display_title') == f'Lawn VM from validation {origin}')
            and run.get('status') == 'completed' and run.get('conclusion') == 'success'):
        return None
    rid = run['id']
    jobs = gh(repo, f'actions/runs/{rid}/jobs?per_page=100')['jobs']
    if not jobs or not all(j.get('conclusion') == 'success' for j in jobs):
        return None
    artifacts = gh(repo, f'actions/runs/{rid}/artifacts?per_page=100')['artifacts'] if artifact_names else []
    proof = {}
    for name in artifact_names:
        found = [a for a in artifacts if a.get('name') == name and a.get('expired') is False and a.get('size_in_bytes', 0) > 0]
        if len(found) != 1:
            return None
        proof[name] = found[0]['id']
    return {'run_id': rid, 'artifacts': proof}


def exact_source_run(repo, source, workflow, events, artifact_names=(), origin=None):
    q = f'actions/workflows/{workflow}/runs?branch=main&head_sha={source}&per_page=25'
    runs = gh(repo, q)['workflow_runs']
    # Latest exact run per workflow, not an older green run masking a failure.
    exact = [r for r in runs if r.get('head_sha') == source and r.get('head_branch') == 'main'
             and r.get('head_repository', {}).get('full_name') == repo
             and r.get('path') == '.github/workflows/' + workflow and r.get('event') in events
             and (origin is None or r.get('display_title') == f'Lawn VM from validation {origin}')]
    if not exact:
        return None
    run = max(exact, key=lambda r: (r['id'], r.get('run_attempt', 1)))
    return inspect_source_run(repo, source, workflow, events, run, artifact_names, origin)


def source_checks(name, sha):
    repo = 'os-medusa/' + name
    if name == 'lawn-compositor':
        a = exact_source_run(repo, sha, 'validate.yml', {'push'}, [f'validation-evidence-{sha}', f'lawn-session-stage-{sha}'])
        b = exact_source_run(repo, sha, 'vulkan-offscreen.yml', {'push'}, [f'vulkan-offscreen-evidence-{sha}'])
        if not a or not b:
            return None
        c = exact_source_run(repo, sha, 'native-vm.yml', {'workflow_run','workflow_dispatch'}, [f'native-vm-evidence-{sha}'], a['run_id'])
        return {'source': sha, 'validation': a, 'vulkan': b, 'native_vm': {**c, 'validation_run_id': a['run_id']}, 'result': 'success'} if c else None
    kind = name.removeprefix('lawn-')
    a = exact_source_run(repo, sha, 'check.yml', {'push'}, ['lawn-panel-visual-captures'] if kind == 'panel' else [])
    b = exact_source_run(repo, sha, 'native-e2e.yml', {'push'}, [f'native-{kind}-integration-{sha}'])
    if not a or not b:
        return None
    checks = {'source': sha, 'check': a, 'native': b, 'result': 'success'}
    if kind == 'dock':
        ref = exact_source_run(repo, sha, 'reference-render.yml', {'push'}, [f'dock-original-and-native-visual-{sha}'])
        if not ref:
            return None
        checks['visual'] = ref
    return checks


def get_one(pattern, data, label):
    found = re.findall(pattern, data.decode(), re.M)
    require(len(found) == 1 and REV.fullmatch(found[0]), f'Unexpected {label} pin')
    return found[0]


def build_metadata(name, old, source, proof, read=source_file):
    repo = 'os-medusa/' + name
    def own(path): return read(repo, source, path)
    meta = copy.deepcopy(old)
    meta.update(source=source, version=next_version(old['version'], source), build_head=PLACEHOLDER, source_checks=proof)
    if name == 'lawn-compositor':
        meta['toolkit'] = get_one(r'lawn-toolkit\s*=\s*\{[^\n]*rev\s*=\s*"([0-9a-f]{40})"', own('Cargo.toml'), 'Toolkit')
        # Source-only revisions can update all exact source file hashes. A new
        # feature graph / installed layout / fixed payload must still satisfy
        # the existing independently qualified package contract; changes to
        # that contract fail closed instead of being blessed by the builder.
        for key, path in p.compositor_source_files(meta).items():
            meta['compositor'][key] = digest(own(path))
        p.compositor_receipt(meta)
        return meta
    prep = own('scripts/prepare-deps.sh')
    meta['toolkit'] = get_one(r'^toolkit=([0-9a-f]{40})$', prep, 'Toolkit')
    meta['framework'] = get_one(r'^framework=([0-9a-f]{40})$', prep, 'Framework')
    kind = name.removeprefix('lawn-')
    native = meta['native']
    native['gpui_patch_sha256'] = digest(own(f'patches/gpui-fast-linux-0.1.24-{kind}-native.patch'))
    lock = own('Cargo.lock')
    native['cargo_lock_sha256'] = digest(lock)
    import tomllib
    packages = tomllib.loads(lock.decode())['package']
    base = [i for i in packages if i['name'] == 'gpui-base']
    require(not base or (len(base) == 1 and base[0]['version'] == '1.1.0' and base[0].get('checksum') == BASE_SHA),
            'Unqualified gpui-base dependency change')
    # Every non-archive notice comes directly from the exact source input.
    notices = {}
    _, expected, _ = p.native_policy(name)
    for key in expected:
        if key == 'gpui-fast-linux/LICENSE': notices[key] = old['native']['notices'][key]
        elif key.startswith(name + '/'): notices[key] = digest(own(key.split('/',1)[1]))
        elif key.startswith('lawn-toolkit/'):
            notices[key] = digest(read('os-medusa/lawn-toolkit', meta['toolkit'], key.split('/',1)[1]))
        elif key.startswith('lawn-framework/'):
            notices[key] = digest(read('os-medusa/lawn-framework', meta['framework'], key.split('/',1)[1]))
        elif key.startswith('LICENSES/'): notices[key] = digest(own(key))
        elif key == 'artwork/source-manifest.tsv' and kind == 'dock':
            notices[key] = digest(''.join(f'{digest(own(path))}  {path}\n' for path in ('assets/application-missing.svg','assets/launchpad.svg')).encode())
        elif key == 'artwork/README.md' and kind == 'dock': notices[key] = digest(own('assets/README.md'))
        elif key.startswith('artwork/') and kind == 'panel': notices[key] = digest(own('assets/cutefish/' + key.split('/',1)[1]))
        else: raise RuntimeError('Unreviewed notice path: ' + key)
    if base:
        notices[p.GPUI_BASE_NOTICE] = p.GPUI_BASE_NOTICE_SHA
        if kind == 'dock':
            # Dock packages all source-owned LICENSES/*.txt notices as well.
            source_notice = digest(own(p.GPUI_BASE_SOURCE_NOTICE))
            require(source_notice == p.GPUI_BASE_NOTICE_SHA, 'Unqualified gpui-base source notice')
            notices[p.GPUI_BASE_SOURCE_NOTICE] = source_notice
    native['notices'] = notices
    native['artwork_manifest_sha256'] = notices['artwork/source-manifest.tsv']
    p.native_receipts(meta, name)
    return meta


def change_plan(plan, name, new, record):
    result = copy.deepcopy(plan)
    old = result['lawn'][name]
    require(record['previous'] == old and new['source'] != old['source'], 'Plan base mismatch')
    require(new['version'] == next_version(old['version'], new['source']), 'Non-monotonic release')
    prev = re.fullmatch(r'0\.1\.[01]\.r([1-9][0-9]*)\.[0-9a-f]{12}-\d+', old['version'])[1]
    transition = f'{name}-r{prev}'
    require(transition not in result.setdefault('subsequent_upgrades', {}), 'Prior transition cannot be overwritten')
    require(all(p.HEX.fullmatch(v) for k,v in record.items() if k != 'previous'), 'Invalid signed base receipts')
    result['subsequent_upgrades'][transition] = record
    result['lawn'][name] = new
    result['active_upgrade'] = transition
    return result


def emit(component='', changed=False, publish_run='', fixed=False, base=''):
    out = os.environ.get('GITHUB_OUTPUT')
    if out:
        with open(out,'a') as f:
            print(f'component={component}\nchanged={str(changed).lower()}\npublish_run={publish_run}\nfixed={str(fixed).lower()}\nbase_db_sha256={base}', file=f)
    print(f'component={component or "none"} changed={changed} publish_run={publish_run or "none"}')


def workflow_for(name): return COMP_FLOW if name == 'lawn-compositor' else SHELL_FLOW


def pending_action(name, retry):
    # A workflow dispatched by GITHUB_TOKEN may not emit a downstream
    # workflow_run event. Explicitly hand off only its completed exact artifact.
    live = p.github_main()
    approved = p.LAWN[name]['build_head']
    fixed = bool(re.fullmatch(r'[0-9a-f]{40}', approved))
    head = approved if fixed else live
    w = workflow_for(name)
    runs = gh(p.REPO, f'actions/workflows/{w}/runs?branch=main&head_sha={head}&per_page=25')['workflow_runs']
    exact = [r for r in runs if r.get('head_sha') == head and r.get('head_branch') == 'main'
             and r.get('event') in {'push','workflow_dispatch'}
             and r.get('head_repository',{}).get('full_name') == p.REPO
             and r.get('path') == p.LAWN[name]['workflow']]
    if not exact:
        return (not fixed, '', fixed)
    r = max(exact,key=lambda x:x['id'])
    if r.get('status') != 'completed':
        print('Existing package build in progress',r['id']); return (False, '', fixed)
    if r.get('conclusion') == 'success':
        # Independently validate job/upload and digest before handoff; publisher
        # repeats admission against the signed base.
        p.run_info(name, str(r['id']), None if fixed else live)
        return (False, str(r['id']), fixed)
    if not retry or fixed:
        print('Existing build failed; waiting for maintainer retry',r['id'],r.get('conclusion'))
        return (False, '', fixed)
    return (True, '', fixed)


def plan_live(retry=False):
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp); repo=base/'x86_64'
        for file in ('medusium.db','medusium.db.sig'):
            p.fetch('x86_64/'+file, repo/file)
        verifier=p.Verifier(ROOT/'ci/medusium-key.asc')
        try:
            verifier.verify(repo/'medusium.db')
            db_sha=p.sha(repo/'medusium.db')
            db=p.entries(repo/'medusium.db',catalog=p.base_catalog(db_sha))
            require(set(db)==set(p.PACKAGES),'Signed feed must retain all packages')
        finally:
            verifier.close()
        pending=p.upgrading_component(db_sha)
        if pending:
            print('Active signed-base transition already planned:',pending)
            build, run, fixed = pending_action(pending,retry)
            emit(pending if build or run else '', publish_run=run, fixed=fixed, base=db_sha if run else '')
            return
        for name in ORDER:
            old=p.LAWN[name]; src_repo='os-medusa/'+name
            source=main_sha(src_repo)
            if source==old['source']:
                continue
            retired={u['previous']['source'] for t,u in p.upgrades().items() if p.component_for(t)==name}
            if source in retired:
                print('Refuse retired source replay:', name, source); continue
            ancestry=gh(src_repo,f'compare/{old["source"]}...{source}?per_page=1')
            if ancestry.get('status')!='ahead' or ancestry.get('behind_by')!=0:
                print('Unqualified non-fast-forward main:',name);continue
            proof=source_checks(name,source)
            if proof is None:
                print('Latest main is not qualified yet:',name,source);continue
            new=build_metadata(name,old,source,proof)
            # Full existing base validator checks historical signatures, receipts,
            # and unchanged Bundle bytes before trusting retirement metadata.
            for file in ('revision','medusium-key.asc','install.sh'):
                p.fetch(file,base/file)
            for file in ('medusium.files','medusium.files.sig','bundle-source.txt','build-packages.txt','SHA256SUMS'):
                p.fetch('x86_64/'+file,repo/file)
            p.verify_base(base,db_sha,lambda f:p.fetch('x86_64/'+f,repo/f))
            archive=repo/p.filename(name)
            record={'previous':old,'base_db_sha256':db_sha,'base_files_sha256':p.sha(repo/'medusium.files'),
                    'base_provenance_sha256':p.sha(repo/'lawn-provenance.json'),
                    'base_provenance_signature_sha256':p.sha(repo/'lawn-provenance.json.sig'),
                    'archive_sha256':p.sha(archive),'archive_signature_sha256':p.sha(Path(str(archive)+'.sig'))}
            result=change_plan(p.PLAN,name,new,record)
            require(main_sha(src_repo)==source,'Source main advanced while resolving')
            if name=='lawn-compositor':
                (ROOT/'packaging/lawn-compositor/source-revision').write_text(source+'\n')
                config={'source':source,'validation_run_id':proof['validation']['run_id'],
                        'vulkan_run_id':proof['vulkan']['run_id'],'native_vm_run_id':proof['native_vm']['run_id']}
                (ROOT/'packaging/lawn-compositor/source-qualification.json').write_text(json.dumps(config,indent=2)+'\n')
            PLAN_PATH.write_text(json.dumps(result,indent=2)+'\n')
            emit(name,True)
            return
        emit()


def verify_source(name):
    meta=p.LAWN[name]
    if 'source_checks' not in meta:
        print('Historical reviewed plan; no new dynamic source evidence')
        return
    proof=meta['source_checks']; source=meta['source']; repo='os-medusa/'+name
    require(proof.get('source')==source and proof.get('result')=='success', 'Wrong source qualification identity')
    if name=='lawn-compositor':
        specs={'validation': ('validate.yml', {'push'}, [f'validation-evidence-{source}', f'lawn-session-stage-{source}'], None),
               'vulkan': ('vulkan-offscreen.yml', {'push'}, [f'vulkan-offscreen-evidence-{source}'], None),
               'native_vm': ('native-vm.yml', {'workflow_run','workflow_dispatch'}, [f'native-vm-evidence-{source}'], proof['validation']['run_id'])}
    else:
        kind=name.removeprefix('lawn-')
        specs={'check': ('check.yml', {'push'}, ['lawn-panel-visual-captures'] if kind=='panel' else [],None),
               'native': ('native-e2e.yml', {'push'}, [f'native-{kind}-integration-{source}'],None)}
        if kind=='dock': specs['visual']=('reference-render.yml', {'push'}, [f'dock-original-and-native-visual-{source}'],None)
    require(set(proof)==set(specs)|{'source','result'}, 'Incomplete/unexpected source qualifications')
    for key,(workflow,events,exact_names,origin) in specs.items():
        expected=proof[key];rid=expected['run_id']
        require(type(rid) is int and rid>0,'Invalid pinned run ID')
        run=gh(repo,f'actions/runs/{rid}')
        found=inspect_source_run(repo, source, workflow, events, run, exact_names, origin)
        if origin is not None and found is not None: found={**found,'validation_run_id':origin}
        require(found==expected,'Exact qualified source proof changed or expired: '+key)
    print('SOURCE_QUALIFICATION '+json.dumps(proof,sort_keys=True))


if __name__=='__main__':
    a=argparse.ArgumentParser();a.add_argument('mode',choices=['plan','verify-source']);a.add_argument('--component',choices=ORDER);a.add_argument('--retry',action='store_true');args=a.parse_args()
    if args.mode=='plan': plan_live(args.retry)
    else: verify_source(args.component)
