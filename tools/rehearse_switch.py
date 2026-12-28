#!/usr/bin/env python3
"""Rehearse the switch to the new store, and the way back, on a copy of an installation.

    python3 tools/rehearse_switch.py COPY [--from-backup BACKUP]

COPY is a restored copy of an installation's private directory, or an empty path
to restore BACKUP into. It is changed; the installation it came from is not even
read. The live directory is refused. Nothing is printed but steps and counts, no
service is touched and nothing asks GitHub. Exit status 0 means that all of it worked.
"""
import argparse
import http.client
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))

from forge.core import screens, switch  # noqa: E402
from forge.operator_auth import OperatorAuth  # noqa: E402
from forge.status_api import upstream_secret  # noqa: E402
from forge.store import runtime  # noqa: E402

REHEARSAL = '.rehearsal'  # Says that this directory is a copy, made for this.
SECRET = 'state/ui-upstream.secret'
# The real handler and server, without the thread that asks GitHub for repositories.
SERVE = '''import socket, sys
socket.getfqdn = str  # The server would look up its own name, which can take a minute without a network.
from forge import status_api
status_api.UPSTREAM_SECRET = status_api.upstream_secret(sys.argv[1])
with status_api.StatusServer(('127.0.0.1', 0), status_api.H) as server:
    print(server.server_address[1], flush=True)
    server.serve_forever()
'''


class NoServices:
    """A copy has no services. Its host has nothing to stop and nothing to start."""
    def __init__(self, root):
        self.root = root

    def units(self):
        return []

    def quiet(self):
        pass


def adopt(root):
    """Make the copy believe it lives here: the database and the marker both name their directory."""
    marker = root / switch.MARKER
    label, directory, instance = marker.read_text().splitlines()
    # The old installation's path is only text here. Its files are never opened.
    copied = next((path for path in (root / Path(directory).name, root) if (path / 'state/forge.sqlite3').is_file()), None)
    if copied is None:
        raise SystemExit('This is not a copy of an installation with an old store')
    db = sqlite3.connect((copied / 'state/forge.sqlite3').as_uri() + '?mode=rw', uri=True)
    try:
        home = db.execute("SELECT value FROM store_metadata WHERE key='runtime_root'").fetchone()[0]
        if not (root / REHEARSAL).exists():
            if Path(home).resolve() == root:
                raise SystemExit('This is the directory the installation runs in. Give a copy of it.')
            (root / REHEARSAL).touch(mode=0o600)
        with db:
            db.execute("UPDATE store_metadata SET value=? WHERE key='runtime_root'", (str(root),))
        db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    finally:
        db.close()
    marker.write_text(f'{label}\n{copied}\n{instance}\n')


def checksums(root):
    database, files = switch.old_files(root)
    return {str(path): switch.checksum(root / path) for path in (database, *files)}


def ask(root):
    """Start the status API on this copy and ask it as the operator UI does."""
    environment = {**{key: value for key, value in os.environ.items() if not key.startswith('FORGE_')},
                   'PYTHONPATH': str(SOURCE), 'FORGE_ROOT': str(root)}
    with subprocess.Popen([sys.executable, '-c', SERVE, str(root / SECRET)], env=environment,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as process:
        try:
            port = process.stdout.readline().strip()
            check(port.isdigit(), 'the status API starts')
            config = OperatorAuth(root).config()
            headers = {'Host': '127.0.0.1:' + port, 'X-Forge-Upstream': upstream_secret(root / SECRET)}
            if config:
                headers['X-Forwarded-Host'] = config['origin'].split('://', 1)[1]

            def get(path, **changed):
                connection = http.client.HTTPConnection('127.0.0.1', int(port), timeout=30)
                try:
                    connection.request('GET', path, headers={**headers, **changed})
                    response = connection.getresponse()
                    return response.status, response.read()
                finally:
                    connection.close()

            status, body = get('/api/auth/session')
            check(status == 200 and json.loads(body)['ok'] is True and json.loads(body)['enabled'] is bool(config),
                  'the status API gives a real answer')
            check(get('/api/auth/session', Host='elsewhere.example')[0] == 403, 'it refuses another host name')
            check(get('/api/runtime')[0] == 401, 'it shows nothing to someone who is not signed in')
        finally:
            process.terminate()


def check(passed, what):
    print(('ok: ' if passed else 'FAILED: ') + what, flush=True)
    if not passed:
        raise SystemExit(1)


def rehearse(root, backup=None):
    root = Path(root).resolve()
    if backup:
        switch.restore(backup, root)
        check(True, 'the backup is complete and restored')
    if runtime.selection(root) is None or runtime.selection(root)[2].core:
        raise SystemExit('This copy has no old store in use')
    adopt(root)
    old = runtime.required(root)
    check(not old.core, 'the old version opens its store')
    before = checksums(root)

    saved, _ = switch.switch(NoServices(root), start=lambda: None)
    check(len(switch.verify(saved)) == len(before), f'the switch made a verified backup of {len(before)} files')
    new = runtime.required(root)
    check(new.core and new.instance_id == old.instance_id, 'the new store is in use, for the same installation')
    screens.board_view(root), screens.runtime_view(root)
    check(OperatorAuth(root).config() == OperatorAuth(root, store=old).config(), 'sign-in moved over')
    ask(root)
    check(checksums(root) == before, 'the old store is unchanged after the switch')

    switch.switch_back(NoServices(root))
    check(runtime.required(root).root == old.root, 'the way back selects the old store')
    check(checksums(root) == before, 'the old store is unchanged after the way back')
    ask(root)
    check((new.path).is_file(), 'the new store is still on disk')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('copy')
    parser.add_argument('--from-backup')
    arguments = parser.parse_args()
    os.umask(0o077)
    rehearse(arguments.copy, arguments.from_backup)
