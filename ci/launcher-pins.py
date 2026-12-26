#!/usr/bin/env python3
"""Read the exact Launcher source and dependency pins."""
import json, re, sys
from pathlib import Path
m = json.loads(Path(sys.argv[1]).read_text())['lawn']['lawn-launcher']
assert all(re.fullmatch(r'[0-9a-f]{40}', m[k]) for k in ('source', 'toolkit'))
assert re.fullmatch(r'0\.1\.0\.r[1-9][0-9]*\.' + m['source'][:12] + r'-[1-9][0-9]*', m['version'])
assert re.fullmatch(r'[0-9a-f]{64}', m['native']['cargo_lock_sha256'])
print('\n'.join((m['source'], m['version'], m['toolkit'], m['native']['cargo_lock_sha256'])))
