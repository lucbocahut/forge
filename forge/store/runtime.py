"""Explicit runtime selection: every installation runs on its selected SQLite store.

The private, write-once storage marker locates the database and binds its instance
identity. Mutable configuration, progress and authorization live in SQLite.

`selected` is the one place that decides which store an installation uses: the
new core's as soon as its marker exists, the old one before that.
"""
import os
from pathlib import Path
import stat
import threading

from .db import Store, StoreError

_stores = {}
_lock = threading.RLock()


def instance_root(root):
    root = Path(root).absolute()
    return root.parent if root.name == 'setup' else root


def read_marker(marker, label='forge-sqlite-v1'):
    """The marker's lines and file identity, or None when nothing is selected."""
    if not os.path.lexists(marker):
        return None
    info = marker.lstat()
    if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != os.geteuid() or info.st_nlink != 1 or info.st_size > 4096):
        raise StoreError('runtime_selection_invalid', 'Runtime storage selection is not a private regular file')
    fd = os.open(marker, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd) as stream:
        actual = os.fstat(stream.fileno())
        if (actual.st_dev, actual.st_ino) != (info.st_dev, info.st_ino):
            raise StoreError('runtime_selection_changed', 'Runtime storage selection changed during the read')
        value = stream.read(4097).splitlines()
    if (len(value) != 3 or value[0] != label
            or not Path(value[1]).is_absolute() or not value[2] or len(value[2]) > 200):
        raise StoreError('runtime_selection_invalid', 'Runtime storage selection is malformed')
    return value, (str(marker), info.st_dev, info.st_ino, info.st_mtime_ns, tuple(value))


def selection(root):
    """(marker, label, store class) of the store in use, or None. Nothing is opened."""
    from ..core.store import MARKER, LABEL, CoreStore
    state = instance_root(root) / 'state'
    for marker, label, store_class in ((state / MARKER, LABEL, CoreStore), (state / 'storage', 'forge-sqlite-v1', Store)):
        if os.path.lexists(marker):
            return marker, label, store_class
    return None


def selected(root, *, core_only=False):
    """The open store in use, or None. `core_only` never falls back to the old store."""
    root = instance_root(root)
    choice = selection(root)
    if choice is None or core_only and not choice[2].core:
        return None
    marker, label, store_class = choice
    found = read_marker(marker, label)
    if found is None:
        return None
    value, identity = found
    with _lock:
        store = _stores.get(identity)
        if store is None:
            store = store_class.open(value[1])
            if store.instance_id != value[2]:
                raise StoreError('instance_mismatch', 'Selected database does not belong to this instance')
            with store.read_snapshot() as db:
                metadata = dict(db.execute("SELECT key,value FROM store_metadata WHERE key IN ('import_only','runtime_root','runtime_active')"))
            if (metadata.get('import_only') == 'true' or metadata.get('runtime_active') != 'true'
                    or metadata.get('runtime_root') != str(root)):
                raise StoreError('runtime_inactive', 'Database has not completed activation for this installation')
            _stores[identity] = store
        return store


SETUP_REQUIRED = 'No SQLite store is selected for this installation; run bin/forge setup initialize'


def required(root):
    """The selected store; an installation without one has not been initialized."""
    store = selected(root)
    if store is None:
        raise StoreError('runtime_unselected', SETUP_REQUIRED)
    return store


def writable(db):
    if db.execute("SELECT 1 FROM store_metadata WHERE key='import_only' AND value='true'").fetchone():
        raise StoreError('runtime_inactive', 'Staging imports cannot accept runtime changes')


def control_enabled(root, name):
    if name not in {'factory_active', 'onboarding_active', 'factory_paused', 'harness_login_enabled'}:
        raise ValueError('Unknown runtime activation control')
    with required(root).read_snapshot() as db:
        row = db.execute('SELECT enabled FROM runtime_controls WHERE name=?', (name,)).fetchone()
        return bool(row and row[0])
