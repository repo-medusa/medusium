#!/usr/bin/env python3
"""Exact opt-in candidate release, never the ordinary Medusium Pages feed."""
import copy
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

import lawn_unified_candidate as c
import lawn_optional_app as optional
import promote as p
from resolved_lock import read_lock_file

ROOT=Path(__file__).resolve().parent.parent
SOURCE_DIR=ROOT/'packaging/compositor-unified-candidate'
PLAN_PATH=SOURCE_DIR/'source-selection.json'
INCOMING=Path('candidate-incoming')
OUT=Path('candidate-release')
DB='medusium-unified-candidate'
REPO='repo-medusa/medusium'
WORKFLOW_REF=REPO+'/.github/workflows/build-packages.yml@refs/heads/main'
RELEASE_MODE='unified-candidate'
BUILD_RUNNER='github'
PROOF='lawn-provenance.json'
PLAN=json.loads(PLAN_PATH.read_text())
c.validate(PLAN)
TAG='medusium-unified-candidate-'+PLAN['version']
CANDIDATE=c.filename(PLAN)
SHELL=p.filename('lawn-shell',{'lawn-shell':PLAN['shell']})
LOCK=SHELL+'.Cargo.lock'
PACKAGES={c.NAME:CANDIDATE,'lawn-shell':SHELL}
FILES=(CANDIDATE,SHELL,LOCK)
LOG='candidate-build.jsonl'
ELF='candidate-linked-elf.sha256'
RECEIPT='candidate-build-receipt.json'
INCOMING_FILES=set(FILES)|{LOG,ELF,RECEIPT}


def run(*args,**kwargs):
    subprocess.run(args,check=True,**kwargs)


def identity():
    sha=os.environ.get('GITHUB_SHA','')
    run_id=os.environ.get('GITHUB_RUN_ID','')
    attempt=os.environ.get('GITHUB_RUN_ATTEMPT','')
    p.require(os.environ.get('GITHUB_REPOSITORY')==REPO
              and os.environ.get('GITHUB_REF')=='refs/heads/main'
              and os.environ.get('GITHUB_EVENT_NAME')=='workflow_dispatch'
              and os.environ.get('GITHUB_WORKFLOW_REF')==WORKFLOW_REF
              and os.environ.get('GITHUB_WORKFLOW_SHA')==sha
              and re.fullmatch(r'[0-9a-f]{40}',sha)
              and re.fullmatch(r'[1-9][0-9]*',run_id)
              and re.fullmatch(r'[1-9][0-9]*',attempt),
              'Not the explicit official candidate workflow')
    # The ordinary and candidate branches now share one workflow. Bind the
    # actual Actions workflow_dispatch payload, never a shell-provided mode.
    event_path=os.environ.get('GITHUB_EVENT_PATH')
    p.require(event_path and Path(event_path).is_file(),'Missing candidate dispatch payload')
    event=json.loads(Path(event_path).read_text())
    inputs=event.get('inputs') if isinstance(event,dict) else None
    p.require(isinstance(inputs,dict) and inputs.get('release_mode')==RELEASE_MODE
              and inputs.get('confirm')==TAG and inputs.get('build_runner')==BUILD_RUNNER,
              'Not the explicitly confirmed candidate dispatch (GitHub runner required)')
    p.require(subprocess.check_output(['git','-C',str(ROOT),'rev-parse','HEAD'],text=True).strip()==sha,
              'Wrong exact candidate workflow checkout')
    return {'build_head':sha,'workflow_ref':WORKFLOW_REF,'workflow_sha':sha,
            'release_mode':RELEASE_MODE,'confirmation':TAG,'build_runner':BUILD_RUNNER,
            'run_id':run_id,'run_attempt':attempt}


def exact_files(directory,names):
    p.require(directory.is_dir() and not directory.is_symlink()
              and {f.name for f in directory.iterdir()}==set(names)
              and all(f.is_file() and not f.is_symlink() for f in directory.iterdir()),
              'Unexpected candidate artifact file set')


def elf_sha(path):
    match=re.fullmatch(r'([0-9a-f]{64})  target/release/compositor\n',path.read_text())
    p.require(match is not None,'Wrong actual linked release ELF receipt')
    return match[1]


