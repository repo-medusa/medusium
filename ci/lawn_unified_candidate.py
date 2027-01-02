"""Exact explicit Unified candidate, separate from Medusium's default policy.

No signing, publication, install, runtime selection or automatic replacement.
The candidate version is derived only from the exact genuine ordinary planner
seed under the separately approved .unified rule. A source-only plan cannot
stand in for compiled package artifacts; ordinary promote/batch callers remain unchanged.
"""
import copy
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
import shutil
import tomllib

import lawn_optional_app as optional
import promote as p

NAME = 'compositor-unified-candidate'
SOURCE = 'eb53d7bc2a4e76c5482965dd4c38c2255a606d81'
TREE = '7f0715b8a4e500ce3c9df90ff2ae74e36074dca5'
MEDUSIUM = '8819202fd0d576d2ecf6fe32770befff93137214'
FEATURE = 'unified-shell-candidate'
QUALIFIED_FEATURE = 'compositor/' + FEATURE
SHELL_SOURCE = 'f374f4606f71a4c6d23b25f9050f441cec5ecec1'
SHELL_TOOLKIT = 'c2bbd4e4a7da8d2155a5079f91cf69039bb40852'
SHELL_VERSION = '0.1.0.r6.f374f4606f71-1'  # actual existing Shell planner output
SHELL_RECEIPT = '073ddc065ee230410a8b01da60c9d318b385edaf5b3a73509c6aadc19dcb3a84'
SHELL_META_SHA = '4535636287d6c67e1312b0f41520d77ae47f6735ecffc838be8cda2a2147fbb6'
SHELL_LOCK = '6123564e098d378d6e45668427f3d085cd5b321daef4e12e2f043c9e15ce168f'
SHELL_OVERLAY = '449497cbca8cb8ec22f553b151a0d27e8df5d3fe1ccd0a37abe3a24a129b40b4'
STATIC_TREE = '550b36ced1275d96c473e7410e7bddc3550f58bfc526d0583deea68d59ea2c79'
MANIFEST = '0667ff47b4fa427d0bb393b4e35e086b9a92d0d272c0725769071a59f03b9937'
DEFAULT_GRAPH = '7aa96fd508b9457e13cd9238fdd5a4bc7002fe28aa1dcb83a3493043f4c8d489'
FEATURE_GRAPH = '5ad0b422e040bf21b3d689a7b064cb806b39759e635f2ca70d2e060d658c6c91'
ORDINARY_ELF = '0ec16ccc062959bb3491e5e01d62709787a4bc02506a6825fee2c57e14bbe382'
PAM_SHA = '227a1f8d2284d19399907867c62c091dad9a86cb0a144abe71502af7e9f967f6'
BUILD_ENV_SHA = 'f025f8794b0e1b95a7edfaa9276cde0a6ea2a9e57705614d28ffa372442e9032'
FIXED_COMPOSITOR = (b'/usr/share/lawn-compositor/shell', b'/usr/share/lawn-compositor/locale',
                    b'/usr/libexec/lawn-compositor/cutefish-auth-helper', b'lawn-auth')
FIXED_HELPER = (b'lawn-auth',)
CONFLICTS = frozenset({'compositor','lawn-compositor'})
SHELL_DEP = 'lawn-shell='+SHELL_VERSION
BUILD_SCOPE = 'linux-x86_64-source-only'
HEX = re.compile(r'[0-9a-f]{64}')
DEFAULT_SEED = '0.1.1.r28.eb53d7bc2a4e-1'
DEFAULT_RECEIPT = '44f31ba86cb4347da6ed9d264d766c8cb53a7e6ea2af48001f51db93d946cdad'
VERSION = re.compile(r'0\.1\.1\.r[1-9][0-9]*\.'+SOURCE[:12]+r'\.unified-[1-9][0-9]*')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def git(repo,*args):
    return subprocess.check_output(['git','-C',str(repo),*args])


def blob(repo,source,path):
    return git(repo,'show',source+':'+path)


def validate_payload(meta):
    # Exact independent genuine ordinary planner receipt, not the moving
    # signed default plan. Only the canonical installed source layout is reused.
    p.require(set(meta)=={'source','toolkit','package_name','license_profile','source_checks','compositor'}
              and meta['source']==SOURCE and meta['package_name']=='compositor'
              and meta['source_checks']=={'source':SOURCE,'result':'not-run','policy':'build-only'}
              and digest(p.compositor_receipt(meta).encode())==DEFAULT_RECEIPT,
              'Different candidate payload source receipt')



