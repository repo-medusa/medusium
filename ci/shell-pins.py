#!/usr/bin/env python3
"""Single source of package pin/version information for both shell builders."""
import json
import sys
from pathlib import Path
import re


def pins(plan, kind):
    if kind not in ('dock','panel'):
        raise ValueError('Invalid shell component')
    name='lawn-'+kind
    meta=plan['lawn'][name]
    for value in (meta['source'],meta['toolkit'],meta['framework']):
        if not re.fullmatch(r'[0-9a-f]{40}',value):raise ValueError('Invalid source pin')
    version=meta['version']
    if not re.fullmatch(r'0\.1\.0\.r[1-9][0-9]*\.'+meta['source'][:12]+r'-[1-9][0-9]*',version):
        raise ValueError('Version must bind exact source revision')
    if meta['native']['gpui_archive_sha256'] != '6cc51a31e5e6ced7a24010af692016d99c3748c5aaa00873e6f9179dd94e24ec':
        raise ValueError('Unsupported GPUI native archive')
    previous='-'
    active=plan.get('active_upgrade','')
    if active==name or active.startswith(name+'-r'):
        old=plan['subsequent_upgrades'][active] if active!=name else plan[kind+'_upgrade']
        previous=old['previous']['version']
        if not re.fullmatch(r'0\.1\.0\.r(?:[1-9][0-9]*\.)?[0-9a-f]{12}-[1-9][0-9]*',previous):
            raise ValueError('Invalid previous version')
    notice=meta['native']['notices'].get('gpui-base/LICENSE-APACHE')
    if notice not in (None,'d1b0449e5478c574ba4f686c2656df7fe77d66821a61f8b6ed3378a58ed9a811'):
        raise ValueError('Unexpected gpui-base notice hash')
    return [meta['source'],version,meta['toolkit'],meta['framework'],previous,'yes' if notice else 'no']


if __name__=='__main__':
    print('\n'.join(pins(json.loads(Path(sys.argv[1]).read_text()),sys.argv[2])))
