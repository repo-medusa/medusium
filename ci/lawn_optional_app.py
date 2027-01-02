"""Exact package policy for Lawn Shell and Auth.

No launch unit, session entry, PAM config, privilege grant or install hook:
normal Shell startup belongs to the compositor/session owner.
"""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tarfile
import tomllib
from resolved_lock import require, validate_legacy_lock

NAMES = ('lawn-shell', 'lawn-auth')
REV = re.compile(r'[0-9a-f]{40}')
HEX = re.compile(r'[0-9a-f]{64}')
GPUI_VERSION = '0.1.24'
OVERLAY = {
    'gpui-fast': 'f7124dfc2d1ac20f672de5723b8bbe9d13e25e7c099854c80f9e8f9a86324c69',
    'gpui-fast-linux': '6cc51a31e5e6ced7a24010af692016d99c3748c5aaa00873e6f9179dd94e24ec',
    'gpui-fast-wgpu': '7df1e27a9689cb0d26b5107473baacd1210dae6ef12913b98f5f253a683731e9',
}
OVERLAY_FILES = frozenset({'scripts/prepare-gpui-presentation.py'} |
                          {f'patches/{c}-{GPUI_VERSION}-presentation.patch' for c in OVERLAY})
# Exact reviewed display-instance overlay; its only permitted graph delta
# is gpui-fast-linux -> the existing wayland-scanner registry package.
# Toolkit 7fa3b009 tree 3ff9fe36; Shell c2788d6 reproducibility recipe.
SCANNER_TOOLKIT = '7fa3b009833f8ea2993e060731d11748d31824b2'
SCANNER_OVERLAY_FILES = {
    'scripts/prepare-gpui-presentation.py': '2474a57221941163276d78e58e1e5a9aedcc951ca24901a597d3cdfad2392e39',
    'patches/gpui-fast-0.1.24-presentation.patch': 'a3071aa14d80e1671504102498129a8b1195a98cc45d26c72556bcca35814208',
    'patches/gpui-fast-linux-0.1.24-presentation.patch': 'fc6339d273d987c3ff5bef286d0ba460b72cd4160bcfd561207c9e88e79dcb73',
    'patches/gpui-fast-wgpu-0.1.24-presentation.patch': '811cb1d58255229e3c518ea770448df9f868c0432f5331ee189dbaeae375a4b9',
}
# The scoped-host helper reads eight patches, not every patch in the
# Toolkit repository. This profile adds the versioned bitflags edge.
HOST_TOOLKIT = 'd4845fc6291b75ec559b09af65b584985f755397'
HOST_OVERLAY_FILES = {
    **SCANNER_OVERLAY_FILES,
    'scripts/prepare-gpui-presentation.py': '874d99289737144e410d20d5f7c07bab6a08c77f07fec6b182cf3cc228606dab',
    'patches/gpui-fast-0.1.24-route-observation.patch': 'b844f7b5130f84909e299ce76ecb2ede7459ea2400a26873e636e493c059dbfd',
    'patches/gpui-fast-linux-0.1.24-route-observation.patch': 'dca3b10dcc6a24c41c2a19a71e7408b99d5ce41cb2847a7df0b6f4935cf8f00d',
    'patches/gpui-fast-linux-0.1.24-window-init.patch': 'b6091dc0995c9c2ac6897439fb10f4c28262a378edea386302e652f0e19dd127',
    'patches/gpui-fast-0.1.24-shell-host-observation.patch': 'fb586ffa9cc255d7e1ed4fd8e3ee468cf00bcf6f607a17bd769d70f16d491f42',
    'patches/gpui-fast-linux-0.1.24-shell-host-observation.patch': '56a50c230eeef0834e6e015557926f2fffe8adc3e547c6f8f18facb1cf0be7ff',
}
# Strict inherited startup changes only the two named native source patches,
# independently qualified with no new Cargo nodes or edges.
INHERITED_TOOLKIT = '41ed220be995fd63cb1de55a336fc7225eeef865'
INHERITED_OVERLAY_FILES = {
    **HOST_OVERLAY_FILES,
    'scripts/prepare-gpui-presentation.py': '6092b68708413a2ca8d561b09f1fd23d89e95c1904fa13f63abadeb1f90359a7',
    'patches/gpui-fast-0.1.24-inherited-startup.patch': '9a6f0da71010e7c57de7762a7116876addd32392c8b4b2cbc4b97e8bd3d79c7d',
    'patches/gpui-fast-linux-0.1.24-inherited-startup.patch': 'c8b1915a1afcb5c90803f0f060f2b868e6495dec75026f734f6ce3cee8de8491',
}
# Passive native roots add two reviewed source patches without changing the
# already-qualified scanner/bitflags dependency delta.
PASSIVE_TOOLKIT = 'c2fc4162ca56075efa8a9e961c812b46a729c7ab'
PASSIVE_OVERLAY_FILES = {
    **INHERITED_OVERLAY_FILES,
    'scripts/prepare-gpui-presentation.py': '47399a31a8c4e90e1caa7a7680af3ed04b7b68ebc0e598654e4cf316371baf53',
    'patches/gpui-fast-0.1.24-passive-role.patch': '8f568ff57f520beca4518c4633fd1cb6ae77744ce9b0aaa475abce18b1d8abf8',
    'patches/gpui-fast-linux-0.1.24-passive-role.patch': 'd70f55a57429b7bca04b7dae1d775f6654bfa73ba6830f52a4c46d915202a044',
}
# The geometry observer uses the same existing registry nodes and edges.
# Bind the complete overlay receipt only to the public no-legacy Toolkit.
GEOMETRY_TOOLKIT = '96187ea3f15ae1e707f910dfcbea36735654a296'
GEOMETRY_OVERLAY_FILES = {
    **PASSIVE_OVERLAY_FILES,
    'scripts/prepare-gpui-presentation.py': '79e75eee5036f76977b5eb2e7218d8fbb5667907028e4aa5d12865a161f3ac11',
    'patches/gpui-fast-0.1.24-geometry-observer.patch': '08cc42e05eb3c54ac99ae1080bc0251ba62c41b40859711a434d56dcb4a91b47',
    'patches/gpui-fast-linux-0.1.24-geometry-observer.patch': '103ca3af591eb9d8bac83fd0a828d8561b8e867eda61cb7e713b0a0d8bb6781d',
}
# The accepted readers keep the existing qualified Cargo graph and
# require all seventeen helper/patch bytes from this public revision.
READERS_TOOLKIT = 'f872b521823183706c60424d95327d32a1f7ba70'
READERS_OVERLAY_FILES = {
    **GEOMETRY_OVERLAY_FILES,
    'scripts/prepare-gpui-presentation.py': '2afff867331e08347801d6a0bbb68e2805fc4c0312c515308710c3fe5c81948e',
    'patches/gpui-fast-0.1.24-accepted-readers.patch': 'ae4335c6b5f2efec04426a005e65b12ee975e3a71af946c9b841ffc53b41931f',
    'patches/gpui-fast-linux-0.1.24-accepted-readers.patch': '473beae9776cddf5de4ba821ceb4ac9c7c7d784ce8b395270cdd4602f77c12f1',
}
# The scoped-frame observer changes source only. All nineteen input
# hashes must match this public revision; the dependency delta is unchanged.
FRAME_TOOLKIT = '78f4ab5ce3bea5ae180be6e940d661c7900f1e61'
FRAME_OVERLAY_FILES = {
    **READERS_OVERLAY_FILES,
    'scripts/prepare-gpui-presentation.py': '9a1fe5695d9dd276fd67669071cdff95d6a8d1751eba2ddc661ec86c2d6b59c8',
    'patches/gpui-fast-0.1.24-scoped-frame.patch': '95e342e6a752c20fedc3b1f708e51e1497a6f9d4dbadc3c4e0370133de42be24',
    'patches/gpui-fast-linux-0.1.24-scoped-frame.patch': '79be3400916b6a475d35e67d00b1c9709e21000c4be2327d70a417c08d4279e5',
}
# Panel metadata changes the native source overlay only. Require all
# twenty-one exact helper/patch hashes for this public Toolkit revision.
PANEL_TOOLKIT = 'cad38aeec634536be42c576cf2e0b0dbc9c5caf3'
PANEL_OVERLAY_FILES = {
    **FRAME_OVERLAY_FILES,
    'scripts/prepare-gpui-presentation.py': 'e1aad89c3467b40902d44703332b46626d316d6e3474d74f313231822bc04649',
    'patches/gpui-fast-0.1.24-panel-metadata.patch': '3f1742fad27cd33197d98d90a23ed8c6d4fb5e79d29353174991e1432cd2bafd',
    'patches/gpui-fast-linux-0.1.24-panel-metadata.patch': '66f2d270a94c7ddd21cf978459dccc27ee07c579798ce6a6490187cb407832b5',
}
# Dock task metadata adds two native source patches with no new Cargo
# nodes or edges. Require the complete twenty-three-file public profile.
DOCK_TOOLKIT = 'c2bbd4e4a7da8d2155a5079f91cf69039bb40852'
DOCK_OVERLAY_FILES = {
    **PANEL_OVERLAY_FILES,
    'scripts/prepare-gpui-presentation.py': '3ad01a60f955272398e4c273de3e780e08ea9101c34c7dd63ded1747b7d3f4d7',
    'patches/gpui-fast-0.1.24-dock-task-metadata.patch': 'b4a1e78b3cb8afe27641d2b36f26dc25aec5375b59bcd139136df8ef6c73c55f',
    'patches/gpui-fast-linux-0.1.24-dock-task-metadata.patch': '2542a055e2c37eca72f81b6af3043737a37ce9bc1aae5d3fcf4b7776354103a6',
}
# The versioned Panel observation reader adds only two source patches;
# the existing scanner/bitflags graph and all prior input hashes stay fixed.
PANEL_V2_TOOLKIT = '1abd27291bf6d2fb57171cfcba38929f61df4fe0'
PANEL_V2_OVERLAY_FILES = {
    **DOCK_OVERLAY_FILES,
    'scripts/prepare-gpui-presentation.py': '14432d8f03680cf7cf619b817428cc36b3e7e2204c95766c314c4630b128cc05',
    'patches/gpui-fast-0.1.24-panel-optional-readers.patch': '736e589921a6a77a0c349d80a64397b90be018e4fb7bb5e7bdfdb582bf26351b',
    'patches/gpui-fast-linux-0.1.24-panel-optional-readers.patch': '50b2543481790e73490066fc94f4ee2e5196c33563752f5c22afab913b4e1ba2',
}
# Native root ownership separation changes the helper and Linux source
# patch alone. The same versioned Panel XML and qualified graph apply.
NATIVE_ROOT_TOOLKIT = '0f4bebb4f217ffcb7661319ca66985cdb6caee86'
NATIVE_ROOT_OVERLAY_FILES = {
    **PANEL_V2_OVERLAY_FILES,
    'scripts/prepare-gpui-presentation.py': 'cddcbb84e628db9c3eaca62a23832f48111d2541cf9d25a380bd05b8cfee9dfb',
    'patches/gpui-fast-linux-0.1.24-panel-optional-readers.patch': 'c578de06e12f76291e2ed5132ead90f641a068ccc5ab5eba76bd624c913af1fb',
}
# Published edge placement and transient observer: only the exact 29
# source inputs, with the same pre-existing scanner/bitflags graph.
TRANSIENT_TOOLKIT = 'd8cd27d8996130b7b179b95dd7f7913bddc444f5'
TRANSIENT_OVERLAY_FILES = {
    **NATIVE_ROOT_OVERLAY_FILES,
    'scripts/prepare-gpui-presentation.py': '2fc05d2e752f8aa233394347117a280af9952dc60833bb99b324f856ade14e7f',
    'patches/gpui-fast-0.1.24-edge-placement.patch': '5c35dd857efe6b69909c1bc2d59527e9543f6d65bd2cc5357773b83471efdcde',
    'patches/gpui-fast-linux-0.1.24-edge-placement.patch': 'b91448b76600d854595b4d26a36d6cdc32be8d1e026fb00583c767d2fdacf240',
    'patches/gpui-fast-0.1.24-transient.patch': '8b98f5c31f56f2bbb41401e1829ab1417ba805e6de5106d73424c21b120083c4',
    'patches/gpui-fast-linux-0.1.24-transient.patch': '2adb6a77bbe66537f9656a9f95e7b897bfa3fc4c637a3273eb75a8eee19ad9e7',
}
QUALIFIED_OVERLAYS = {
    SCANNER_TOOLKIT: SCANNER_OVERLAY_FILES,
    HOST_TOOLKIT: HOST_OVERLAY_FILES,
    INHERITED_TOOLKIT: INHERITED_OVERLAY_FILES,
    PASSIVE_TOOLKIT: PASSIVE_OVERLAY_FILES,
    GEOMETRY_TOOLKIT: GEOMETRY_OVERLAY_FILES,
    READERS_TOOLKIT: READERS_OVERLAY_FILES,
    FRAME_TOOLKIT: FRAME_OVERLAY_FILES,
    PANEL_TOOLKIT: PANEL_OVERLAY_FILES,
    DOCK_TOOLKIT: DOCK_OVERLAY_FILES,
    PANEL_V2_TOOLKIT: PANEL_V2_OVERLAY_FILES,
    NATIVE_ROOT_TOOLKIT: NATIVE_ROOT_OVERLAY_FILES,
    TRANSIENT_TOOLKIT: TRANSIENT_OVERLAY_FILES,
}
BITFLAGS_VERSION = '2.13.4'
BITFLAGS_SHA = 'c2d47281998f4d2ec3a63acf067df95af90e24463102b0e318f2bc3a979722cf'
SCANNER_VERSION = '0.31.11'
SCANNER_SHA = '338e30461b3a2b67d70eb30a6d89f8e0c93a833e07d2ae89085cd070c4a00ac0'
REGISTRY = 'registry+https://github.com/rust-lang/crates.io-index'
GPUI_LICENSE_SHA = '5f78a733701db49b73da93addad8cb74f816f3789ef30c3c0e959e943ecd99b4'
BASE_LICENSE_SHA = 'd1b0449e5478c574ba4f686c2656df7fe77d66821a61f8b6ed3378a58ed9a811'
DEPS = frozenset('glibc libgcc wayland libxkbcommon libxkbcommon-x11 libxcb libx11 fontconfig freetype2 libglvnd vulkan-icd-loader icu systemd-libs dbus openssl glib2'.split())
LICENSES = frozenset({'GPL-3.0-only','BSD-3-Clause','MIT','Apache-2.0'})
FEATURES = {'lawn-shell':'native-frame-presentation,native-output-inventory,native-locale',
            'lawn-auth':'ui'}
