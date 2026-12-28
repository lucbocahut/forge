"""Shared fixture: a selected SQLite store under a runtime root."""
from pathlib import Path

from forge.store.db import Store


def old_store(root):
    """The store of the old core where an installation keeps it: <root>/sqlite."""
    root = Path(root).absolute()
    (root / 'state').mkdir(mode=0o700, exist_ok=True)
    return selected_store(root, directory=root / 'sqlite')


def selected_store(root, instance_id=None, directory=None):
    store = Store.create(directory or root, instance_id)
    with store.write() as db:
        db.executemany('INSERT INTO store_metadata VALUES(?,?)', [('runtime_root', str(root)), ('runtime_active', 'true')])
    marker = Path(root) / 'state/storage'
    marker.write_text('forge-sqlite-v1\n' + str(store.root) + '\n' + store.instance_id + '\n')
    marker.chmod(0o600)
    return store
