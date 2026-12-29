#!/usr/bin/python3
"""Find a planted secret and a planted bad package, and stay quiet about clean code. No internet.

The list of known holes is not in the image: it changes daily, and Forge hands it over read-only.
Here a list with one invented entry stands in for it.
"""
import json
import os
from pathlib import Path
import random
import subprocess
import zipfile

work = Path('/work/security')
known = work / 'known'
(known / 'osv-scalibr/npm').mkdir(parents=True)
hole = {'id': 'PROOF-2026-1', 'modified': '2026-01-01T00:00:00Z', 'published': '2026-01-01T00:00:00Z', 'summary': 'invented',
        'affected': [{'package': {'ecosystem': 'npm', 'name': 'invented-package'},
                      'ranges': [{'type': 'SEMVER', 'events': [{'introduced': '0'}, {'fixed': '1.0.1'}]}]}]}
with zipfile.ZipFile(known / 'osv-scalibr/npm/all.zip', 'w') as archive:
    archive.writestr('PROOF-2026-1.json', json.dumps(hole))


def project(name, version, text):
    folder = work / name
    folder.mkdir()
    (folder / 'settings.js').write_text(text)
    (folder / 'package-lock.json').write_text(json.dumps({'name': name, 'version': '1.0.0', 'lockfileVersion': 3, 'packages': {
        '': {'name': name, 'version': '1.0.0', 'dependencies': {'invented-package': version}},
        'node_modules/invented-package': {'version': version}}}))
    leaks = subprocess.run(['gitleaks', 'dir', '--no-banner', '--redact', str(folder)], capture_output=True, text=True)
    holes = subprocess.run(['osv-scanner', 'scan', 'source', '--offline-vulnerabilities', '--format', 'json', str(folder)],
                           capture_output=True, text=True, env={**os.environ, 'HOME': str(work), 'OSV_SCANNER_LOCAL_DB_CACHE_DIRECTORY': str(known)})
    return leaks, holes


# Made up at each run, so no file holds something that looks like a key.
secret = 'ghp_' + ''.join(random.choices('abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789', k=36))
leaks, holes = project('bad', '1.0.0', f'const token = "{secret}";\n')
assert leaks.returncode == 1, leaks.stderr
assert secret not in leaks.stdout + leaks.stderr, 'the secret was printed'
assert holes.returncode == 1 and 'PROOF-2026-1' in holes.stdout, holes.stderr
leaks, holes = project('good', '1.0.1', 'const title = "Hello";\n')
assert leaks.returncode == 0, leaks.stderr
assert holes.returncode == 0, holes.stderr
print('proof-ok')
