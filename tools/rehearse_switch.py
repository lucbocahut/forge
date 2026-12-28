#!/usr/bin/env python3
"""Rehearse the switch to the new store, and the way back, on a restored backup.

    python3 tools/rehearse_switch.py --make-backup ROOT NEW_DIR
    python3 tools/rehearse_switch.py --from-backup BACKUP NEW_DIR --old-source CHECKOUT

The first command only reads the installation in ROOT, which may be running, and
writes a backup of it to NEW_DIR. The second restores a backup into NEW_DIR and
switches that copy there and back. CHECKOUT holds the version from before the
switch; it is started on the copy at the end. NEW_DIR must not exist yet.
Nothing is printed but steps and counts, no service or container is touched and
nothing uses the network. Exit status 0 means that all of it worked.
"""
import argparse
import hashlib
import http.client
import json
import os
import secrets
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))

from forge.core import screens, switch  # noqa: E402
from forge.core.importer import read_old  # noqa: E402
from forge.operator_auth import SESSION_COOKIE, OperatorAuth, digest  # noqa: E402
from forge.status_api import upstream_secret  # noqa: E402
from forge.store.db import StoreError  # noqa: E402
from forge.store import runtime  # noqa: E402

SECRET = switch.SECRET
# The real handler and server of either version, without the thread that asks GitHub for repositories.
SERVE = '''import socket, sys
def refuse(*_):
    raise OSError('A rehearsal has no network')
socket.socket.connect = socket.socket.connect_ex = socket.getaddrinfo = refuse
socket.getfqdn = str  # The server would look up its own name.
from forge import status_api
status_api.UPSTREAM_SECRET = status_api.upstream_secret(sys.argv[1])
with status_api.StatusServer(('127.0.0.1', 0), status_api.H) as server:
    print(server.server_address[1], flush=True)
    server.serve_forever()
'''


class NoServices:
    """A copy has no services and no containers, so there is nothing to stop, start or remove."""
    def __init__(self, root):
        self.root = root

    def units(self):
        return []

    def quiet(self):
        pass

    def command(self, *arguments):
        return ''


def adopt(root):
    """Make the restored copy believe it lives here: the database and the marker both name their directory."""
    marker, (database,) = root / switch.MARKER, root.rglob(switch.DATABASE)
    label, _, instance = marker.read_text().splitlines()
    db = sqlite3.connect(database.as_uri() + '?mode=rw', uri=True)
    try:
        with db:
            db.execute("UPDATE store_metadata SET value=? WHERE key='runtime_root'", (str(root),))
        db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    finally:
        db.close()
    marker.write_text(f'{label}\n{database.parents[1]}\n{instance}\n')


def checksums(root):
    database, files = switch.old_files(root)
    return {str(path): switch.checksum(root / path) for path in (database, *files)}


SIGNED_IN = ('operator_sessions', 'client_connections')


def contents(root):
    """A digest of every table of the old store, without when and why someone was signed out."""
    found = {}
    with read_old(root) as (_, db):
        for table in [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]:
            rows = [{key: row[key] for key in row.keys() if table not in SIGNED_IN or key not in ('revoked_at', 'revocation_reason')}
                    for row in db.execute(f'SELECT * FROM "{table}"')]
            found[table] = hashlib.sha256('\n'.join(sorted(map(repr, rows))).encode()).hexdigest()
    return found


def signed_in(root):
    with read_old(root) as (_, db):
        return sum(db.execute(f'SELECT count(*) FROM {table} WHERE revoked_at IS NULL').fetchone()[0] for table in SIGNED_IN)


def sign_in(root):
    """The cookie of a new session in the store that this copy uses."""
    token = secrets.token_urlsafe(32)
    with runtime.required(root).write() as db:
        made = db.execute('INSERT INTO operator_sessions(id,operator_id,token_hash,authorization_epoch,created_at,expires_at,csrf,operator_login) '
                          'SELECT ?,id,?,authorization_epoch,?,?,?,login FROM operator_identities WHERE enabled=1 LIMIT 1',
                          (digest(token), digest(token), time.time(), time.time() + 600, secrets.token_urlsafe(32))).rowcount
    check(made == 1, 'an operator can sign in')
    return SESSION_COOKIE + '=' + token


