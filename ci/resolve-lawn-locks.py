#!/usr/bin/env python3
"""Resolve lockless Lawn sources in an isolated read-only CI job.

Do not compile, publish or sign here. The planner independently checks the
selected commits and passes the exact generated lock bytes to the build.
"""
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib

from resolved_lock import write_generated_lock
sync = importlib.import_module("sync-lawn-main")
RUST = "1.101.0"


def run(*args, cwd=None, env=None):
    subprocess.run(args, cwd=cwd, env=env, check=True)


def checkout(root, repo, rev):
    run('git','init','-q',str(root))
    run('git','-C',str(root),'fetch','--quiet','--depth=1','--no-tags',
        f'https://github.com/{repo}.git',rev)
    run('git','-C',str(root),'checkout','--quiet','--detach','FETCH_HEAD')
    sync.require(head(root)==rev,'Wrong dependency resolution checkout')


def head(root):
    return subprocess.check_output(['git','-C',str(root),'rev-parse','HEAD'],text=True).strip()


def resolve_package(output,name,source):
    repo = sync.source_repo(name)
    # The signed package pipeline is Linux x86_64; resolve with its exact
    # compiler and preparation steps. No source builds are executed.
    with tempfile.TemporaryDirectory(prefix='lawn-lock-') as tmp:
        root=Path(tmp)/name
        checkout(root,repo,source)
        sync.require(not (root/'Cargo.lock').exists(), 'Resolver checkout unexpectedly has a tracked lock')
        env=os.environ.copy()
        for token in ('GH_TOKEN','GITHUB_TOKEN','ACTIONS_RUNTIME_TOKEN','ACTIONS_ID_TOKEN_REQUEST_TOKEN'):
            env.pop(token,None)
        env['CARGO_NET_GIT_FETCH_WITH_CLI']='true'
        env['RUSTUP_TOOLCHAIN']=RUST
        toolkit=framework=None
        if name in ('lawn-launcher','lawn-dock','lawn-panel'):
            prep=(root/'scripts/prepare-deps.sh').read_bytes()
            toolkit=sync.toolkit_from_prepare(prep,
                r'^revision=([0-9a-f]{40})$' if name=='lawn-launcher' else r'^toolkit=([0-9a-f]{40})$')
            if name=='lawn-launcher':
                env['LAWN_TOOLKIT_REV']=toolkit
            else:
                component=name.removeprefix('lawn-').upper()
                framework=sync.framework_from_prepare(prep)
                env[f'LAWN_{component}_TOOLKIT_REV']=toolkit
                env[f'LAWN_{component}_FRAMEWORK_REV']=framework
            run('bash','scripts/prepare-deps.sh',cwd=root,env=env)
            sync.require(head(root/'deps/lawn-toolkit')==toolkit,'Wrong prepared Toolkit revision')
            if framework:
                sync.require(head(root/'deps/lawn-framework')==framework,'Wrong prepared Framework revision')
        if name==sync.calculator.NAME:
            prep=(root/'scripts/prepare-native-deps.sh').read_bytes()
            toolkit=sync.toolkit_from_prepare(prep,r'^toolkit_commit=([0-9a-f]{40})$')
            env['LAWN_CALCULATOR_TOOLKIT_REV']=toolkit
            run('bash','scripts/prepare-native-deps.sh',cwd=root,env=env)
            sync.require(head(root/'deps/lawn-toolkit')==toolkit,'Wrong prepared Calculator Toolkit revision')
        sync.require(not (root/'Cargo.lock').exists() and not (root/'Cargo.lock').is_symlink(),
                     'Source preparation must not independently resolve the release lock')
        run('cargo','+'+RUST,'generate-lockfile',cwd=root,env=env)
        data=(root/'Cargo.lock').read_bytes()
        packages=tomllib.loads(data.decode())['package']
        if name in ('lawn-compositor','lawn-settings',*sync.optional_apps.NAMES):
            deps=tomllib.loads((root/'Cargo.toml').read_text())['dependencies']
            toolkit=sync.git_dependency_revision(deps['lawn-toolkit'],packages,'lawn-toolkit',sync.TOOLKIT_REPO)
            if name=='lawn-settings':
                framework=sync.git_dependency_revision(deps['lawn-clients'],packages,'lawn-clients',sync.FRAMEWORK_REPO)
        return write_generated_lock(output,name,source,data,toolkit=toolkit,framework=framework)


def main():
    output=Path(sys.argv[1])
    output.mkdir()
    status={}
    for name in sync.ORDER:
        try:
            repo=sync.source_repo(name)
            source=sync.main_sha(repo)
            if sync.source_has_lock(repo,source):
                status[name]={'source':source,'state':'source'}
            else:
                status[name]={'source':source,'state':'generated',**{
                    k:v for k,v in resolve_package(output,name,source).items()
                    if k in ('toolkit','framework','cargo_lock_sha256')}}
        except Exception as error:
            print(f'::warning::{name}: dependency resolution failed: {error}',flush=True)
            status[name]={'state':'failed'}
    (output/'snapshot.json').write_text(json.dumps(status,sort_keys=True,indent=2)+'\n')
    # Individual failures remain explicit. Planner keeps the current feed
    # rather than admitting an unsigned or ambiguously resolved package.


if __name__=='__main__': main()
