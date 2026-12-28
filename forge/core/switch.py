"""Switch an installation from the old store to the new one, and back.

The old store, its marker and its secrets are only read, until the way back ends
the sign-ins in it. One rename selects the new store. Until then the old version
starts as if nothing had happened, and
after a kill at any point the same command finishes what it began.
"""
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import subprocess
import time

from ..app_access import missing_permissions
from ..factory.control import controller_lock
from ..harnesses.accounts import owner
from ..store import db as storage
from ..store.db import StoreError
from ..store.migration.snapshot import MigrationError, operation_lock
from ..store.migration.upgrade import Upgrade
from ..store.runtime import selection
from .importer import import_locked, old_store, read_old
from .store import DIRECTORY, MARKER as NEW, dated, deselect, set_aside

MARKER, SECRET = 'state/storage', 'state/ui-upstream.secret'
CHECKSUMS, DATABASE = 'checksums.json', 'state/forge.sqlite3'
AGAIN = 'then run the same command again'


def switch(host, *, services, update):
    """Stop, back up, import and select, then `update()` brings everything up on the new store.

    -> the backup, or None when the new store was selected already and only the rest was left.
    One lock is held over all of it. A failure before the selection starts the
    old version's `services` again.
    """
    root = host.root
    with _alone(root):
        if (selection(root) or (None, None, None))[0] == root / 'state' / NEW:
            update()
            return None
        check_old(root)
        check_free(root)
        check_granted(root)
        _idle(host)
        try:
            _stop(host)
            with controller_lock(root):
                _idle(host)  # Something may have started before the services stopped.
                backup = root / 'backups' / dated('old-store')
                back_up(root, backup)
                set_aside(root)
                import_locked(root)
        except BaseException:
            if not os.path.lexists(root / 'state' / NEW):
                host.command('systemctl', '--user', 'start', *services)
            raise
        update()
    return backup


def switch_back(host):
    """Stop, remove the new version's workers and select the old store again.

    The new store is not opened, because it may be the reason to go back, and it
    stays on disk. All of it also happens when its marker is gone already, since
    workers may still run. Everyone is signed out before the old store is selected.
    The services stay stopped until the old version is checked out.
    """
    root = host.root
    with _alone(root):
        check_old(root)
        _stop(host)
        with controller_lock(root):
            remove_workers(host)
            check_old(root)
            try:
                sign_out(root)  # First: once the old store is chosen, its earlier sign-ins would count again.
            except (OSError, sqlite3.Error, StoreError) as error:
                raise StoreError('still_signed_in', 'The earlier sign-ins of the old store could not be ended, so the store in use '
                                                    'was not changed. Run the same command again before you start the old version') from error
            if os.path.lexists(root / 'state' / NEW):
                deselect(root)


def sign_out(root):
    """The only write to the old store: whoever was signed out since the switch must not be signed in again."""
    now = time.time()
    with old_store(root)[0].write() as db:
        db.execute('UPDATE operator_sessions SET revoked_at=? WHERE revoked_at IS NULL', (now,))
        db.execute("UPDATE client_connections SET revoked_at=?,revocation_reason='way_back' WHERE revoked_at IS NULL", (now,))


@contextmanager
def _alone(root):
    """No other command of either version changes this installation meanwhile."""
    storage._private(root, directory=True)
    try:
        with operation_lock(root, '.migration-host.lock'):
            yield
    except MigrationError as error:
        if error.code != 'migration_busy':
            raise
        raise StoreError('busy', f'Another command is changing this installation. Wait until it ends, {AGAIN}') from error


def check_free(root):
    """There is room for the new store. This only looks."""
    if os.path.lexists(root / DIRECTORY) and not set_aside(root, look=True):
        raise StoreError('store_exists', f'{root / DIRECTORY} is a new store that was in use before. Move it away, {AGAIN}')


