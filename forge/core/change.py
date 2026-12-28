"""A later version changes the layout of the new store, and the way back from that.

A backup comes first. The change is one SQLite transaction, and so is putting the
backup back. After a kill at any point the same command finishes what it began.
"""
from contextlib import closing, contextmanager
import sqlite3

from ..factory.control import controller_lock
from ..store import db as storage
from ..store import upgrade as schema
from ..store.db import StoreError
from ..store.migration.upgrade import Upgrade
from ..store.runtime import selection
from .store import dated
from .switch import _alone, _idle, _new_place, _stop

DATABASE = 'forge.sqlite3'
WORK = ('runs', 'effects', 'publication_intents', 'publication_steps')  # What Forge did, here and on GitHub.
BEFORE = 'check out the version from before and run bin/forge update --no-pull'


def pending(host):
    """Whether this version has a schema file that the new store does not have yet."""
    chosen = selection(host.root)
    return bool(chosen and chosen[2].core and schema.inspect(Upgrade(host).store())['pending_migrations'])


def change(host, *, update):
    """Stop, back up and change the store, then `update()` starts everything again -> the backup's directory."""
    root = host.root
    with _alone(root):
        with controller_lock(root, timeout=120):  # From here on the running version starts nothing new.
            _idle(host)
            _stop(host)
            try:
                backup = apply(root, Upgrade(host).store())
            except Exception as error:
                raise StoreError('change_failed', f'The store could not be changed ({type(error).__name__}). It is as it was, and '
                                 f'Forge is stopped. Run the same command again, or {BEFORE}') from error
        update()
    return backup


def apply(root, store):
    """Back up and change a store that nothing uses -> the backup's directory, or None when nothing was left to do."""
    found = schema.inspect(store)
    if not found['pending_migrations']:
        return None
    backup = _save(root, store, 'store', found['current_schema'])
    schema.apply(store)
    return backup


def undo(host):
    """Put back the backup from before the latest change. Forge stays stopped until the version from before is checked out.

    -> where the store as it was just now is kept.
    """
    root = host.root
    with _alone(root), controller_lock(root, timeout=120):
        store = Upgrade(host).store()
        now = schema.inspect(store)['current_schema']
        saved = [path for path in (root / 'backups').glob(f'store-*/{DATABASE}') if int(path.parent.name.split('-')[1]) < now]
        if not saved:
            raise StoreError('nothing_to_undo', 'There is no change of this store to undo')
        saved = max(saved, key=lambda path: path.parent.name.split('-', 2)[2])
        _idle(host)
        with _backup(saved, _as_of(store, int(saved.parent.name.split('-')[1]))) as before:
            with schema.connection(store) as db:
                if _worked(before, db):
                    raise StoreError('worked_since', 'Forge has worked since this change. Going back would forget what it did on GitHub. '
                                                     'Nothing was changed. Install a corrected version instead')
            _stop(host)
            kept = _save(root, store, 'undone', now)
            _put_back(before, store)
    return kept


def _as_of(store, count):
    """The same store for a version that has only the first `count` schema files."""
    older = type(store)(store.root)
    older._migration_catalog = store._migration_catalog[:count]
    return older


def _save(root, store, name, count):
    directory = root / 'backups' / dated(f'{name}-{count}')
    _new_place(directory)
    _as_of(store, count).backup(directory / DATABASE)
    return directory


@contextmanager
def _backup(path, store):
    """A backup that is whole and of this store, only read."""
    storage._private(path)
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        try:
            whole = db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        except sqlite3.DatabaseError:
            whole = False
        if not whole:
            raise StoreError('backup_invalid', f'{path} is damaged. Nothing was changed')
        db.row_factory = sqlite3.Row
        store._validate(db)
        yield db


def _worked(before, now):
    """Whether Forge did anything between these two databases, or that cannot be told."""
    for table in WORK:
        columns = ','.join(row['name'] for row in before.execute(f'PRAGMA table_info({table})'))
        try:
            if len({tuple(tuple(row) for row in db.execute(f'SELECT {columns} FROM {table} ORDER BY 1,2')) for db in (before, now)}) > 1:
                return True
        except sqlite3.OperationalError:
            return True
    return False


def _put_back(source, store):
    """SQLite's own copy into the store in use: all of it or nothing."""
    with schema.connection(store, write=True) as target:
        source.backup(target)