TOOLKIT_SOURCE = 'git+https://github.com/os-medusa/lawn-toolkit.git?branch=main#'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def lock_rows(data):
    validate_legacy_lock(data)
    return tomllib.loads(data.decode())['package']


def check_canonical_lock(data, toolkit):
    rows = lock_rows(data)
    found = [p for p in rows if p['name'] in ('lawn-toolkit','lawn-locale-icu')]
    sources={p.get('source') for p in found}
    allowed={TOOLKIT_SOURCE+toolkit,TOOLKIT_SOURCE.replace('.git?','?')+toolkit}
    require(len(found)==2 and {p['name'] for p in found}=={'lawn-toolkit','lawn-locale-icu'}
            and len(sources)==1 and sources<=allowed, 'Wrong Toolkit lock identity')
    for name, checksum in OVERLAY.items():
        matches = [row for row in rows if row['name']==name and row['version']==GPUI_VERSION]
        require(len(matches)==1 and matches[0].get('checksum')==checksum
                and matches[0].get('source')=='registry+https://github.com/rust-lang/crates.io-index',
                'Unexpected original GPUI archive identity: '+name)
    base = [row for row in rows if row['name']=='gpui-base']
    require(len(base)==1 and base[0]['version']=='1.1.0', 'Unexpected GPUI Base identity')
    return rows