def check_granted(root):
    """The GitHub App had every permission this version needs when the old version last looked."""
    with read_old(root) as (_, db):
        rows = db.execute("SELECT role,details_json FROM access_role_observations WHERE scope='live'").fetchall()
    seen = {role: json.loads(details).get('permissions') for role, details in rows}
    refresh = f'Choose Refresh access in Settings, which reads the permissions anew, {AGAIN}'
    if seen.get('controller') is None:
        raise StoreError('permissions_unknown', f'Forge does not know which permissions the GitHub App has. Nothing was changed. {refresh}')
    missing = sorted({name for role, granted in seen.items() if granted is not None for name in missing_permissions(role, granted)})
    if missing:
        raise StoreError('permission_missing', f"The GitHub App lacks {', '.join(missing)}, which this version needs. Nothing was changed. "
                                               f'Grant it on GitHub. {refresh}')


def check_old(root):
    """The old store is there, whole, and the one of this installation. It is only read."""
    try:
        with read_old(root) as (_, db):
            whole = db.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
    except sqlite3.DatabaseError:
        whole = False
    if not whole:
        raise StoreError('store_invalid', 'The old store is damaged. Nothing was changed. Restore it from a backup first')


def remove_workers(host):
    """Stop and remove what the new version made for its workers here, and nothing else.

    Both labels must match: this is a worker of Forge, and of this installation.
    """
    mine = ('--filter', 'label=forge.execution', '--filter', 'label=forge.installation=' + owner(host.root))
    try:
        for kind, everything, remove in (('container', ('--all',), ('--force', '--volumes')), ('network', (), ()), ('volume', (), ())):
            def found():
                return host.command('docker', kind, 'ls', *everything, '--quiet', *mine).split()
            for name in found():
                if kind == 'container':
                    host.command('docker', kind, 'stop', '--time', '10', name)
                host.command('docker', kind, 'rm', *remove, name)
            if found():
                raise MigrationError('workers_left')
    except (MigrationError, OSError, subprocess.SubprocessError) as error:
        raise StoreError('workers_left', f'Docker did not remove every worker. Make sure that Docker runs, {AGAIN}') from error


def _stop(host):
    try:
        units = host.units()
        if units:
            host.command('systemctl', '--user', 'stop', *units)
        host.quiet()
    except MigrationError as error:
        raise StoreError('not_stopped', f'A service or a command of Forge still runs ({error}). End it, {AGAIN}') from error


def _idle(host):
    upgrade = Upgrade(host)
    if upgrade.blockers(upgrade.store()):
        raise StoreError('jobs_running', 'Work is still running. Turn Forge off in Settings, wait until no worker is left, '
                                         f'{AGAIN}. Nothing was changed')


# The backup is everything the old version needs to start: a copy of its files at the same places.

def old_files(root):
    """(the old database, every other file the old version needs), as sorted paths under `root`."""
    root = Path(root)
    with read_old(root) as (store, _):
        base = store.root.relative_to(root)
        found = {root / MARKER, store.anchor_path, *(root / 'state').glob('*.secret')}
    for tree in (base / 'credentials', 'credentials', 'state/provider-grants', 'state/factory/job-secrets'):
        found.update(_tree(root / tree))
    for path in found:
        _plain(path)
    return base / DATABASE, sorted(path.relative_to(root) for path in found)


def _tree(directory):
    """Every file below, at any depth. Anything but a private file or folder is refused."""
    if not os.path.lexists(directory):
        return
    _plain(directory, directory=True)
    for path in directory.iterdir():
        if path.is_dir() and not path.is_symlink():
            yield from _tree(path)
        else:
            _plain(path)
            yield path


def _plain(path, directory=False):
    try:
        storage._private(path, directory=directory)
    except StoreError as error:
        raise StoreError('unsafe_permissions', f'{path} is not a plain file or folder that only Forge can read') from error


def back_up(root, backup):
    """Copy the old store of `root` to the new directory `backup` and prove the copy. `root` is only read."""
    root, backup = Path(root), Path(backup)
    database, files = old_files(root)
    _new_place(backup)
    try:
        _folders((backup / database).parent, backup)
        with read_old(root) as (store, _):
            store.backup(backup / database)  # SQLite's own copy, with its integrity check.
        sums = {str(database): checksum(backup / database)}
        for path in files:
            content = (root / path).read_bytes()
            _folders((backup / path).parent, backup)
            storage._new_file(backup / path, content)
            sums[str(path)] = hashlib.sha256(content).hexdigest()
        if old_files(root) != (database, files) or any(checksum(root / path) != sums[str(path)] for path in files):
            raise StoreError('backup_changed', 'A secret changed during the backup. Run the same command again')
        storage._new_file(backup / CHECKSUMS, json.dumps(sums, indent=1, sort_keys=True).encode())
        verify(backup)
        _settle(backup)
    except BaseException:
        shutil.rmtree(backup)
        raise


