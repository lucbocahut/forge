"""A later version changes the layout of the new store.

A backup comes first, and the change is one SQLite transaction. After a kill at
any point the same command finishes what it began. docs/installation.md says how
to go back by hand.
"""
from ..factory.control import controller_lock
from ..store import upgrade as schema
from ..store.db import StoreError
from ..store.migration.upgrade import Upgrade
from ..store.runtime import selection
from .store import dated
from .switch import _alone, _idle, _new_place, _stop


def change(host, *, prepare, update):
    """Every `bin/forge update`: change the new store when this version has a schema file that it lacks,
    then `update()` -> the backup's directory, or None when nothing had to change.

    One lock is held over all of it, so what is found here stays true until the services run.
    """
    root, backup = host.root, None
    with _alone(root):
        chosen = selection(root)
        if chosen and chosen[2].core and schema.inspect(Upgrade(host).store())['pending_migrations']:
            prepare()
            with controller_lock(root, timeout=120):  # From here on the running version starts nothing new.
                _idle(host)
                _stop(host)
                try:
                    backup = apply(root, Upgrade(host).store())
                except Exception as error:
                    raise StoreError('change_failed', f'The store could not be changed ({type(error).__name__}). It is as it was, and Forge is '
                                     'stopped. Run the same command again, or check out the version from before and run '
                                     'bin/forge update --no-pull') from error
        update()
    return backup


def apply(root, store):
    """Back up and change a store that nothing uses -> the backup's directory, or None when nothing was left to do."""
    found = schema.inspect(store)
    if not found['pending_migrations']:
        return None
    backup = _save(root, store, found['current_schema'])
    schema.apply(store)
    return backup


def _save(root, store, count):
    """A verified copy, checked as the version that has only the first `count` schema files would check it."""
    older = type(store)(store.root)
    older._migration_catalog = store._migration_catalog[:count]
    directory = root / 'backups' / dated(f'store-{count}')
    _new_place(directory)
    older.backup(directory / 'forge.sqlite3')
    return directory