def check_feature_graph(default,candidate):
    def index(rows):
        result={r['id']:r for r in rows}
        p.require(len(result)==len(rows),'Duplicate Cargo metadata node')
        return result
    base,feature=index(default['resolve']['nodes']),index(candidate['resolve']['nodes'])
    packages=index(default['packages'])
    p.require(packages==index(candidate['packages']) and base.keys()==feature.keys()
              and len(base)==268,'Unexpected candidate Cargo graph')
    local=[id_ for id_,r in packages.items() if r['name']=='compositor' and r['source'] is None]
    p.require(len(local)==1 and local[0] in base,'Missing local compositor')
    id_=local[0]
    changed=copy.deepcopy(feature)
    p.require(base[id_]['features']==[] and changed[id_]['features']==[FEATURE],
              'Candidate must resolve only the exact explicit feature')
    changed[id_]['features']=[]
    p.require(changed==base,'Candidate changed another dependency or feature')


def candidate_version(seed):
    p.require(seed.get('source')==SOURCE and seed.get('package_name')=='compositor'
              and seed.get('version')==DEFAULT_SEED
              and digest(p.compositor_receipt(seed).encode())==DEFAULT_RECEIPT,
              'Wrong actual ordinary planner seed')
    version,rel=seed['version'].rsplit('-',1)
    result=version+'.unified-'+rel
    p.require(VERSION.fullmatch(result) and result!=seed['version'],
              'Invalid explicit candidate pkgver/pkgrel')
    return result


def select_source(comp, previous_comp, shell, toolkit, canonical, overlay,
                  default_graph, feature_graph, ordinary_elf, default_seed):
    p.require(git(comp,'rev-parse',SOURCE+'^{tree}').strip().decode()==TREE,'Wrong public candidate tree')
    payload={k:copy.deepcopy(default_seed[k]) for k in
             ('source','toolkit','package_name','license_profile','source_checks','compositor')}
    validate_payload(payload)
    version=candidate_version(default_seed)
    baseline='47dd7b56e8a01db5efd452fc4c68fe51822657c4'
    for repo,ref in ((comp,SOURCE),(previous_comp,baseline)):
        p.require(digest(git(repo,'ls-tree','-r',ref,'--','data','packaging','protocols','po'))==STATIC_TREE,
                  'Changed static source tree')
    def licenses(repo,ref):
        return [l for l in git(repo,'ls-tree',ref).splitlines() if l.split(b'\t',1)[1].startswith(b'LICENSE')]
    p.require(licenses(comp,SOURCE)==licenses(previous_comp,baseline),'Changed source notices')
    for key,path in p.compositor_source_files(payload).items():
        p.require(digest(blob(comp,SOURCE,path))==payload['compositor'][key],'Wrong candidate source file: '+path)
    p.require(digest(blob(comp,SOURCE,'packaging/build-env.sh'))==BUILD_ENV_SHA
              and digest(blob(comp,SOURCE,'data/cutefish-auth-fedora'))==PAM_SHA,
              'Wrong pinned compiled-path/PAM source')
    m=tomllib.loads(blob(comp,SOURCE,'Cargo.toml').decode())
    p.require(m['package']['name']=='compositor' and m['features'].get(FEATURE)==[]
              and FEATURE not in m['features'].get('default',[]),'Unexpected candidate feature manifest')
    # Actual source-qualified Linux graph (not all-platform metadata).
    p.require(digest(default_graph)==DEFAULT_GRAPH and digest(feature_graph)==FEATURE_GRAPH,
              'Different independently qualified feature graph')
    check_feature_graph(json.loads(default_graph),json.loads(feature_graph))
    p.check_sha(ordinary_elf,ORDINARY_ELF)
    # Exact ordinary Shell source planner record; version is not the candidate
    # compositor's own version. Keep generated lock origin and existing policy.
    sm={'source':SHELL_SOURCE,'toolkit':SHELL_TOOLKIT,'version':SHELL_VERSION,
        'lock_origin':'generated','native':{
            'cargo_lock_sha256':SHELL_LOCK,'features':optional.FEATURES['lawn-shell'],
            'overlay_files':{path:digest(blob(toolkit,SHELL_TOOLKIT,path))
                             for path in sorted(optional.overlay_paths(SHELL_TOOLKIT))},
            'notices':{**{path:digest(blob(shell,SHELL_SOURCE,path))
                          for path in optional.source_notices('lawn-shell')},
                       'lawn-toolkit/LICENSE':digest(blob(toolkit,SHELL_TOOLKIT,'LICENSE')),
                       **{f'{n}/LICENSE':optional.GPUI_LICENSE_SHA for n in (*optional.OVERLAY,'gpui-fast-platform')},
                       'gpui-base/LICENSE-APACHE':optional.BASE_LICENSE_SHA}}}
    p.require(digest(canonical)==SHELL_LOCK and digest(overlay)==SHELL_OVERLAY,'Wrong actual Shell lock pair')
    optional.check_overlay_lock(canonical,overlay,SHELL_TOOLKIT,sm['native']['overlay_files'])
    p.require(digest(optional.receipt('lawn-shell',sm))==SHELL_RECEIPT,'Wrong actual Shell planner receipt')
    plan={'package_name':NAME,'source':SOURCE,'tree':TREE,'feature':FEATURE,'medusium':MEDUSIUM,
          'version':version,'payload':payload,'shell':sm,
          'default_seed':{'source':SOURCE,'version':DEFAULT_SEED,'receipt_sha256':DEFAULT_RECEIPT},
          'source_qualification':{'scope':BUILD_SCOPE,'default_linux_metadata':DEFAULT_GRAPH,
                                  'candidate_linux_metadata':FEATURE_GRAPH,'ordinary_feature_elf':ORDINARY_ELF,
                                  'renderer_runtime_negative':'not-run'}}
    validate(plan)
    return plan