def verify(backup):
    """The backup holds exactly the files it lists, each as it was recorded, and every secret
    the old version needs -> {path: checksum}."""
    backup = Path(backup)
    found = {str(path.relative_to(backup)) for path in _tree(backup)}
    sums = json.loads((backup / CHECKSUMS).read_text()) if CHECKSUMS in found else {}
    if any(not name or name != str(PurePosixPath(name)) or name.startswith('/') or '..' in PurePosixPath(name).parts for name in sums):
        raise StoreError('backup_invalid', 'The backup names a file outside itself')
    if not {MARKER} < set(sums) or found != {*sums, CHECKSUMS}:
        raise StoreError('backup_invalid', 'The backup does not hold exactly the files it lists')
    for name, expected in sums.items():
        if checksum(backup / name) != expected:
            raise StoreError('backup_invalid', 'A file of the backup does not match its checksum')
    missing = _needed(backup, [name for name in sums if name.endswith('/' + DATABASE)]) - set(sums)
    if missing:
        raise StoreError('secret_missing', 'The old store needs what is not there: ' + ', '.join(sorted(missing)))
    return sums


def _needed(backup, databases):
    """The secrets that the database of the backup refers to, as paths, and the one the operator UI needs.

    A reference that the list of accounts does not know stands for itself, so it counts as missing.
    """
    if len(databases) != 1:
        raise StoreError('backup_invalid', 'The backup must hold one database')
    base = PurePosixPath(databases[0]).parents[1]
    with closing(sqlite3.connect((backup / databases[0]).as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        files = {str(base / row[0]) for row in db.execute(
            'SELECT credential_ref FROM configuration WHERE active=1 AND credential_ref IS NOT NULL '
            'UNION SELECT credential_ref FROM operator_auth_configuration')}
        settings = [row[0] for row in db.execute(
            'SELECT settings_json FROM configuration WHERE active=1 UNION ALL SELECT settings_json FROM setup_instances')]
    names = set(re.findall(r'"(FORGE_SETUP_[A-Z_]+)"', '\n'.join(settings)))
    for account in (account for text in settings for account in json.loads(text).get('provider_pool') or ()):
        names.update(filter(None, (account.get('provider_auth_file_env'), *(account.get('provider_environment') or ()))))
    index = backup / 'credentials/index.json'
    known = json.loads(index.read_text()) if index.is_file() else {}
    known = {name: 'credentials/' + record['name'] for name, record in known.items()}
    return {SECRET, *files, *known.values(), *(known.get(name, name) for name in names)}


def restore(backup, root):
    """Put a backup into a new directory. The old version starts there if it is the path it came from."""
    backup, root = Path(backup), Path(root)
    sums = verify(backup)
    _new_place(root)
    for name, expected in sums.items():
        _folders((root / name).parent, root)
        storage._new_file(root / name, (backup / name).read_bytes())
        if checksum(root / name) != expected:
            raise StoreError('backup_invalid', 'A file of the backup changed while it was read')
    _settle(root)


def checksum(path):
    with open(path, 'rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _new_place(path):
    """A private directory that did not exist, with no link on the way to it."""
    if os.path.lexists(path) or not path.is_absolute() or path.parent.resolve() != path.parent:
        raise StoreError('place_taken', f'{path} must be a full path to a directory that does not exist yet, without links')
    path.parent.mkdir(mode=0o700, exist_ok=True)
    path.mkdir(mode=0o700)


def _folders(path, top):
    for directory in reversed([p for p in (path, *path.parents) if top in p.parents]):
        directory.mkdir(mode=0o700, exist_ok=True)


def _settle(top):
    """Every folder is on disk too, up to the one that holds `top`."""
    for directory in (*(path for path in top.rglob('*') if path.is_dir()), top, top.parent, top.parent.parent):
        storage._fsync_directory(directory)
