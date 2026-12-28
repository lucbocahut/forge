#!/usr/bin/env python3
"""Build the SQLite release pinned in sqlite.json, for the worker image and CI.

The server builds the same pin through forge/store/migration/runtime.py.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
import urllib.request

PIN = json.loads(Path(__file__).with_name('sqlite.json').read_text())
MAX_SOURCE = 20 * 1024 * 1024


def build(prefix, libdir, *, run=subprocess.run, download=urllib.request.urlopen):
    with download(PIN['url'], timeout=90) as response:
        source = response.read(MAX_SOURCE + 1)
    if len(source) > MAX_SOURCE or hashlib.sha256(source).hexdigest() != PIN['sha256']:
        raise SystemExit('The SQLite source does not match its pinned checksum')
    with tempfile.TemporaryDirectory() as temporary:
        archive = Path(temporary) / 'source.tar.gz'
        archive.write_bytes(source)
        with tarfile.open(archive, 'r:gz') as contents:
            contents.extractall(temporary, filter='data')
        directory = Path(temporary) / PIN['url'].rsplit('/', 1)[1].removesuffix('.tar.gz')
        for command in (['./configure', '--prefix=' + str(prefix), '--libdir=' + str(libdir),
                         '--disable-static', '--disable-readline'],
                        ['make', '-j2'], ['make', 'install']):
            run(command, cwd=directory, check=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prefix', type=Path, required=True)
    parser.add_argument('--libdir', type=Path, help='Defaults to PREFIX/lib')
    args = parser.parse_args()
    build(args.prefix, args.libdir or args.prefix / 'lib')
