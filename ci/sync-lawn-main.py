#!/usr/bin/env python3
"""Select one exact main snapshot and advance the existing serialized signing plan.

The unsigned planner never reads a signing secret. It checks the live signed
base and exact source main ancestry, without waiting for test CI. It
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
import tomllib
import time
import urllib.parse

import promote as p
import lawn_optional_app as optional_apps
import lawn_calculator as calculator

ROOT = Path(__file__).resolve().parent.parent
PLAN_PATH = ROOT / 'ci/promotion-plan.json'
PLACEHOLDER = 'MEDUSIUM_APPROVED_BUILD_HEAD_REQUIRED'
REV = re.compile(r'[0-9a-f]{40}')
BASE_SHA = '3de2f30a2c48143ede7656e7aab45684e39734f2f9eb087f4df2c71ac520c594'
ORDER = ('lawn-settings', 'lawn-compositor', *optional_apps.NAMES, calculator.NAME)
SHELL_FLOW = 'build-lawn-shell-preview.yml'
COMP_FLOW = 'build-lawn-preview.yml'


def source_repo(name):
    return calculator.REPO if name==calculator.NAME else 'os-medusa/'+name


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


def source_has_lock(repo, source):
    """Check the exact commit tree, never conflate API errors with absent lock."""
    require(REV.fullmatch(source), 'Invalid source commit')
    tree = gh(repo, 'git/commits/' + source)['tree']['sha']
    require(REV.fullmatch(tree), 'Malformed source tree identity')
    result = gh(repo, 'git/trees/' + tree)
    require(result.get('sha') == tree and result.get('truncated') is False, 'Incomplete source tree')
    matches = [item for item in result['tree'] if item['path'] == 'Cargo.lock']
    require(len(matches) <= 1, 'Ambiguous Cargo.lock source entry')
    if not matches:
        return False
    entry = matches[0]
    require(entry['type'] == 'blob' and entry['mode'] in ('100644','100755'), 'Invalid Cargo.lock source entry')
    return True


def next_version(old, source):
    m = re.fullmatch(r'(0\.1\.[01]|1\.0\.0)\.r([1-9][0-9]*)\.[0-9a-f]{12}-[1-9][0-9]*', old)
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
    if repo=='os-medusa/lawn-settings':
        if len(jobs)!=1 or jobs[0].get('name')!='native': return None
        completed={step['name'] for step in jobs[0].get('steps',[]) if step.get('conclusion')=='success'}
        if not {'Resolve and verify dependency lock','Check exact locked source','Pure tests','Build native executable','Verify CLI and native package staging'} <= completed: return None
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
    repo = source_repo(name)
    if name == 'lawn-compositor':
        a = exact_source_run(repo, sha, 'validate.yml', {'push'}, [f'validation-evidence-{sha}', f'lawn-session-stage-{sha}'])
        b = exact_source_run(repo, sha, 'vulkan-offscreen.yml', {'push'}, [f'vulkan-offscreen-evidence-{sha}'])
        if not a or not b:
            return None
        c = exact_source_run(repo, sha, 'native-vm.yml', {'workflow_run','workflow_dispatch'}, [f'native-vm-evidence-{sha}'], a['run_id'])
        return {'source': sha, 'validation': a, 'vulkan': b, 'native_vm': {**c, 'validation_run_id': a['run_id']}, 'result': 'success'} if c else None
    if name == 'lawn-settings':
        proof = exact_source_run(repo, sha, 'ci.yml', {'push','workflow_dispatch'})
        return {'source':sha,'native':proof,'result':'success'} if proof else None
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


TOOLKIT_REPO = 'os-medusa/lawn-toolkit'


def require_ancestor(repo, ancestor, descendant, label):
    """A selected snapshot must remain on the source branch, never replay a fork."""
    require(isinstance(ancestor,str) and REV.fullmatch(ancestor)
            and isinstance(descendant,str) and REV.fullmatch(descendant), f'Invalid {label} revision')
    if ancestor != descendant:
        relation = gh(repo,f'compare/{ancestor}...{descendant}?per_page=1')
        require(relation.get('status') == 'ahead' and relation.get('behind_by') == 0,
                f'{label} is not a fast-forward')


def prepared_dependency(prep, marker, legacy_pin, repo, label, selected=None):
    """Resolver selects a main tip once; planner verifies ancestry, not equality to a moving ref."""
    markers=re.findall(r'^'+marker+r'=(.*)$',prep.decode(),re.M)
    if markers:
        require(markers==['refs/heads/main'],f'Unexpected {label} source branch')
        head=main_sha(repo)
        if selected is not None:
            require_ancestor(repo,selected,head,label)
            return selected
        return head
    pin=get_one(legacy_pin,prep,label)
    if selected is not None:
        require(selected==pin,f'{label} selected commit differs from source pin')
    return pin


def toolkit_from_prepare(prep, legacy_pin, selected=None):
    return prepared_dependency(prep,'toolkit_ref',legacy_pin,TOOLKIT_REPO,'Toolkit',selected)


FRAMEWORK_REPO = 'os-medusa/lawn-framework'


def framework_from_prepare(prep,selected=None):
    return prepared_dependency(prep,'framework_ref',r'^framework=([0-9a-f]{40})$',FRAMEWORK_REPO,'Framework',selected)


def git_dependency_revision(dep, packages, name, repo):
    """Support explicit main plus Cargo.lock, and historical rev pins.

    A branch declaration alone is not a build receipt. The exact immutable
    Cargo source must agree with the manifest and be reachable from main.
    """
    url = dep.get('git')
    allowed = {f'https://github.com/{repo}', f'https://github.com/{repo}.git'}
    require(url in allowed, f'Unexpected {name} repository')
    found = [x for x in packages if x['name'] == name]
    require(len(found) == 1, f'Ambiguous {name} lock identity')
    locked = found[0].get('source', '')
    if 'branch' in dep:
        require(dep['branch'] == 'main' and 'rev' not in dep and 'tag' not in dep,
                f'Unexpected {name} branch')
        match = re.fullmatch(r'git\+' + re.escape(url) + r'\?branch=main#([0-9a-f]{40})', locked)
        require(match is not None, f'{name} branch/lock mismatch')
        sha = match[1]
        head = main_sha(repo)
        if sha != head:
            relation = gh(repo, f'compare/{sha}...{head}?per_page=1')
            require(relation.get('status') == 'ahead' and relation.get('behind_by') == 0,
                    f'{name} locked commit is not on main')
    else:
        sha = dep.get('rev', '')
        require(REV.fullmatch(sha) and 'tag' not in dep and locked == f'git+{url}?rev={sha}#{sha}',
                f'{name} revision/lock mismatch')
    # Workspace packages from the same repository must share a source identity.
    for item in packages:
        source = item.get('source', '')
        if any(source.startswith(f'git+{candidate}?') for candidate in allowed):
            require(source == locked, f'Multiple locked revisions of {repo}')
    return sha


def settings_source_notice(packages,own):
    # The legal notice remains source-owned after removing the standalone
    # provider dependency. No Launcher repo or runtime identity is inferred.
    require(not any(row['name']=='lawn-launcher-selection' for row in packages),
            'Canonical Settings lock still contains retired Launcher selection')
    notice=digest(own(p.LAUNCHER_SELECTION_NOTICE))
    require(notice==p.LAUNCHER_SELECTION_NOTICE_SHA,'Settings retained source notice mismatch')
    return {p.LAUNCHER_SELECTION_NOTICE:notice}

def settings_preferences_dependency(deps,packages=None,framework=None):
    dep=deps.get('lawn-preferences')
    require(isinstance(dep,dict) and dep.get('default-features') is False
            and dep.get('features',[])==[] and dep.get('optional',False) is False
            and dep.get('git') in ('https://github.com/os-medusa/lawn-framework',
                                   'https://github.com/os-medusa/lawn-framework.git'),
            'Settings preferences must remain the read-only Framework dependency')
    if packages is not None:
        require(git_dependency_revision(dep,packages,'lawn-preferences','os-medusa/lawn-framework')==framework,
                'Settings preferences locked to a different Framework revision')


def settings_metadata(old, source, proof, read=source_file):
    import tomllib
    repo='os-medusa/lawn-settings'
    own=lambda path:read(repo,source,path)
    manifest=tomllib.loads(own('Cargo.toml').decode())
    deps=manifest['dependencies']
    lock=own('Cargo.lock')
    packages=tomllib.loads(lock.decode())['package']
    def one(name):
        found=[x for x in packages if x['name']==name]
        require(len(found)==1,'Invalid Settings dependency identity: '+name)
        return found[0]
    toolkit=git_dependency_revision(deps['lawn-toolkit'],packages,'lawn-toolkit',TOOLKIT_REPO)
    framework=git_dependency_revision(deps['lawn-clients'],packages,'lawn-clients','os-medusa/lawn-framework')
    settings_preferences_dependency(deps,packages,framework)
    for name in ('gpui-fast','gpui-fast-platform','gpui-fast-linux'):
        package=one(name)
        require(package['version']=='0.1.24' and package.get('source')=='registry+https://github.com/rust-lang/crates.io-index' and p.HEX.fullmatch(package.get('checksum','')), 'Unqualified Settings GPUI identity')
    notices={'LICENSE':digest(own('LICENSE')),
             'lawn-toolkit/LICENSE':digest(read('os-medusa/lawn-toolkit',toolkit,'LICENSE')),
             'lawn-framework/LICENSE':digest(read('os-medusa/lawn-framework',framework,'LICENSE')),
             'lawn-framework/LICENSES/Chromium-BSD-3-Clause.txt':digest(read('os-medusa/lawn-framework',framework,'LICENSES/Chromium-BSD-3-Clause.txt'))}
    for c in ('gpui-fast','gpui-fast-platform','gpui-fast-linux'):
        notices[c+'/LICENSE']='5f78a733701db49b73da93addad8cb74f816f3789ef30c3c0e959e943ecd99b4'
    if any(x['name']=='gpui-base' for x in packages):
        b=one('gpui-base')
        require(b['version']=='1.1.0' and b.get('checksum')==BASE_SHA, 'Unqualified Settings gpui-base')
        notices[p.GPUI_BASE_NOTICE]=p.GPUI_BASE_NOTICE_SHA
    notices.update(settings_source_notice(packages,own))
    version=next_version(old['version'],source) if old else '0.1.0.r1.'+source[:12]+'-1'
    meta={'version':version,'source':source,'toolkit':toolkit,'framework':framework,
          'workflow':'.github/workflows/'+SHELL_FLOW,'job':'arch-preview (settings)',
          'build_head':PLACEHOLDER,'artifact':'lawn-settings-preview-x86_64','source_checks':proof,
          'native':{'cargo_lock_sha256':digest(lock),'desktop_sha256':digest(own('ru.medusium.lawn.Settings.desktop')),'notices':notices}}
    p.native_receipts(meta,'lawn-settings')
    return meta


def settings_preview():
    # Qualification branch only: write a local build plan without touching refs.
    source=main_sha('os-medusa/lawn-settings')
    proof=source_checks('lawn-settings',source)
    require(proof is not None,'Settings source main has not passed native CI')
    local=copy.deepcopy(p.PLAN)
    local['lawn']['lawn-settings']=settings_metadata(local['lawn'].get('lawn-settings'),source,proof)
    PLAN_PATH.write_text(json.dumps(local,indent=2)+'\n')


def compositor_snapshot_payload(meta):
    # Read the pinned source tree as data; never execute its scripts in prepare.
    # Derive the package's fixed bytes and layout from the same source as the
    # Arch recipe, not from an earlier release or its test artifacts.
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        subprocess.run(['git', 'init', '-q', str(root)], check=True)
        def git(*args):
            return subprocess.check_output(['git', '-C', str(root), *args], text=True).strip()
        git('fetch', '--quiet', '--depth=1', 'https://github.com/os-medusa/lawn-compositor.git', meta['source'])
        git('checkout', '--quiet', '--detach', 'FETCH_HEAD')
        require(git('rev-parse', 'HEAD') == meta['source'], 'Incorrect compositor source checkout')
        hashes, directories, links = {}, set(), {}
        share = 'usr/share/lawn-compositor/'
        license_dir = 'usr/share/licenses/lawn-compositor/'
        def fixed(target, origin):
            require(origin.is_file() and not origin.is_symlink(), 'Missing pinned package file: '+str(origin))
            hashes[target] = digest(origin.read_bytes())
        fixed('etc/pam.d/lawn-auth', root/'data/cutefish-auth-fedora')
        fixed('usr/share/wayland-sessions/lawn.desktop', root/'packaging/lawn.desktop')
        if p.compositor_vulkan(meta):
            fixed(p.COMPOSITOR_VULKAN_DESKTOP, root/'packaging/lawn-vulkan.desktop')
        elif p.compositor_gles_only(meta):
            require(not (root/'packaging/lawn-vulkan.desktop').exists(), 'Obsolete Vulkan session in main')
        for name in ('reference-assets.tsv', 'install-manifest.tsv'):
            fixed(share+name, root/'packaging'/name)
        shell = root/'data/shell'
        directories.add(share+'shell')
        for entry in shell.rglob('*'):
            target = share+'shell/'+entry.relative_to(shell).as_posix()
            if entry.is_symlink():
                links[target] = os.readlink(entry)
            elif entry.is_dir():
                directories.add(target)
            else:
                fixed(target, entry)
        for entry in sorted(root.glob('LICENSE*')):
            if entry.is_file(): fixed(license_dir+entry.name, entry)
        p.verify_compositor_gpl_notices(hashes, meta)
        if p.compositor_license_profile(meta) == p.COMPOSITOR_GPL_PROFILE:
            for removed in ('src/input/pointer_acceleration.rs', 'tests/fixtures/pointer_acceleration_cpp.tsv',
                            'tests/fixtures/pointer_acceleration_oracle.cpp'):
                require(not (root / removed).exists(), 'Obsolete APSL-derived source in GPL profile')

        for entry in sorted((root/'protocols').glob('*.xml')):
            fixed(license_dir+entry.name, entry)
        fixed(license_dir+'xwayland-shell-v1.xml', root/'packaging/xwayland-shell-v1.xml')
        if p.compositor_vulkan(meta):
            for _, (filename, checksum) in p.COMPOSITOR_VULKAN_NOTICES.items():
                hashes[license_dir+filename] = checksum
        links.update({k:v for k,v in p.compositor_links(meta).items() if not k.startswith(share+'shell/')})
        require(links == p.compositor_links(meta), 'Unexpected compositor symlink layout')
        files = set(hashes) | p.COMPOSITOR_META | p.compositor_elfs(meta) | p.COMPOSITOR_CATALOGS | set(p.COMPOSITOR_DESKTOPS) | {p.COMPOSITOR_FILE_SUMS}
        for name in files | set(links) | directories:
            directories.update(str(parent) for parent in Path(name).parents if str(parent) != '.')
        rows = [f'{name}\td\t0755\t\n' for name in directories]
        rows += [f'{name}\tf\t{"0755" if name in p.compositor_elfs(meta) else "0644"}\t\n' for name in files]
        rows += [f'{name}\tl\t0777\t{target}\n' for name,target in links.items()]
        meta['compositor']['layout_sha256'] = p.compositor_layout_digest(rows)
        meta['compositor']['fixed_payload_sha256'] = p.compositor_static_digest(hashes, meta)


def compositor_package_name(recipe):
    text=recipe.decode()
    names = re.findall(r'^pkgname=(.*)$', text, re.M)
    if names==["('compositor')"]:
        require(re.findall(r'^pkgbase=(.*)$',text,re.M)==['compositor'],
                'Unsupported canonical compositor package base')
        return 'compositor'
    require(len(names) == 1 and names[0] in ('lawn-compositor', 'compositor'),
            'Unsupported compositor package name')
    return names[0]


def canonical_compositor_source(manifest,recipe):
    text=recipe.decode()
    require('unified-shell-candidate' not in manifest.get('features',{})
            and compositor_package_name(recipe)=='compositor'
            and re.findall(r'^pkgname=(.*)$',text,re.M)==["('compositor')"]
            and text.count('package_compositor() {\n')==1
            and text.count("  depends+=('lawn-shell')\n")==1
            and text.index("  depends+=('lawn-shell')\n") > text.index('package_compositor() {\n'),
            'Canonical compositor source and required Shell package contract missing')


SHELL_WIRE = frozenset({
    'src/fast/lawn_display_instance/lawn-display-instance-v1.xml',
    *('src/fast/lawn_shell_host/'+name for name in (
        'cutefish-global-menu-v1.xml','cutefish-panel-appearance-v1.xml',
        'lawn-dock-preview-v1.xml','lawn-shell-geometry-observer-v1.xml',
        'lawn-shell-role-v1.xml','lawn-status-host-v1.xml','lawn-toplevel-task-v1.xml'))})


# The reviewed 25-input profile modifies exactly these three existing XML
# files. Bind the result to the independently applied exact source hashes.
PANEL_V2_WIRE_PATCH = 'patches/gpui-fast-linux-0.1.24-panel-optional-readers.patch'
PANEL_V2_WIRE_DIGESTS = {
    'src/fast/lawn_shell_host/cutefish-global-menu-v1.xml': 'c206434d9f46177e4d12f97350e92ff9743e1ca66c4e5d5f55211f43ff8ee625',
    'src/fast/lawn_shell_host/cutefish-panel-appearance-v1.xml': 'ca769f5d77f8aa690beb55ce24c4316ef482957f2be2bc6bf7446c2cfa7b834e',
    'src/fast/lawn_shell_host/lawn-shell-role-v1.xml': 'd0f20c77d08046e144d43f1d76c3dc017f6036c3144314a8b4c28dc1331e5578',
}


EDGE_WIRE_PATCH = 'patches/gpui-fast-linux-0.1.24-edge-placement.patch'
EDGE_WIRE_DIGESTS = {
    'src/fast/lawn_shell_host/lawn-shell-role-v1.xml': '2879f405d2435702e6590832e9648d707a4ad833259dcddf728661db225b879f',
}
TRANSIENT_WIRE = 'src/fast/lawn_shell_host/lawn-shell-transient-v1.xml'
TRANSIENT_WIRE_SHA = 'f853df451754881c50af867061f76e743d1f60e8bb9d90a72ca0946ac9561ac3'


def replay_panel_v2_wire(xml, patch):
    replay_exact_wire(xml, patch, PANEL_V2_WIRE_DIGESTS)


def replay_exact_wire(xml, patch, expected):
    # No general patch execution, offsets or fuzzy matching. Called only for
    # the already hash-verified Linux delta of the exact reviewed profile.
    lines=patch.splitlines(keepends=True)
    starts=[i for i,line in enumerate(lines[:-1])
            if line.startswith(b'--- ') and lines[i+1].startswith(b'+++ ')]
    seen=set()
    for start,end in zip(starts,starts[1:]+[len(lines)]):
        previous,current=lines[start:start+2]
        if not (previous.rstrip().endswith(b'.xml') or current.rstrip().endswith(b'.xml')):
            continue
        require(previous.startswith(b'--- a/') and current.startswith(b'+++ b/')
                and previous[6:]==current[6:], 'Unexpected reviewed XML path')
        name=current[6:].rstrip(b'\n').decode('ascii')
        require(name in expected and name in xml and name not in seen,
                'Unexpected reviewed wire contract')
        original=xml[name].splitlines(keepends=True)
        result=[]; at=0; i=start+2
        require(i<end,'Missing reviewed XML hunk')
        while i<end:
            header=re.fullmatch(rb'@@ -([1-9][0-9]*),([1-9][0-9]*) \+([1-9][0-9]*),([1-9][0-9]*) @@\n',lines[i])
            require(header is not None,'Invalid reviewed XML hunk')
            old_start,old_count,new_start,new_count=map(int,header.groups())
            offset=old_start-1
            require(at<=offset<=len(original),'Invalid reviewed XML offset')
            result.extend(original[at:offset]);at=offset
            require(len(result)==new_start-1,'Invalid reviewed XML output offset')
            consumed=emitted=0;i+=1
            while consumed<old_count or emitted<new_count:
                require(i<end and lines[i][:1] in (b' ',b'-',b'+'), 'Incomplete reviewed XML hunk')
                line=lines[i];i+=1
                if line[:1] in (b' ',b'-'):
                    require(at<len(original) and original[at]==line[1:], 'Different reviewed XML context')
                    at+=1;consumed+=1
                if line[:1] in (b' ',b'+'):
                    result.append(line[1:]);emitted+=1
                require(consumed<=old_count and emitted<=new_count,'Invalid reviewed XML hunk length')
        result.extend(original[at:]);data=b''.join(result)
        require(digest(data)==expected[name],'Different reviewed XML result')
        xml[name]=data;seen.add(name)
    require(seen==set(expected),'Incomplete reviewed wire contract')


def shell_wire_xml(shell,read=source_file):
    optional_apps.validate('lawn-shell',shell)
    # Only exact existing reviewed overlay inputs; no general protocol waiver.
    expected=shell['native']['overlay_files']
    xml={};panel_v2=None;edge=None
    transient=shell['toolkit']==optional_apps.TRANSIENT_TOOLKIT
    expected_wire=SHELL_WIRE|{TRANSIENT_WIRE} if transient else SHELL_WIRE
    versioned_panel=shell['toolkit'] in (optional_apps.PANEL_V2_TOOLKIT, optional_apps.NATIVE_ROOT_TOOLKIT, optional_apps.TRANSIENT_TOOLKIT)
    for path,sha in expected.items():
        data=read(TOOLKIT_REPO,shell['toolkit'],path)
        require(digest(data)==sha,'Different exact Shell overlay input')
        if versioned_panel and path==PANEL_V2_WIRE_PATCH:
            panel_v2=data
            continue
        if transient and path==EDGE_WIRE_PATCH:
            edge=data
            continue
        if not path.endswith('.patch'):continue
        lines=data.splitlines(keepends=True)
        for i,line in enumerate(lines):
            if not line.startswith((b'--- ',b'+++ ')) or not line.rstrip().endswith(b'.xml'):
                continue
            require(line.startswith(b'+++ b/') and i>0 and lines[i-1]==b'--- /dev/null\n',
                    'Shell protocol XML requires reviewed compatible source')
            name=line[len(b'+++ b/'):].rstrip(b'\n').decode('ascii')
            require(name in expected_wire and name not in xml,'Unexpected Shell wire contract')
            header=re.fullmatch(rb'@@ -0,0 \+1,(\d+) @@\n',lines[i+1])
            require(header is not None,'Incomplete Shell wire source')
            count=int(header[1]);contents=lines[i+2:i+2+count]
            require(len(contents)==count and all(x.startswith(b'+') for x in contents),'Incomplete Shell wire source')
            xml[name]=b''.join(x[1:] for x in contents)
    require(set(xml)==expected_wire,'Incomplete Shell wire contract')
    if versioned_panel:
        require(panel_v2 is not None,'Missing reviewed Panel v2 wire patch')
        replay_panel_v2_wire(xml,panel_v2)
    if transient:
        require(edge is not None, 'Missing reviewed edge wire patch')
        replay_exact_wire(xml,edge,EDGE_WIRE_DIGESTS)
        require(digest(xml[TRANSIENT_WIRE])==TRANSIENT_WIRE_SHA,
                'Different reviewed transient wire result')
    return xml


def require_desktop_sources(lawn,read=source_file):
    comp=lawn['lawn-compositor'];shell=lawn['lawn-shell'];settings=lawn['lawn-settings']
    comp_repo=source_repo('lawn-compositor')
    canonical_compositor_source(tomllib.loads(read(comp_repo,comp['source'],'Cargo.toml').decode()),
                                read(comp_repo,comp['source'],'packaging/arch/PKGBUILD'))
    settings_manifest=tomllib.loads(read(source_repo('lawn-settings'),settings['source'],'Cargo.toml').decode())
    require('lawn-launcher-selection' not in settings_manifest.get('dependencies',{}),
            'Canonical Settings cannot depend on retired Launcher')
    settings_preferences_dependency(settings_manifest.get('dependencies',{}))
    require(not any('lawn-preferences/' in item or 'lawn-preferences?/' in item
                    for values in settings_manifest.get('features',{}).values() for item in values),
            'Settings may not enable additional preferences features')
    require(settings['native']['notices'].get(p.LAUNCHER_SELECTION_NOTICE)==p.LAUNCHER_SELECTION_NOTICE_SHA
            and digest(read(source_repo('lawn-settings'),settings['source'],p.LAUNCHER_SELECTION_NOTICE))
                ==p.LAUNCHER_SELECTION_NOTICE_SHA,
            'Canonical Settings retained source notice mismatch')
    for name,data in shell_wire_xml(shell,read).items():
        require(read(comp_repo,comp['source'],'protocols/'+Path(name).name)==data,
                'Different exact compositor/Shell wire contract: '+name)


def optional_app_metadata(name, old, source, proof, read=source_file):
    repo=source_repo(name)
    own=lambda path:read(repo,source,path)
    manifest=tomllib.loads(own('Cargo.toml').decode())
    require(manifest['package']['name']==name and manifest['package']['license']=='GPL-3.0-only',
            'Unexpected optional Lawn package identity')
    data=own('Cargo.lock')
    rows=optional_apps.lock_rows(data)
    toolkit=git_dependency_revision(manifest['dependencies']['lawn-toolkit'],rows,'lawn-toolkit',TOOLKIT_REPO)
    optional_apps.check_canonical_lock(data,toolkit)
    notices={path:digest(own(path)) for path in optional_apps.source_notices(name)}
    notices['lawn-toolkit/LICENSE']=digest(read(TOOLKIT_REPO,toolkit,'LICENSE'))
    notices.update({f'{c}/LICENSE':optional_apps.GPUI_LICENSE_SHA for c in (*optional_apps.OVERLAY,'gpui-fast-platform')})
    notices['gpui-base/LICENSE-APACHE']=optional_apps.BASE_LICENSE_SHA
    native={'cargo_lock_sha256':digest(data),'notices':notices,'features':optional_apps.FEATURES[name]}
    if name=='lawn-shell':
        native['overlay_files']={path:digest(read(TOOLKIT_REPO,toolkit,path)) for path in sorted(optional_apps.overlay_paths(toolkit))}
    else:
        native['po_sha256']=digest(own('po/ru.po'))
    version=next_version(old['version'],source) if old else '0.1.0.r1.'+source[:12]+'-1'
    meta={'source':source,'version':version,'toolkit':toolkit,'source_checks':proof,
          'license_profile':'GPL-3.0-only','native':native}
    optional_apps.validate(name,meta)
    return meta


def calculator_metadata(old,source,proof,read=source_file,resolved_refs=None):
    own=lambda path:read(calculator.REPO,source,path)
    manifest=tomllib.loads(own('Cargo.toml').decode())
    require(manifest['package']['name']==calculator.NAME and manifest['package']['version']=='1.0.0'
            and manifest['package']['license']=='BSD-3-Clause','Unexpected Calculator source identity')
    prep=own('scripts/prepare-native-deps.sh')
    selected=resolved_refs['toolkit'] if resolved_refs is not None else None
    if resolved_refs is not None:
        require(isinstance(selected,str) and REV.fullmatch(selected) and resolved_refs['framework'] is None,
                'Invalid Calculator prepared Toolkit receipt')
    toolkit=toolkit_from_prepare(prep,r'^toolkit_commit=([0-9a-f]{40})$',selected)
    lock=own('Cargo.lock')
    calculator.validate_lock(lock)
    desktop=calculator.desktop_bytes(own(calculator.DESKTOP),{locale:own('po/'+locale+'.po') for locale in calculator.LOCALES})
    notices={'LICENSE':digest(own('LICENSE')),'lawn-toolkit/LICENSE':digest(read(TOOLKIT_REPO,toolkit,'LICENSE'))}
    notices.update({n+'/LICENSE':calculator.LICENSE_SHA for n in (*calculator.GPUI_ARCHIVES,'gpui-fast-linux')})
    meta={'source':source,'version':next_version(old['version'],source) if old else '1.0.0.r1.'+source[:12]+'-1',
          'toolkit':toolkit,'source_checks':proof,'license_profile':'BSD-3-Clause',
          'native':{'cargo_lock_sha256':digest(lock),'desktop_sha256':digest(desktop),
                    'patch_sha256':digest(own(calculator.PATCH)),'gpui_archive_sha256':calculator.LINUX_SHA,
                    'notices':notices}}
    calculator.validate(meta)
    return meta


def build_metadata(name, old, source, proof, read=source_file, resolved_refs=None):
    require(name in ORDER,'Retired or unknown source package cannot be planned')
    if name==calculator.NAME: return calculator_metadata(old,source,proof,read,resolved_refs)
    if name in optional_apps.NAMES: return optional_app_metadata(name,old,source,proof,read)
    if name=='lawn-settings': return settings_metadata(old,source,proof,read)
    repo = source_repo(name)
    def own(path): return read(repo, source, path)
    meta = copy.deepcopy(old)
    meta.update(source=source, version=next_version(old['version'], source), build_head=PLACEHOLDER, source_checks=proof)
    if name == 'lawn-compositor':
        manifest = tomllib.loads(own('Cargo.toml').decode())
        recipe=own('packaging/arch/PKGBUILD')
        canonical_compositor_source(manifest,recipe)
        actual = compositor_package_name(recipe)
        require(p.actual_package_name(name, old) != 'compositor' or actual == 'compositor',
                'Refusing compositor package name reversal')
        meta.pop('package_name', None)
        if actual == 'compositor':
            meta['package_name'] = actual
        license_id = manifest['package']['license']
        if 'vulkan' not in manifest.get('features', {}):
            require('ash' not in manifest.get('dependencies', {}), 'GLES-only main still has direct Vulkan dependency')
            require(p.build_only(meta), 'GLES-only transition requires package-only policy')
            meta['compositor'] = {'profile': p.COMPOSITOR_GLES_PROFILE}
        else:
            require(not p.compositor_gles_only(old), 'Restoring Vulkan to main requires explicit policy change')
        require(license_id in ('BSD-3-Clause', p.COMPOSITOR_GPL_PROFILE), 'Unsupported compositor license')
        if license_id == p.COMPOSITOR_GPL_PROFILE:
            meta['license_profile'] = license_id
        else:
            require(p.compositor_license_profile(old) != p.COMPOSITOR_GPL_PROFILE,
                    'Compositor license downgrade requires explicit policy change')
            meta.pop('license_profile', None)
        lock = tomllib.loads(own('Cargo.lock').decode())['package']
        meta['toolkit'] = git_dependency_revision(manifest['dependencies']['lawn-toolkit'],lock,'lawn-toolkit',TOOLKIT_REPO)
        # Source-only revisions can update all exact source file hashes. A new
        # feature graph / installed layout / fixed payload must still satisfy
        # the existing independently qualified package contract; changes to
        # that contract fail closed instead of being blessed by the builder.
        for key, path in p.compositor_source_files(meta).items():
            meta['compositor'][key] = digest(own(path))
        if p.build_only(meta):
            meta['compositor'].pop('feature_graph_sha256', None)
            compositor_snapshot_payload(meta)
        p.compositor_receipt(meta)
        return meta
    raise RuntimeError('Unsupported active package')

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


def pending_action(name, retry, wait=False):
    # A workflow dispatched by GITHUB_TOKEN may not emit a downstream
    # workflow_run event. Explicitly hand off only its completed exact artifact.
    live = p.github_main()
    approved = p.LAWN[name]['build_head']
    fixed = bool(re.fullmatch(r'[0-9a-f]{40}', approved))
    head = approved if fixed else live
    w = workflow_for(name)
    # Fixed artifacts from the former workflows remain available even if
    # their YAML files have been removed from main.
    query = f'actions/runs?branch=main&head_sha={head}&per_page=100' if fixed else f'actions/workflows/{w}/runs?branch=main&head_sha={head}&per_page=25'
    runs = gh(p.REPO,query)['workflow_runs']
    exact = [r for r in runs if r.get('head_sha') == head and r.get('head_branch') == 'main'
             and r.get('event') in {'push','workflow_dispatch'}
             and r.get('head_repository',{}).get('full_name') == p.REPO
             and r.get('path') == p.LAWN[name]['workflow']]
    if not exact:
        return (not fixed, '', fixed)
    r = max(exact,key=lambda x:x['id'])
    if r.get('status') != 'completed' and wait and fixed:
        print('Waiting for already-running reviewed package build:',r['id'],flush=True)
        deadline=time.monotonic()+1500
        while r.get('status')!='completed':
            require(time.monotonic()<deadline, 'Existing package build has not completed; rerun release later')
            time.sleep(10)
            r=gh(p.REPO,f'actions/runs/{r["id"]}')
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


def plan_live(retry=False, single=False):
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp); repo=base/'x86_64'
        for file in ('medusium.db','medusium.db.sig'):
            p.fetch('x86_64/'+file, repo/file)
        verifier=p.Verifier(ROOT/'ci/medusium-key.asc')
        try:
            verifier.verify(repo/'medusium.db')
            db_sha=p.sha(repo/'medusium.db')
            db=p.entries(repo/'medusium.db',catalog=p.base_catalog(db_sha))
            require(set(db)==set(p.base_catalog(db_sha)),'Signed feed must retain all packages')
        finally:
            verifier.close()
        pending=p.upgrading_component(db_sha) or p.adding_component(db_sha)
        if pending:
            print('Active signed-base transition already planned:',pending)
            if single and p.LAWN[pending].get('integrated'):
                emit(pending)
                return
            build, run, fixed = pending_action(pending,retry,wait=single)
            if single and run and not fixed:
                result=copy.deepcopy(p.PLAN)
                result['lawn'][pending]['build_head']=p.github_main()
                PLAN_PATH.write_text(json.dumps(result,indent=2)+'\n')
                emit(pending,True,publish_run=run,fixed=True,base=db_sha)
            elif single and build:
                result=copy.deepcopy(p.PLAN)
                result['lawn'][pending].update(workflow='.github/workflows/build-packages.yml',job='build',integrated=True,build_head=PLACEHOLDER)
                PLAN_PATH.write_text(json.dumps(result,indent=2)+'\n')
                emit(pending,True)
            else:
                emit(pending if build or run else '', publish_run=run, fixed=fixed, base=db_sha if run else '')
            return
        for name in ORDER:
            old=p.LAWN.get(name); src_repo=source_repo(name)
            source=main_sha(src_repo)
            if old and source==old['source']:
                continue
            retired={u['previous']['source'] for t,u in p.upgrades().items() if p.component_for(t)==name}
            if source in retired:
                print('Refuse retired source replay:', name, source); continue
            if old:
                ancestry=gh(src_repo,f'compare/{old["source"]}...{source}?per_page=1')
                if ancestry.get('status')!='ahead' or ancestry.get('behind_by')!=0:
                    print('Unqualified non-fast-forward main:',name);continue
            # Package builds are independent of source test workflows. Record
            # the exact chosen main commit and never claim tests passed.
            proof={'source':source,'result':'not-run','policy':'build-only'}
            new=build_metadata(name,old,source,proof)
            if single:
                new.update(workflow='.github/workflows/build-packages.yml',job='build',integrated=True)
            # Full existing base validator checks historical signatures, receipts,
            # and unchanged Bundle bytes before trusting retirement metadata.
            for file in ('revision','medusium-key.asc','install.sh'):
                p.fetch(file,base/file)
            for file in ('medusium.files','medusium.files.sig','bundle-source.txt','build-packages.txt','SHA256SUMS'):
                p.fetch('x86_64/'+file,repo/file)
            p.verify_base(base,db_sha,lambda f:p.fetch('x86_64/'+f,repo/f))
            if old is None:
                key='initial_'+name.removeprefix('lawn-')+'_base'
                require(name in {'lawn-settings','lawn-launcher'} and key not in p.PLAN, 'Unexpected new package')
                result=copy.deepcopy(p.PLAN)
                result['lawn'][name]=new
                result[key]=db_sha
                PLAN_PATH.write_text(json.dumps(result,indent=2)+'\n')
                emit(name,True)
                return
            archive=repo/p.filename(name)
            record={'previous':old,'base_db_sha256':db_sha,'base_files_sha256':p.sha(repo/'medusium.files'),
                    'base_provenance_sha256':p.sha(repo/'lawn-provenance.json'),
                    'base_provenance_signature_sha256':p.sha(repo/'lawn-provenance.json.sig'),
                    'archive_sha256':p.sha(archive),'archive_signature_sha256':p.sha(Path(str(archive)+'.sig'))}
            result=change_plan(p.PLAN,name,new,record)
            if name=='lawn-compositor':
                (ROOT/'packaging/lawn-compositor/source-revision').write_text(source+'\n')
                config=proof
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
    proof=meta['source_checks']; source=meta['source']; repo=source_repo(name)
    if p.build_only(meta):
        require(proof == {'source':source,'result':'not-run','policy':'build-only'}, 'Wrong snapshot identity')
        print('SOURCE_QUALIFICATION '+json.dumps(proof,sort_keys=True))
        return
    require(proof.get('source')==source and proof.get('result')=='success', 'Wrong source qualification identity')
    if name=='lawn-compositor':
        specs={'validation': ('validate.yml', {'push'}, [f'validation-evidence-{source}', f'lawn-session-stage-{source}'], None),
               'vulkan': ('vulkan-offscreen.yml', {'push'}, [f'vulkan-offscreen-evidence-{source}'], None),
               'native_vm': ('native-vm.yml', {'workflow_run','workflow_dispatch'}, [f'native-vm-evidence-{source}'], proof['validation']['run_id'])}
    elif name=='lawn-settings':
        specs={'native':('ci.yml',{'push','workflow_dispatch'},[],None)}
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
    a=argparse.ArgumentParser();a.add_argument('mode',choices=['plan','verify-source','settings-preview']);a.add_argument('--component',choices=ORDER);a.add_argument('--retry',action='store_true');a.add_argument('--single-workflow',action='store_true');args=a.parse_args()
    if args.mode=='plan': plan_live(args.retry,args.single_workflow)
    elif args.mode=='settings-preview': settings_preview()
    else: verify_source(args.component)