def receipt(directory,who):
    return {**who,'candidate_plan_sha256':p.sha(PLAN_PATH),
            'sha256':{n:p.sha(directory/n) for n in (*FILES,LOG,ELF)},
            'release_elf_sha256':elf_sha(directory/ELF)}


def verify_incoming(directory,who):
    exact_files(directory,INCOMING_FILES)
    record=json.loads((directory/RECEIPT).read_text())
    p.require(record==receipt(directory,who),'Different exact trusted candidate build receipt')
    data=read_lock_file(directory/LOCK,c.SHELL_LOCK)
    p.require(data==read_lock_file(SOURCE_DIR/'Shell.Cargo.lock',c.SHELL_LOCK),'Different pinned Shell lock input')
    c.verify_package(directory/CANDIDATE,directory/SHELL,PLAN,(directory/LOG).read_text(),
                     record['release_elf_sha256'])
    return record


def build():
    who=identity()
    INCOMING.mkdir()
    lock=read_lock_file(SOURCE_DIR/'Shell.Cargo.lock',c.SHELL_LOCK)
    optional.check_canonical_lock(lock,c.SHELL_TOOLKIT)
    # Existing optional-app builder with an isolated exact candidate Shell
    # plan, never rewriting the checked-out ordinary promotion plan.
    with tempfile.TemporaryDirectory(prefix='lawn-candidate-') as tmp:
        tmp=Path(tmp)
        shell_ci=tmp/'ci'
        shutil.copytree(ROOT/'ci',shell_ci)
        shell_plan=copy.deepcopy(p.PLAN)
        shell_plan['lawn']['lawn-shell']=PLAN['shell']
        (shell_ci/'promotion-plan.json').write_text(json.dumps(shell_plan))
        shell_out=tmp/'shell'; shell_out.mkdir()
        candidate_out=tmp/'candidate';candidate_out.mkdir()
        common=['-v',f'{ROOT}/packaging:/src/packaging:ro']
        run('docker','run','--rm',*common,'-v',f'{shell_ci}:/src/ci:ro',
            '-v',f'{SOURCE_DIR}/Shell.Cargo.lock:/resolved/Cargo.lock:ro',
            '-e','MEDUSIUM_RESOLVED_LOCK=/resolved/Cargo.lock','-v',f'{shell_out}:/out',
            'archlinux:base','bash','/src/ci/build-lawn-optional-app.sh','lawn-shell')
        exact_files(shell_out,{SHELL,'elf-needed.txt'})
        run('docker','run','--rm',*common,'-v',f'{ROOT}/ci:/src/ci:ro',
            '-v',f'{candidate_out}:/out','archlinux:base','bash','/src/ci/build-lawn-unified-candidate.sh')
        exact_files(candidate_out,{CANDIDATE,LOG,ELF})
        for folder,names in ((shell_out,(SHELL,)),(candidate_out,(CANDIDATE,LOG,ELF))):
            for name in names: shutil.copyfile(folder/name,INCOMING/name)
    (INCOMING/LOCK).write_bytes(lock)
    (INCOMING/RECEIPT).write_text(json.dumps(receipt(INCOMING,who),sort_keys=True,indent=2)+'\n')
    verify_incoming(INCOMING,who)


def provenance(directory,record):
    return {'schema':1,'qualification':'experimental','native_session':'not-run',
            'renderer_runtime_negative':'not-run','static_archive_validation':'pass',
            'build':record,'packages':{
                c.NAME:{'version':PLAN['version'],'source':PLAN['source'],
                        'toolkit':PLAN['payload']['toolkit'],'filename':CANDIDATE,
                        'sha256':p.sha(directory/CANDIDATE)},
                'lawn-shell':{'version':PLAN['shell']['version'],'source':PLAN['shell']['source'],
                              'toolkit':PLAN['shell']['toolkit'],'filename':SHELL,
                              'sha256':p.sha(directory/SHELL),'lock_origin':'generated',
                              'lock_filename':LOCK,'cargo_lock_sha256':c.SHELL_LOCK,
                              'overlay_cargo_lock_sha256':c.SHELL_OVERLAY}}}


def sums(directory):
    return ''.join(sorted(f'{p.sha(directory/n)}  {n}\n' for n in FILES))


