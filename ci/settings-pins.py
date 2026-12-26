#!/usr/bin/env python3
"""Resolve the single reviewed Settings source/lock and dependency record."""
import json,re,sys
from pathlib import Path

def pins(meta):
    for key in ('source','toolkit','framework'):
        if not re.fullmatch(r'[0-9a-f]{40}',meta[key]): raise ValueError('Bad Settings source pin')
    if not re.fullmatch(r'0\.1\.0\.r[1-9][0-9]*\.'+meta['source'][:12]+r'-[1-9][0-9]*',meta['version']):
        raise ValueError('Bad Settings version')
    n=meta['native']
    for key in ('cargo_lock_sha256','desktop_sha256'):
        if not re.fullmatch(r'[0-9a-f]{64}',n[key]): raise ValueError('Bad Settings receipt')
    return [meta['source'],meta['version'],meta['toolkit'],meta['framework'],n['cargo_lock_sha256'],
            n['desktop_sha256'],'yes' if 'gpui-base/LICENSE-APACHE' in n['notices'] else 'no']

if __name__=='__main__':
    print('\n'.join(pins(json.loads(Path(sys.argv[1]).read_text())['lawn']['lawn-settings'])))
