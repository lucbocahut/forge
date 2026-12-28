"""The new store: <root>/sqlite-v2, selected by <root>/state/storage-v2.

It keeps every rule of forge/store/db.py with its own schema. The old store and
its marker stay as they are, so the old version still starts.
"""
import os
from pathlib import Path
import shutil
import tempfile

from ..store import db as storage
from ..store import runtime
from ..store.db import StoreError
from ..store.migration.snapshot import operation_lock

DIRECTORY, MARKER, LABEL = 'sqlite-v2', 'storage-v2', 'forge-sqlite-v2'
_STAGING = '.core-sqlite-'


class CoreStore(storage.Store):
    schema_directory = Path(__file__).parent / 'schema'


def selected(root):
    """The new store of this installation, or None before `create`."""
    return runtime.selected(root, name=MARKER, label=LABEL, store_class=CoreStore)


def required(root):
    store = selected(root)
    if store is None:
        raise StoreError('runtime_unselected', 'This installation has no new store yet; create or import it first')
    return store


def create(root, *, instance_id=None, fill=None):
    """Make and select the new store, all or nothing.

    `fill(store)` completes the store before anyone can see it. When it raises,
    nothing is left behind.
    """
    root = Path(root).absolute()
    storage._private(root, directory=True)
    with operation_lock(root, '.migration-host.lock'):
        marker, destination = root / 'state' / MARKER, root / DIRECTORY
        if os.path.lexists(marker):
            raise StoreError('store_exists', 'This installation already has its new store')
        for leftover in root.glob(_STAGING + '*'):
            shutil.rmtree(leftover)
        if os.path.lexists(destination):
            _discard_unselected(destination)
        made_state = not marker.parent.exists()
        staging = Path(tempfile.mkdtemp(prefix=_STAGING, dir=root))
        pending = marker.with_name(MARKER + '.pending')
        try:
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
            storage._fsync_directory(root)
            storage._new_file(pending, f'{LABEL}\n{destination}\n{store.instance_id}\n'.encode())
            os.rename(pending, marker)
        except BaseException:
            pending.unlink(missing_ok=True)
            marker.unlink(missing_ok=True)
            shutil.rmtree(staging, ignore_errors=True)
            shutil.rmtree(destination, ignore_errors=True)
            if made_state and marker.parent.exists():
                marker.parent.rmdir()
            raise
        storage._fsync_directory(marker.parent)
    return required(root)


def _discard_unselected(destination):
    """A power cut before selection leaves a store nobody used. Never one with work."""
    with CoreStore(destination).read_snapshot() as db:
        if db.execute('SELECT 1 FROM works').fetchone():
            raise StoreError('store_exists', 'An unselected store holds work; explicit recovery is required')
    shutil.rmtree(destination)