def overlay_paths(toolkit):
    return frozenset(QUALIFIED_OVERLAYS.get(toolkit, OVERLAY_FILES))


def check_overlay_files(toolkit, files):
    require(isinstance(files, dict) and set(files) == overlay_paths(toolkit)
            and all(isinstance(v, str) and HEX.fullmatch(v) for v in files.values()),
            'Incomplete overlay source receipt')
    if toolkit in QUALIFIED_OVERLAYS:
        require(files == QUALIFIED_OVERLAYS[toolkit], 'Wrong qualified overlay source receipt')


def check_overlay_lock(canonical, overlay, toolkit, overlay_files=None):
    old_rows=check_canonical_lock(canonical,toolkit)
    new_rows=lock_rows(overlay)
    def index(rows):
        result={(row['name'],row['version']):row for row in rows}
        require(len(result)==len(rows),'Duplicate package identity')
        return result
    before, after = index(old_rows), index(new_rows)
    require(before.keys()==after.keys(), 'Native overlay changed package/version graph')
    changed={k for k in before if before[k]!=after[k]}
    require(changed=={(n,GPUI_VERSION) for n in OVERLAY}, 'Unexpected native overlay lock changes')
    scanner_overlay = toolkit in QUALIFIED_OVERLAYS
    if scanner_overlay or overlay_files is not None:
        check_overlay_files(toolkit, overlay_files)
    edges = ['wayland-scanner'] if scanner_overlay else []
    if scanner_overlay:
        scanner = [row for row in old_rows if row['name']=='wayland-scanner']
        require(len(scanner)==1 and scanner[0]['version']==SCANNER_VERSION
                and scanner[0].get('source')==REGISTRY and scanner[0].get('checksum')==SCANNER_SHA,
                'Wrong existing Wayland scanner registry identity')
    if scanner_overlay and toolkit != SCANNER_TOOLKIT:
        # Cargo also resolves bitflags 1.x; the Wayland bindings need only
        # the existing 2.x registry node, not an unversioned name match.
        matches = [r for r in old_rows if r['name'] == 'bitflags' and r['version'].startswith('2.')]
        require(len(matches) == 1 and matches[0]['version'] == BITFLAGS_VERSION
                and matches[0].get('source') == REGISTRY and matches[0].get('checksum') == BITFLAGS_SHA,
                'Wrong existing bitflags 2 registry identity')
        edges.append('bitflags ' + BITFLAGS_VERSION)
    for key in changed:
        expected = {k:v for k,v in before[key].items() if k not in ('source','checksum')}
        if scanner_overlay and key == ('gpui-fast-linux', GPUI_VERSION):
            deps=expected.get('dependencies')
            require(isinstance(deps,list) and all(isinstance(d,str) and d.split() for d in deps)
                    and len(deps)==len(set(deps))
                    and not {e.split()[0] for e in edges}.intersection(d.split()[0] for d in deps),
                    'Canonical GPUI Linux lock already contains an overlay edge')
            expected['dependencies'] = sorted([*deps, *edges])
        require(after[key]==expected, 'Unexpected GPUI package dependency change')