def stage():
    # Only the same official workflow's trusted build artifact reaches signer.
    # Revalidate everything before the existing signing key is imported.
    record=verify_incoming(INCOMING,identity())
    OUT.mkdir()
    for name in FILES: shutil.copyfile(INCOMING/name,OUT/name)
    (OUT/'SHA256SUMS').write_text(sums(OUT))
    (OUT/PROOF).write_text(json.dumps(provenance(OUT,record),sort_keys=True,indent=2)+'\n')


def db_entries(path,is_files):
    expected={c.NAME+'-'+PLAN['version']:c.NAME,
              'lawn-shell-'+PLAN['shell']['version']:'lawn-shell'}
    result={};seen=set()
    with tarfile.open(path,'r:gz') as archive:
        for member in archive:
            normalized=member.name.rstrip('/')
            parts=normalized.split('/')
            p.require(normalized not in seen and len(parts) in (1,2)
                      and parts[0] in expected and all(q not in ('','.','..') for q in parts),
                      'Unexpected candidate DB path')
            seen.add(normalized)
            name=expected[parts[0]]
            if member.isdir():
                p.require(len(parts)==1,'Unexpected candidate DB directory')
                continue
            p.require(member.isfile() and len(parts)==2 and member.size<16*1024**2
                      and parts[1] in (('desc','files') if is_files else ('desc','depends')),
                      'Unexpected candidate DB member')
            result.setdefault(name,{})[parts[1]]=archive.extractfile(member).read()
    p.require(set(result)==set(PACKAGES),'Incomplete candidate DB pair')
    for name,entry in result.items():
        p.require('desc' in entry and (not is_files or 'files' in entry),'Incomplete candidate DB metadata')
        desc=p.parse_desc(entry['desc'])
        version=PLAN['version'] if name==c.NAME else PLAN['shell']['version']
        for k,v in {'%NAME%':name,'%VERSION%':version,'%ARCH%':'x86_64','%FILENAME%':PACKAGES[name]}.items():
            p.require(desc.get(k)==[v],'Different exact candidate DB metadata')
        p.require(len(desc.get('%SHA256SUM%',[]))==1 and p.HEX.fullmatch(desc['%SHA256SUM%'][0]),
                  'Missing exact package archive digest')
        expected_deps=p.COMPOSITOR_DEPENDS|{c.SHELL_DEP} if name==c.NAME else optional.depends('lawn-shell')
        p.require(len(desc.get('%DEPENDS%',[]))==len(expected_deps)
                  and set(desc['%DEPENDS%'])==set(expected_deps),'Different candidate DB dependency contract')
        # Enforce the opt-in owner contract in the signed repository metadata,
        # independently of the archive's already validated .PKGINFO.
        if name==c.NAME:
            ver=PLAN['version'].rsplit('-',1)[0]
            for key,expected in (('%PROVIDES%',{'compositor='+ver,'lawn-compositor='+ver}),
                                 ('%CONFLICTS%',c.CONFLICTS)):
                rows=desc.get(key,[])
                p.require(len(rows)==len(expected) and set(rows)==expected,
                          'Different candidate DB '+key+' contract')
        else:
            p.require('%PROVIDES%' not in desc and '%CONFLICTS%' not in desc,
                      'Unexpected Shell DB owner contract')
        p.require('%REPLACES%' not in desc,'Unexpected candidate DB automatic replacement')
    return result


SIGNED_FILES=set(FILES)|{CANDIDATE+'.sig',SHELL+'.sig',PROOF,PROOF+'.sig','SHA256SUMS'}
for suffix in ('.db','.files'):
    for form in (suffix,suffix+'.tar.gz'):
        SIGNED_FILES|={DB+form,DB+form+'.sig'}


