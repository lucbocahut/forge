"""Switch an installation from the old store to the new one, and back.

The old store, its marker and its secrets are only read. Until the new store is
selected in one rename, the old version starts as if nothing had happened, so
every step before that may be interrupted and the command run again.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil

from ..store import db as storage
from ..store.db import StoreError
from ..store.migration.upgrade import Upgrade
from ..store.runtime import selection
from .importer import import_locked, old_store
from .store import dated, deselect, maintenance, required, set_aside

MARKER, CHECKSUMS = 'state/storage', 'checksums.json'


def switch(host, *, start):
    """Stop, back up, import, select and start again -> (backup directory, the store moved aside or None).

    `start()` starts the services, on whichever store is selected by then.
    """
    root = host.root
    if selection(root) is None or selection(root)[2].core:
        raise StoreError('store_exists', 'This installation has no old store in use, so there is nothing to switch')
    _idle(host)
    try:
        _stop(host)
        with maintenance(root):
            _idle(host)  # Something may have started before the services stopped.
            backup = back_up(root)
            aside = set_aside(root)
            import_locked(root)
    finally:
        start()
    return backup, aside


def switch_back(host):
    """Stop and select the old store again -> the worker containers the old version does not know.

    The new store stays on disk. The services stay stopped until the old version is checked out.
    """
    store = required(host.root)
    _stop(host)
    with maintenance(host.root):
        with store.read_snapshot() as db:
            left = [row[0] for row in db.execute('SELECT container FROM leases WHERE released_at IS NULL ORDER BY acquired_at')]
        deselect(host.root)
    return left


def _stop(host):
    units = host.units()
    if units:
        host.command('systemctl', '--user', 'stop', *units)
    host.quiet()


def _idle(host):
    upgrade = Upgrade(host)
    if upgrade.blockers(upgrade.store()):
        raise StoreError('jobs_running', 'Work is still running. Turn Forge off in Settings, wait until no worker is left, '
                                         'then run this command again. Nothing was changed')


# The backup is everything the old version needs to start: a copy of its files at the same places.

def old_files(root):
    """The old store's private files, apart from its database, as paths under `root`."""
    root = Path(root)
    store, _ = old_store(root)
    found = {root / MARKER, store.anchor_path}
    for directory in {store.root / 'credentials', root / 'credentials'}:
        if os.path.lexists(directory):
            storage._private(directory, directory=True)
            found.update(path for path in directory.iterdir() if path.is_symlink() or not path.is_dir())
    return store.path.relative_to(root), sorted(path.relative_to(root) for path in found)


def back_up(root):
    """Copy the old store and read the copy back -> its directory. An incomplete backup is not kept."""
    root = Path(root)
    database, files = old_files(root)
    backup = root / 'backups' / dated('old-store')
    _directory(backup.parent, root)
    backup.mkdir(mode=0o700)  # Never into an earlier backup.
    try:
        _directory((backup / database).parent, backup)
        old_store(root)[0].backup(backup / database)  # SQLite's own copy, with its integrity check.
        sums = {str(database): checksum(backup / database)}
        for path in files:
            storage._private(root / path)
            _directory((backup / path).parent, backup)
            content = (root / path).read_bytes()
            storage._new_file(backup / path, content)
            sums[str(path)] = hashlib.sha256(content).hexdigest()
        storage._new_file(backup / CHECKSUMS, json.dumps(sums, indent=1, sort_keys=True).encode())
        verify(backup)
    except BaseException:
        shutil.rmtree(backup)
        raise
    return backup


def verify(backup):
    """Every file of a backup is there and as it was recorded -> {path: checksum}."""
    sums = json.loads((Path(backup) / CHECKSUMS).read_text())
    for name, expected in sums.items():
        path = Path(backup) / name
        storage._private(path)
        if checksum(path) != expected:
            raise StoreError('backup_invalid', 'A file of the backup does not match its checksum')
    return sums


def restore(backup, root):
    """Put a backup into an empty place. The old version starts there if it is the path it came from."""
    root = Path(root)
    sums = verify(backup)
    if any(os.path.lexists(root / name) for name in sums):
        raise StoreError('store_exists', 'There already is a store in that place')
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in sums:
        _directory((root / name).parent, root)
        storage._new_file(root / name, (Path(backup) / name).read_bytes())


def checksum(path):
    with open(path, 'rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _directory(path, top):
    """A private directory and its parents below `top`."""
    missing = [p for p in (path, *path.parents) if top in p.parents and not p.exists()]
    for directory in reversed(missing):
        directory.mkdir(mode=0o700)
