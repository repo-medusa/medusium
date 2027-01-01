"""Package policy for the standalone Rust Lawn Calculator, not the old Bundle."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tarfile
import tomllib
from resolved_lock import require, validate_legacy_lock

NAME='lawn-calculator'
REPO='os-medusa/calculator'
APP_ID='ru.medusium.lawn.Calculator'
DESKTOP=APP_ID+'.desktop'
LICENSE_SHA='5f78a733701db49b73da93addad8cb74f816f3789ef30c3c0e959e943ecd99b4'
GPUI_ARCHIVES={
    'gpui-fast':'f7124dfc2d1ac20f672de5723b8bbe9d13e25e7c099854c80f9e8f9a86324c69',
    'gpui-fast-platform':'6a53b139b48bb16be453ca55c592533226a985eaa88fcfed084dc37da3be7e63',
    'gpui-fast-wgpu':'7df1e27a9689cb0d26b5107473baacd1210dae6ef12913b98f5f253a683731e9',
}
LINUX_SHA='6cc51a31e5e6ced7a24010af692016d99c3748c5aaa00873e6f9179dd94e24ec'
PATCH='patches/gpui-fast-linux-0.1.24-native-menu.patch'
LOCALES='ar cs de es fi fr hu id it ja ko ms nl pl pt_BR ru sv tr uk vi zh_CN zh_HK zh_TW'.split()
DEPS=frozenset('glibc libgcc wayland libxkbcommon libxkbcommon-x11 libxcb libx11 fontconfig freetype2 libglvnd vulkan-icd-loader openssl glib2 icu systemd-libs dbus alsa-lib'.split())
LICENSES=frozenset({'BSD-3-Clause','MIT','Apache-2.0'})
REV=re.compile(r'[0-9a-f]{40}')
HEX=re.compile(r'[0-9a-f]{64}')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def desktop_bytes(base, catalogs):
    """Reproduce build.rs from pinned source PO data, without executing GUI."""
    require(set(catalogs)==set(LOCALES),'Incomplete Calculator catalogs')
    result=base.decode('utf-8')
    require(result.count('Exec='+APP_ID+'\n')==1 and result.endswith('\n'),'Wrong Calculator desktop entry')
    keys={'Calculator':'Name','Perform calculations':'Comment','Math;Arithmetic;':'Keywords'}
    for locale in sorted(catalogs):
        msg=''
        for line in catalogs[locale].decode('utf-8').splitlines():
            if line.startswith('msgid "') and line.endswith('"'):
                msg=line[7:-1]
            if line.startswith('msgstr "') and line.endswith('"'):
                value=line[8:-1]
                if msg and value:
                    require('\\' not in msg and '\\' not in value,'Unsupported Calculator PO escape')
                    if msg in keys:
                        result+=f'{keys[msg]}[{locale}]={value}\n'
            elif msg and line.startswith('"'):
                raise RuntimeError('Unsupported multiline Calculator PO')
    return result.encode()


def validate_lock(data):
    validate_legacy_lock(data)
    rows=tomllib.loads(data.decode())['package']
    def one(n):
        matched=[p for p in rows if p['name']==n]
        require(len(matched)==1,'Ambiguous Calculator lock package: '+n)
        return matched[0]
    require(one(NAME)['version']=='1.0.0' and 'source' not in one('lawn-toolkit'),'Unexpected Calculator path package')
    linux=one('gpui-fast-linux')
    require(linux['version']=='0.1.24' and 'source' not in linux and 'checksum' not in linux,'Expected local GPUI menu patch')
    for name,sha in GPUI_ARCHIVES.items():
        row=one(name)
        require(row['version']=='0.1.24' and row.get('source')=='registry+https://github.com/rust-lang/crates.io-index'
                and row.get('checksum')==sha,'Wrong Calculator GPUI archive: '+name)
    require(not any(p['name']=='gpui-base' for p in rows),'Calculator Toolkit graph changed')
    return rows


def notices():
    return {'LICENSE','lawn-toolkit/LICENSE'} | {c+'/LICENSE' for c in (*GPUI_ARCHIVES,'gpui-fast-linux')}


def validate(meta):
    require(REV.fullmatch(meta['source']) and REV.fullmatch(meta['toolkit']),'Invalid Calculator source identities')
    n=meta['native']
    require(set(n)=={'cargo_lock_sha256','desktop_sha256','patch_sha256','gpui_archive_sha256','notices'}
            and all(HEX.fullmatch(n[k]) for k in ('cargo_lock_sha256','desktop_sha256','patch_sha256','gpui_archive_sha256'))
            and n['gpui_archive_sha256']==LINUX_SHA,'Invalid Calculator receipt')
    require(set(n['notices'])==notices() and all(HEX.fullmatch(v) for v in n['notices'].values()),'Incomplete Calculator licenses')
    require(all(n['notices'][c+'/LICENSE']==LICENSE_SHA for c in (*GPUI_ARCHIVES,'gpui-fast-linux')),'GPUI license mismatch')
    return n


def receipt(meta):
    n=validate(meta)
    return (json.dumps({'source':meta['source'],'toolkit':meta['toolkit'],'cargo_lock_sha256':n['cargo_lock_sha256'],
                         'desktop_sha256':n['desktop_sha256'],'patch_sha256':n['patch_sha256'],
                         'gpui_archive_sha256':n['gpui_archive_sha256']},sort_keys=True,indent=2)+'\n').encode()


def stage_desktop(meta, messages, dest):
    """Select the actual Calculator build-script artifact; no GUI execution."""
    n=validate(meta)
    candidates=set()
    with messages.open() as stream:
        for line in stream:
            row=json.loads(line)
            if row.get('reason')=='build-script-executed':
                package=row.get('package_id','')
                # Cargo's current ID form: path+file:///.../calculator#lawn-calculator@1.0.0
                if package.endswith('#lawn-calculator@1.0.0'):
                    output=Path(row['out_dir'])/DESKTOP
                    require(output.is_file() and not output.is_symlink(),'Missing Calculator desktop output')
                    candidates.add(output)
    require(len(candidates)==1,'Ambiguous or missing Calculator build-script desktop artifact')
    data=candidates.pop().read_bytes()
    require(digest(data)==n['desktop_sha256'],'Calculator build-script desktop differs from independently derived source')
    dest.write_bytes(data)


def verify_package(path, info, meta, verify_elf):
    n=validate(meta)
    def exact(key,expected):
        rows=re.findall(rf'^{key} = (.*)$',info,re.M)
        require(len(rows)==len(expected) and set(rows)==set(expected),'Unexpected Calculator '+key)
    exact('pkgbase',{NAME})
    exact('depend',DEPS)
    exact('license',LICENSES)
    for key in ('conflict','provides','replaces','backup','install'): exact(key,set())
    prefix='usr/share/'+NAME+'/'
    notices_prefix='usr/share/licenses/'+NAME+'/'
    binary='usr/bin/'+APP_ID
    desktop='usr/share/applications/'+DESKTOP
    expected={'.PKGINFO','.BUILDINFO','.MTREE',binary,desktop,prefix+'Cargo.lock',prefix+'build-receipt.json'} | {notices_prefix+k for k in notices()}
    dirs={str(parent) for item in expected for parent in Path(item).parents if str(parent)!='.'}
    seen=set();files=set();total=0
    with subprocess.Popen(['zstd','-dc','--',str(path)],stdout=subprocess.PIPE) as process:
        with tarfile.open(fileobj=process.stdout,mode='r|',ignore_zeros=True) as archive:
            for member in archive:
                key=member.name.rstrip('/')
                require(key not in seen and member.uid==member.gid==0 and not member.pax_headers,'Unexpected Calculator package envelope')
                seen.add(key)
                if member.isdir():
                    require(key in dirs and member.mode==0o755,'Unexpected Calculator directory')
                    continue
                require(member.isfile() and key in expected and member.mode==(0o755 if key==binary else 0o644)
                        and 0<member.size<=256*1024**2,'Unexpected Calculator file')
                total+=member.size; require(total<=256*1024**2,'Excess Calculator payload')
                files.add(key)
                stream=archive.extractfile(member)
                if key==binary:
                    verify_elf(stream.read(64),member.size,key)
                    continue
                require(member.size<=8*1024**2,'Excess Calculator metadata')
                body=stream.read()
                if key==desktop: require(digest(body)==n['desktop_sha256'],'Calculator desktop differs from source')
                elif key==prefix+'Cargo.lock':
                    require(digest(body)==n['cargo_lock_sha256'],'Calculator lock differs from selected input')
                    validate_lock(body)
                elif key==prefix+'build-receipt.json': require(body==receipt(meta),'Calculator source receipt mismatch')
                elif key.startswith(notices_prefix): require(digest(body)==n['notices'][key.removeprefix(notices_prefix)],'Calculator notice mismatch')
        require(process.wait()==0,'Invalid Calculator package compression')
    require(files==expected,'Incomplete Calculator payload')


if __name__=='__main__':
    import sys
    action,plan,*args=sys.argv[1:]
    meta=json.loads(Path(plan).read_text())['lawn'][NAME]
    n=validate(meta)
    if action=='pins':
        print(meta['source'],meta['version'],meta['toolkit'],n['patch_sha256'],n['gpui_archive_sha256'],n['desktop_sha256'],sep='\n')
    elif action=='receipt':
        sys.stdout.buffer.write(receipt(meta))
    elif action=='desktop':
        stage_desktop(meta,Path(args[0]),Path(args[1]))
    else:
        raise SystemExit('Unknown action')