def ask(root, source, version):
    """Start the status API of the checkout `source` on this copy and ask it as the operator UI does."""
    environment = {**{key: value for key, value in os.environ.items() if not key.startswith('FORGE_')},
                   'PYTHONPATH': str(source), 'FORGE_ROOT': str(root)}
    with subprocess.Popen([sys.executable, '-c', SERVE, str(root / SECRET)], env=environment, cwd=source,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as process:
        try:
            port = process.stdout.readline().strip()
            check(port.isdigit(), f'the {version} version starts')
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
                  f'the {version} version gives a real answer')
            check(get('/api/auth/session', Host='elsewhere.example')[0] == 403, 'it refuses another host name')
            check(get('/api/runtime')[0] == 401, 'it shows nothing to someone who is not signed in')
            if config:
                status, body = get('/api/repositories', Cookie=sign_in(root))
                check(status == 200 and json.loads(body)['ok'] is True, f'the {version} version shows the repositories to a signed-in operator')
        finally:
            process.terminate()


def check(passed, what):
    print(('ok: ' if passed else 'FAILED: ') + what, flush=True)
    if not passed:
        raise SystemExit(1)


def make_backup(root, backup):
    root, backup = Path(root).absolute(), Path(backup).absolute()
    if root == backup or root in backup.parents:
        raise SystemExit('Put the backup outside the installation, which is only read')
    switch.back_up(root, backup)
    check(True, f'a verified backup of {len(switch.verify(backup))} files was made')
    try:
        switch.check_free(root)
        switch.check_granted(root)
    except StoreError as error:
        check(False, f'the switch will refuse: {error}')
    check(True, 'there is room for the new store, and the GitHub App was not seen without a permission it needs')


def rehearse(root, backup, old_source):
    root, old_source = Path(root).absolute(), Path(old_source).resolve()
    if runtime.instance_root(root) != root:
        raise SystemExit(f'A directory called {root.name} belongs to the installation around it. Choose another name')
    if not (old_source / 'forge/status_api.py').is_file() or (old_source / 'forge/core/switch.py').exists():
        raise SystemExit('--old-source must be a checkout of the version from before the switch')
    commit = subprocess.run(['git', '-C', str(old_source), 'describe', '--always', '--dirty', '--abbrev=40', '--exclude', '*'],
                            capture_output=True, text=True).stdout.strip()
    print('the old version is commit ' + (commit or 'unknown'), flush=True)
    switch.restore(backup, root)
    check(True, 'the backup is complete and restored')
    adopt(root)
    old = runtime.required(root)
    check(not old.core, 'the old store opens')
    if OperatorAuth(root).config():
        sign_in(root)
    before, tables = checksums(root), contents(root)

    saved = switch.switch(NoServices(root), services=[], update=lambda: None)
    check(len(switch.verify(saved)) == len(before), f'the switch made a verified backup of {len(before)} files')
    new = runtime.required(root)
    check(new.core and new.instance_id == old.instance_id, 'the new store is in use, for the same installation')
    screens.board_view(root), screens.runtime_view(root)
    check(OperatorAuth(root).config() == OperatorAuth(root, store=old).config(), 'sign-in moved over')
    ask(root, SOURCE, 'new')
    check(checksums(root) == before, 'the old store is unchanged after the switch')

    switch.switch_back(NoServices(root))
    check(runtime.required(root).root == old.root, 'the way back selects the old store')
    after = checksums(root)
    changed = {name for name in before | after if before.get(name) != after.get(name)}
    check(all(name.endswith(switch.DATABASE) for name in changed) and contents(root) == tables,
          'after the way back only the sign-ins of the old store differ')
    check(signed_in(root) == 0, 'everyone must sign in again')
    ask(root, old_source, 'old')
    check(new.path.is_file(), 'the new store is still on disk')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('new_dir')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--make-backup', metavar='ROOT')
    mode.add_argument('--from-backup', metavar='BACKUP')
    parser.add_argument('--old-source', metavar='CHECKOUT')
    arguments = parser.parse_args()
    if bool(arguments.from_backup) != bool(arguments.old_source):
        parser.error('--from-backup and --old-source belong together')
    os.umask(0o077)
    if arguments.make_backup:
        make_backup(arguments.make_backup, arguments.new_dir)
    else:
        rehearse(arguments.new_dir, arguments.from_backup, arguments.old_source)