def verify_signed(directory,who):
    exact_files(directory,SIGNED_FILES)
    verifier=p.Verifier(ROOT/'ci/medusium-key.asc')
    try:
        for name in (CANDIDATE,SHELL,PROOF,DB+'.db',DB+'.files'):
            verifier.verify(directory/name)
        for suffix in ('.db','.files'):
            for extra in ('','.sig'):
                p.require(p.sha(directory/(DB+suffix+extra))==p.sha(directory/(DB+suffix+'.tar.gz'+extra)),
                          'Signed candidate DB alias differs')
        db=db_entries(directory/(DB+'.db'),False)
        files=db_entries(directory/(DB+'.files'),True)
        record=json.loads((directory/PROOF).read_text())['build']
        p.require(set(record)=={'build_head','workflow_ref','workflow_sha','release_mode','confirmation','build_runner',
                               'run_id','run_attempt','candidate_plan_sha256','sha256','release_elf_sha256'}
                  and all(record.get(k)==v for k,v in who.items())
                  and record.get('candidate_plan_sha256')==p.sha(PLAN_PATH)
                  and set(record.get('sha256',{}))==set(FILES)|{LOG,ELF}
                  and all(p.HEX.fullmatch(x) for x in record['sha256'].values())
                  and p.HEX.fullmatch(record.get('release_elf_sha256','')),
                  'Wrong signed trusted candidate build identity')
        p.require(json.loads((directory/PROOF).read_text())==provenance(directory,record),
                  'Wrong exact signed candidate provenance')
        for name,filename in PACKAGES.items():
            p.require(db[name]['desc']==files[name]['desc'],'Candidate DB/file metadata differs')
            digest=p.parse_desc(db[name]['desc'])['%SHA256SUM%'][0]
            p.require(digest==record['sha256'][filename]==p.sha(directory/filename),'Wrong signed candidate archive digest')
        read_lock_file(directory/LOCK,c.SHELL_LOCK)
        p.require(record['sha256'][LOCK]==p.sha(directory/LOCK)
                  and (directory/'SHA256SUMS').read_text()==sums(directory),'Wrong signed candidate checksums')
    finally:
        verifier.close()


def publish():
    # This is the isolated deploy job, not the signing job. Only one exact tag
    # and the already independently verified signed pair can be published.
    who=identity()
    verify_signed(OUT,who)
    tags=subprocess.check_output(['git','ls-remote','--tags',f'https://github.com/{REPO}.git',
                                  'refs/tags/'+TAG],text=True).strip()
    p.require(not tags,'Candidate release tag already exists')
    existing=subprocess.check_output(['gh','api','--paginate',f'repos/{REPO}/releases',
                                       '--jq','.[]|.tag_name'],text=True).splitlines()
    p.require(TAG not in existing,'Candidate release already exists')
    # Non-overwriting tag creation is atomic. Any subsequent failure leaves a
    # draft for review; never delete or overwrite published assets automatically.
    run('gh','api','--method','POST',f'repos/{REPO}/git/refs',
        '-f','ref=refs/tags/'+TAG,'-f','sha='+who['build_head'])
    notes=('Explicit opt-in signed ALPM repository, x86_64. No automatic desktop migration. '
           'Package archive/static validation only; renderer negative check and native session NOT_RUN.\n\n'
           f'[medusium-unified-candidate]\nServer = https://github.com/{REPO}/releases/download/{TAG}')
    run('gh','release','create',TAG,'--repo',REPO,'--verify-tag','--draft','--prerelease',
        '--title','Medusium Unified Shell candidate '+PLAN['version'],'--notes',notes)
    run('gh','release','upload',TAG,'--repo',REPO,*[str(OUT/n) for n in sorted(SIGNED_FILES)])
    draft=json.loads(subprocess.check_output(['gh','release','view',TAG,'--repo',REPO,
        '--json','isDraft,isPrerelease,tagName,assets'],text=True))
    p.require(draft['isDraft'] is True and draft['isPrerelease'] is True and draft['tagName']==TAG
              and {a['name'] for a in draft['assets']}==SIGNED_FILES,'Unexpected candidate draft release')
    with tempfile.TemporaryDirectory(prefix='candidate-signed-review-') as tmp:
        tmp=Path(tmp)
        run('gh','release','download',TAG,'--repo',REPO,'--dir',str(tmp),'--pattern','*')
        verify_signed(tmp,who)
        p.require(all(p.sha(tmp/n)==p.sha(OUT/n) for n in SIGNED_FILES),'Uploaded candidate bytes differ')
    run('gh','release','edit',TAG,'--repo',REPO,'--draft=false','--prerelease')
    release=json.loads(subprocess.check_output(['gh','release','view',TAG,'--repo',REPO,
        '--json','isDraft,isPrerelease,tagName,assets'],text=True))
    p.require(release['isDraft'] is False and release['isPrerelease'] is True and release['tagName']==TAG
              and {a['name'] for a in release['assets']}==SIGNED_FILES,'Unexpected published candidate release')


if __name__=='__main__':
    action=sys.argv[1]
    {'build':build,'stage':stage,'verify-signed':lambda:verify_signed(OUT,identity()),'publish':publish}[action]()