def validate(plan):
    p.require(set(plan)=={'package_name','source','tree','feature','medusium','version',
                          'payload','shell','source_qualification','default_seed'},'Incomplete candidate plan')
    p.require((plan['package_name'],plan['source'],plan['tree'],plan['feature'],plan['medusium'])==
              (NAME,SOURCE,TREE,FEATURE,MEDUSIUM),'Wrong explicit candidate identity')
    validate_payload(plan['payload'])
    p.require(plan['source_qualification']=={'scope':BUILD_SCOPE,'default_linux_metadata':DEFAULT_GRAPH,
              'candidate_linux_metadata':FEATURE_GRAPH,'ordinary_feature_elf':ORDINARY_ELF,
              'renderer_runtime_negative':'not-run'},
              'Different candidate ordinary source qualification')
    s=plan['shell']
    p.require((s['source'],s['toolkit'],s['version'],s['lock_origin'])==
              (SHELL_SOURCE,SHELL_TOOLKIT,SHELL_VERSION,'generated')
              and digest(optional.receipt('lawn-shell',s))==SHELL_RECEIPT
              and digest(json.dumps(s,sort_keys=True,separators=(',',':')).encode())==SHELL_META_SHA,
              'Wrong exact Shell companion source plan')
    p.require(plan['default_seed']=={'source':SOURCE,'version':DEFAULT_SEED,'receipt_sha256':DEFAULT_RECEIPT},
              'Wrong immutable default seed evidence')
    prefix,rel=DEFAULT_SEED.rsplit('-',1)
    p.require(isinstance(plan['version'],str) and VERSION.fullmatch(plan['version'])
              and plan['version']==prefix+'.unified-'+rel,
              'No exact explicitly source-derived candidate compositor version')


def filename(plan):
    validate(plan)
    return f"{NAME}-{plan['version']}-x86_64.pkg.tar.zst"


