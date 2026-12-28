"""Record what this worker image really provides, and check later that it still does.

Run at the end of each image build. Forge reads the file before it starts a job;
the environment check compares it again inside the worker's own sandbox.
"""
import json
from pathlib import Path
import re
import shutil
import subprocess

MANIFEST = Path('/opt/forge/tools.json')
HARNESSES = Path('/opt/forge/harnesses')
TOOLS = {
    'git': ['git', '--version'], 'python': ['python3', '--version'], 'node': ['node', '--version'],
    'npm': ['npm', '--version'], 'pnpm': ['pnpm', '--version'], 'cc': ['cc', '-dumpfullversion'],
    'chromium': ['chromium', '--version'],
    # The library a worker's own Python loads, not a command line tool.
    'sqlite': ['python3', '-I', '-c', 'import sqlite3; print(sqlite3.sqlite_version)'],
}
SERVICES = {'mongodb': ['mongod', '--version'], 'postgres': ['postgres', '--version'],
            'redis': ['redis-server', '--version']}


def version(argv):
    # From an image-owned directory: a sandbox may place placeholder files
    # (an empty package.json) in the checkout that break Corepack shims.
    shown = subprocess.run(argv, check=True, timeout=30, capture_output=True, text=True, cwd='/opt/forge').stdout
    found = re.search(r'\d+(?:\.\d+)+', shown)
    if not found:
        raise RuntimeError(argv[0] + ' does not report a version')
    return found[0]


def collect():
    """A tool that is absent fails the build. A service is recorded only where it is installed."""
    return {'tools': {name: version(argv) for name, argv in TOOLS.items()},
            'services': {name: version(argv) for name, argv in SERVICES.items() if shutil.which(argv[0])}}


def providers():
    """Installed at exactly these versions by harnesses/install.cjs."""
    found = [json.loads(path.read_text()) for path in sorted(HARNESSES.glob('*/manifest.json'))]
    return {item['id']: item['version'] for item in found if shutil.which(item['command'])}


def check():
    recorded, found = json.loads(MANIFEST.read_text()), collect()
    for kind, values in found.items():
        for name in sorted(set(values) | set(recorded[kind])):
            if values.get(name) != recorded[kind].get(name):
                raise RuntimeError(f'{name} is {values.get(name)}; the image recorded {recorded[kind].get(name)}')


if __name__ == '__main__':
    MANIFEST.write_text(json.dumps({'version': 1, **collect(), 'providers': providers()}, indent=1) + '\n')
    MANIFEST.chmod(0o644)
