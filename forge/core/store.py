"""The new store: <root>/sqlite-v2, selected by <root>/state/storage-v2.

It keeps every rule of forge/store/db.py with its own schema. The old store and
its marker stay as they are, so the old version still starts.
"""
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import tempfile

from ..store import db as storage
from ..store import runtime
from ..store.db import StoreError
from ..store.migration.snapshot import operation_lock

DIRECTORY, MARKER, LABEL = 'sqlite-v2', 'storage-v2', 'forge-sqlite-v2'
_STAGING, _OURS = '.core-sqlite-', '.staging'


class CoreStore(storage.Store):
    core = True
    schema_directory = Path(__file__).parent / 'schema'

    def _configure_connection(self, connection):
        super()._configure_connection(connection)
        # Without it, INSERT OR REPLACE deletes a row past its delete trigger.
        connection.execute('PRAGMA recursive_triggers=ON')
        if connection.execute('PRAGMA recursive_triggers').fetchone()[0] != 1:
            raise StoreError('store_invalid', 'Required SQLite settings could not be enabled')


def selected(root):
    """The new store of this installation, or None before `create`."""
    return runtime.selected(root, core_only=True)


def required(root):
    store = selected(root)
    if store is None:
        raise StoreError('runtime_unselected', 'This installation has no new store yet; create or import it first')
    return store


@contextmanager
def maintenance(root):
    """Nothing else may run or change this installation: neither version's
    supervisor, and no other command that selects a store."""
    from ..factory.control import controller_lock
    storage._private(root, directory=True)
    with operation_lock(root, '.migration-host.lock'), controller_lock(root):
        yield


def dated(name):
    return name + datetime.now(timezone.utc).strftime('-%Y%m%dT%H%M%S.%fZ')


def set_aside(root, *, look=False):
    """Move a store that was made but never selected to a dated name, so another can be made.

    Nothing is deleted, and with `look` nothing is moved. The caller holds
    `maintenance`. A store that was in use may hold work, so a person decides
    about that one.
    """
    directory = Path(root) / DIRECTORY
    if os.path.lexists(Path(root) / 'state' / MARKER) or not (directory / _OURS).is_file():
        return None
    if look:
        return directory
    target = directory.with_name(dated(DIRECTORY + '-unselected'))
    os.rename(directory, target)
    storage._fsync_directory(Path(root))
    return target


def unused(root):
    """What interrupted commands left behind. Nothing reads or removes it; a person may."""
    return sorted(path for name in (_STAGING, DIRECTORY + '-unselected-') for path in Path(root).glob(name + '*'))


def deselect(root):
    """Only the marker goes. The new store is not opened: it may be damaged or gone. The caller holds `maintenance`."""
    root = Path(root)
    with suppress(OSError):
        if not (root / DIRECTORY).is_symlink():
            (root / DIRECTORY / _OURS).unlink()  # It was in use, so it is not a leftover.
    (root / 'state' / MARKER).unlink(missing_ok=True)
    storage._fsync_directory(root / 'state')


def create(root, *, instance_id=None, fill=None):
    """Make and select the new store, all or nothing.

    `fill(store)` completes the store before anyone can see it. When it raises,
    nothing is left behind.
    """
    root = Path(root).absolute()
    with maintenance(root):
        return create_locked(root, instance_id=instance_id, fill=fill)


def create_locked(root, *, instance_id=None, fill=None):
    """`create` for a caller that already holds `maintenance`."""
    marker, destination = root / 'state' / MARKER, root / DIRECTORY
    if os.path.lexists(marker) or os.path.lexists(destination):
        # An unselected store may hold accounts and settings: a person decides.
        raise StoreError('store_exists', 'This installation already has a new store')
    made_state, published = not marker.parent.exists(), False
    staging, pending = Path(tempfile.mkdtemp(prefix=_STAGING, dir=root)), marker.with_name(MARKER + '.pending')
    try:
        storage._new_file(staging / _OURS)
        store = CoreStore.create(staging, instance_id)
        if fill is not None:
            fill(store)
        with store.write() as db:
            db.executemany('INSERT INTO store_metadata VALUES(?,?)',
                           [('runtime_root', str(root)), ('runtime_active', 'true')])
        CoreStore.open(staging)
        marker.parent.mkdir(mode=0o700, exist_ok=True)
        storage._private(marker.parent, directory=True)
        pending.unlink(missing_ok=True)
        os.rename(staging, destination)
        published = True
        storage._fsync_directory(root)
        storage._new_file(pending, f'{LABEL}\n{destination}\n{store.instance_id}\n'.encode())
        os.rename(pending, marker)
        storage._fsync_directory(marker.parent)
        store = required(root)
        (destination / _OURS).unlink()  # From here on it is in use, not a leftover.
        return store
    except BaseException:
        marker.unlink(missing_ok=True)
        pending.unlink(missing_ok=True)
        shutil.rmtree(destination if published else staging)
        if made_state and marker.parent.exists():
            marker.parent.rmdir()
        raise