def render_recipe(upstream,plan,reserved):
    """Return the independent candidate recipe only for a real assigned plan."""
    actual=filename(plan)
    p.require(actual not in reserved,'Candidate package identity collision')
    p.require(digest(upstream)==plan['payload']['compositor']['recipe_sha256'],'Wrong upstream recipe')
    text=upstream.decode()
    version,rel=plan['version'].rsplit('-',1)
    edits=(
        (': "${LAWN_SOURCE_COMMIT:?Set LAWN_SOURCE_COMMIT to the exact approved source commit}"\n',
         f'LAWN_SOURCE_COMMIT={SOURCE}\n'),
        ('pkgname=compositor\n',f"pkgbase={NAME}\npkgname=('{NAME}')\n"),
        ('pkgdesc="Medusa OS Wayland compositor and selectable Lawn desktop session"\n',
         'pkgdesc="Medusa OS Wayland compositor (explicit Unified Shell candidate)"\n'),
        ('pkgver=0.1.0\n',f'pkgver={version}\n'),
        ('pkgrel=1\n',f'pkgrel={rel}\n'),
        ("  printf '0.1.0.r%s' \"$(git rev-parse --short=12 HEAD)\"\n",f"  printf '%s' '{version}'\n"),
        ('provides=("lawn-compositor=$pkgver")\n','provides=("compositor=$pkgver" "lawn-compositor=$pkgver")\n'),
        ("conflicts=('lawn-compositor')\n","conflicts=('compositor' 'lawn-compositor')\n"),
        ("replaces=('lawn-compositor')\n",'replaces=()\n'),
        ('package() {\n',f"package_{NAME}() {{\n  depends+=('{SHELL_DEP}')\n"),
        ("'rust>=1.101'","'rustup'"),
        ('  cargo build --locked --workspace --release --bins\n',
         f'  cargo build --locked --workspace --release --bins --features {QUALIFIED_FEATURE} --message-format=json-render-diagnostics > "$startdir/candidate-build.jsonl"\n  sha256sum target/release/compositor > "$startdir/candidate-linked-elf.sha256"\n'),
        ('  cargo check --locked --workspace --all-targets\n',
         f'  cargo check --locked --workspace --all-targets --features {QUALIFIED_FEATURE}\n'),
        ('  cargo test --locked --workspace --all-targets --no-fail-fast\n',
         f'  cargo test --locked --workspace --all-targets --no-fail-fast --features {QUALIFIED_FEATURE}\n'),
        ('  python3 packaging/verify-source-assets.py\n',
         '  python3 packaging/verify-source-assets.py\n  python3 "$MEDUSIUM_CI_DIR/lawn_unified_candidate.py" source-check "$MEDUSIUM_CANDIDATE_PLAN" "$PWD"\n'),
        ('  bash packaging/verify-stage.sh "$pkgdir"\n',''),
    )
    for old,new in edits:
        p.require(text.count(old)==1,'Changed upstream candidate recipe anchor')
        text=text.replace(old,new)
    anchor='  source packaging/build-env.sh\n'
    p.require(text.count(anchor)==2,'Changed upstream native build environment')
    text=text.replace(anchor,anchor+'  export RUSTFLAGS="${RUSTFLAGS:-} -l dylib=icuuc"\n')
    return text+ "\noptions+=('!strip' '!debug' '!lto')\n"


def verify_source(plan,root):
    validate(plan)
    p.require(git(root,'rev-parse','HEAD').strip().decode()==SOURCE
              and git(root,'rev-parse','HEAD^{tree}').strip().decode()==TREE,
              'Wrong actual candidate source checkout')
    p.require(not git(root,'status','--porcelain','--untracked-files=no').strip(),
              'Candidate checkout contains changed tracked files')
    for key,path in p.compositor_source_files(plan['payload']).items():
        p.check_sha(root/path,plan['payload']['compositor'][key])
    p.check_sha(root/'packaging/build-env.sh',BUILD_ENV_SHA)
    p.check_sha(root/'data/cutefish-auth-fedora',PAM_SHA)


def verify_pkginfo(info,plan):
    def exact(key,expected):
        rows=re.findall(rf'^{key} = (.*)$',info,re.M)
        p.require(len(rows)==len(expected) and set(rows)==set(expected),'Unexpected candidate '+key+' metadata')
    exact('pkgname',{NAME})
    exact('pkgbase',{NAME})
    validate(plan)
    exact('pkgver',{plan['version']})
    exact('arch',{'x86_64'})
    exact('depend',p.COMPOSITOR_DEPENDS|{SHELL_DEP})
    exact('license',p.compositor_license_fields(plan['payload']))
    exact('backup',{'etc/pam.d/lawn-auth'})
    exact('makedepend',{'rustup','git','pkgconf','gettext','desktop-file-utils','wayland-protocols','python'})
    exact('optdepend',{'cutefish-core: existing shared system appearance, AppRuntime, policy agent and recorder',
          'xdg-desktop-portal-cutefish: existing capture portal','cutefish-icon-theme: original desktop icons',
          'cutefish-wallpapers: default wallpaper','cutefish-qt-plugins: compatible Qt appearance',
          'cutefish-filemanager: external native desktop/file manager'})
    exact('xdata',{'pkgtype=pkg'})
    v=plan['version'].rsplit('-',1)[0]
    exact('provides',{'compositor='+v,'lawn-compositor='+v})
    exact('conflict',CONFLICTS)
    exact('replaces',set())
    exact('install',set())