def depends(name):
    return frozenset({"glibc","libgcc"}) if name=="lawn-auth" else DEPS


def source_notices(name):
    paths={'LICENSE'}
    if name=='lawn-shell':
        paths|={'LICENSES/Cutefish-BSD-3-Clause.txt','LICENSES/Medusa-MIT.txt','SOURCE-NOTICES.md'}
    return paths


def notices(name):
    return source_notices(name)|{'lawn-toolkit/LICENSE','gpui-base/LICENSE-APACHE'} |{
        f'{c}/LICENSE' for c in (*OVERLAY,'gpui-fast-platform')}


def validate(name, meta):
    require(name in NAMES and REV.fullmatch(meta['source']) and REV.fullmatch(meta['toolkit']),
            'Invalid optional Lawn source identity')
    native=meta['native']
    required={'cargo_lock_sha256','notices','features'}
    required.add('overlay_files' if name=='lawn-shell' else 'po_sha256')
    require(set(native)==required and HEX.fullmatch(native['cargo_lock_sha256'])
            and native['features']==FEATURES[name], 'Invalid optional Lawn package receipt')
    require(set(native['notices'])==notices(name) and all(HEX.fullmatch(v) for v in native['notices'].values()),
            'Unexpected optional Lawn notices')
    for c in (*OVERLAY,'gpui-fast-platform'):
        require(native['notices'][f'{c}/LICENSE']==GPUI_LICENSE_SHA, 'Wrong GPUI notice')
    require(native['notices']['gpui-base/LICENSE-APACHE']==BASE_LICENSE_SHA,'Wrong GPUI Base notice')
    if name=='lawn-shell':
        check_overlay_files(meta['toolkit'], native['overlay_files'])
    else:
        require(HEX.fullmatch(native['po_sha256']),'Wrong Auth translation receipt')
    return native