def verify_compiler_artifact(log):
    rows=[json.loads(line) for line in log.splitlines() if line.startswith('{')]
    p.require([r.get('success') for r in rows if r.get('reason')=='build-finished']==[True],
              'Candidate compiler output has no successful final build')
    artifacts=[r for r in rows if r.get('reason')=='compiler-artifact'
               and r.get('target',{}).get('name')=='compositor' and r.get('target',{}).get('kind')==['bin']]
    p.require(len(artifacts)==1,'Missing exact compiled candidate compositor artifact')
    a=artifacts[0]
    p.require(a.get('features')==[FEATURE] and a.get('fresh') is False
              and a.get('profile',{}).get('opt_level')=='3'
              and a['profile'].get('debug_assertions') is False
              and a['profile'].get('test') is False
              and isinstance(a.get('executable'),str)
              and a['executable'].endswith('/release/compositor')
              and isinstance(a.get('manifest_path'),str)
              and a['manifest_path'].endswith('/lawn-compositor/Cargo.toml')
              and isinstance(a.get('package_id'),str)
              and a['package_id'].endswith('#compositor@0.1.0')
              and a['target'].get('crate_types')==['bin']
              and a['target'].get('src_path')==a['manifest_path'].removesuffix('/Cargo.toml')+'/src/main.rs',
              'Wrong actual release candidate feature/compiler artifact')


def require_fixed_paths(data,values):
    for value in values:
        p.require(value in data,'Candidate compiled binary missing fixed build path: '+value.decode())


def verify_static_package_paths(path,binary_sha256):
    # Archive layout/ownership/modes/ledger already verified. Inspect exact
    # designated members only, without archive extraction or executing ELF.
    # This compensates the non-executing fixed-path portion of verify-stage.
    with tempfile.TemporaryDirectory(prefix='lawn-candidate-elf-') as tmp:
        tmp=Path(tmp)
        for member,name,values in (('usr/bin/compositor','compositor',FIXED_COMPOSITOR),
                ('usr/libexec/lawn-compositor/cutefish-auth-helper','helper',FIXED_HELPER)):
            dest=tmp/name
            with subprocess.Popen(['tar','--zstd','-xOf',str(path),member],stdout=subprocess.PIPE) as proc:
                with dest.open('xb') as f:
                    shutil.copyfileobj(proc.stdout,f)
                p.require(proc.wait()==0,'Missing candidate static binary')
            require_fixed_paths(dest.read_bytes(),values)
            if name=='compositor':
                p.check_sha(dest,binary_sha256)
                dynamic=p.command('readelf','-d',str(dest))
                p.require(not re.search(r'NEEDED.*libvulkan',dynamic),'Unexpected mandatory Vulkan loader')
        pam=subprocess.check_output(['tar','--zstd','-xOf',str(path),'etc/pam.d/lawn-auth'])
        p.require(digest(pam)==PAM_SHA,'Different candidate PAM file bytes')
    # Compiled renderer negative execution/native session are NOT_RUN.


def verify_package(path,shell_path,plan,compiler_log,binary_sha256):
    # No signer, no publication. The release builder must provide its actual
    # fresh compiler receipt and independently hashed linked release ELF.
    p.require(path.name==filename(plan),'Unexpected candidate package filename')
    p.require(shell_path.name==p.filename('lawn-shell',{'lawn-shell':plan['shell']}),
              'Unexpected exact Shell companion package filename')
    verify_pkginfo(p.command('tar','--zstd','-xOf',str(path),'.PKGINFO'),plan)
    p.compositor_receipt(plan['payload'])
    # Canonical source layout is that of compositor; package manager owner
    # remains the separately and strictly verified candidate .PKGINFO.
    p.verify_compositor_payload(path,plan['payload'])
    verify_compiler_artifact(compiler_log)
    p.require(isinstance(binary_sha256,str) and HEX.fullmatch(binary_sha256),'Missing actual release ELF digest')
    verify_static_package_paths(path,binary_sha256)
    p.verify_package(shell_path,'lawn-shell',{'lawn-shell':plan['shell']})
    # The actual Shell companion's precise derived lock, not a fallback or
    # another canonical-equivalent but unqualified overlay byte stream.
    for member,expected in (('canonical.Cargo.lock',SHELL_LOCK),('overlay.Cargo.lock',SHELL_OVERLAY)):
        with subprocess.Popen(['tar','--zstd','-xOf',str(shell_path),'usr/share/lawn-shell/'+member],
                              stdout=subprocess.PIPE) as proc:
            digest_=hashlib.file_digest(proc.stdout,'sha256').hexdigest()
            p.require(proc.wait()==0 and digest_==expected,'Different exact Shell companion lock')


if __name__=='__main__':
    # Only the source-check invoked by a separately materialized recipe.
    # Neither a candidate version assignment nor release invocation exists here.
    import sys
    action,plan,root=sys.argv[1:]
    p.require(action=='source-check','Unsupported candidate action')
    verify_source(json.loads(Path(plan).read_text()),Path(root))