def receipt(name, meta):
    native=validate(name,meta)
    fields={'source':meta['source'],'toolkit':meta['toolkit'],'cargo_lock_sha256':native['cargo_lock_sha256'],
            'features':native['features']}
    if name=='lawn-shell':
        fields['overlay_files']=native['overlay_files']
    else:
        fields['po_sha256']=native['po_sha256']
    return (json.dumps(fields,sort_keys=True,indent=2)+'\n').encode()


def prepare(name, meta, source, toolkit, work):
    native=validate(name,meta)
    canonical=(source/'Cargo.lock').read_bytes()
    require(digest(canonical)==native['cargo_lock_sha256'],'Wrong selected Cargo.lock')
    check_canonical_lock(canonical,meta['toolkit'])
    work.mkdir(parents=True,exist_ok=False)
    (work/'canonical.Cargo.lock').write_bytes(canonical)
    if name=='lawn-shell':
        for relative, expected in native['overlay_files'].items():
            require(digest((toolkit/relative).read_bytes())==expected, 'Overlay source receipt differs: '+relative)
        subprocess.run(['python3',str(toolkit/'scripts/prepare-gpui-presentation.py'),str(work/'overlay')],check=True)


def verify_package(path, info, name, meta, verify_elf):
    native=validate(name,meta)
    def exact(key, expected):
        rows=re.findall(rf'^{key} = (.*)$',info,re.M)
        require(len(rows)==len(expected) and set(rows)==set(expected), 'Unexpected package '+key)
    exact('pkgbase',{name})
    exact('depend',depends(name))
    exact('license',LICENSES)
    for key in ('replaces','conflict','provides','backup','install'):
        exact(key,set())
    prefix=f'usr/share/{name}/'
    notice_prefix=f'usr/share/licenses/{name}/'
    binary=f'usr/bin/{name}'
    expected={'.PKGINFO','.BUILDINFO','.MTREE',binary,prefix+'canonical.Cargo.lock',prefix+'build-receipt.json'}|{notice_prefix+n for n in notices(name)}
    if name=='lawn-shell':
        expected.add(prefix+'overlay.Cargo.lock')
    else:
        expected|={prefix+'po/ru.po','usr/share/locale/ru/LC_MESSAGES/lawn-auth.mo'}
    directories={str(parent) for item in expected for parent in Path(item).parents if str(parent)!='.'}
    seen=set();files=set();bodies={};total=0
    with subprocess.Popen(['zstd','-dc','--',str(path)],stdout=subprocess.PIPE) as process:
        with tarfile.open(fileobj=process.stdout,mode='r|',ignore_zeros=True) as archive:
            for member in archive:
                key=member.name.rstrip('/')
                require(key not in seen and member.uid==member.gid==0 and not member.pax_headers,'Duplicate or non-root-owned payload')
                seen.add(key)
                if member.isdir():
                    require(key in directories and member.mode==0o755,'Unexpected package directory')
                    continue
                require(member.isfile() and key in expected and 0<member.size<=256*1024**2,'Unexpected package file')
                require(member.mode==(0o755 if key==binary else 0o644),'Unexpected file mode')
                total+=member.size
                require(total<=256*1024**2,'Excess package payload')
                files.add(key)
                stream=archive.extractfile(member)
                if key==binary:
                    verify_elf(stream.read(64),member.size,key)
                    continue
                require(member.size<=8*1024**2,'Excess package metadata')
                body=stream.read()
                if key.startswith(notice_prefix):
                    require(digest(body)==native['notices'][key.removeprefix(notice_prefix)],'License/source notice mismatch')
                elif key.startswith(prefix) or key.endswith('.mo'):
                    bodies[key]=body
        require(process.wait()==0,'Invalid package compression')
    require(files==expected,'Missing package payload')
    require(bodies[prefix+'build-receipt.json']==receipt(name,meta),'Package receipt mismatch')
    canonical=bodies[prefix+'canonical.Cargo.lock']
    require(digest(canonical)==native['cargo_lock_sha256'],'Packaged lock digest mismatch')
    check_canonical_lock(canonical,meta['toolkit'])
    if name=='lawn-shell':
        check_overlay_lock(canonical,bodies[prefix+'overlay.Cargo.lock'],meta['toolkit'],native['overlay_files'])
    else:
        require(digest(bodies[prefix+'po/ru.po'])==native['po_sha256'],'Auth translation source mismatch')
        mo=bodies['usr/share/locale/ru/LC_MESSAGES/lawn-auth.mo']
        require(mo[:4] in (bytes.fromhex('de120495'),bytes.fromhex('950412de')) and len(mo)>=28,'Invalid Auth gettext catalog')


if __name__ == '__main__':
    import sys
    action, plan, name, *args=sys.argv[1:]
    meta=json.loads(Path(plan).read_text())['lawn'][name]
    validate(name,meta)
    if action=='prepare':
        prepare(name,meta,*map(Path,args))
    elif action=='verify-overlay':
        require(name=='lawn-shell','Overlay verification belongs to Lawn Shell')
        check_overlay_lock(Path(args[0]).read_bytes(),Path(args[1]).read_bytes(),meta['toolkit'],meta['native']['overlay_files'])
    elif action=='receipt':
        sys.stdout.buffer.write(receipt(name,meta))
    elif action=='pins':
        print(meta['source'],meta['version'],meta['toolkit'],meta['native']['features'],sep='\n')
    else:
        raise SystemExit('Unknown action')
