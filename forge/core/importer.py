"""One explicit import from the old store: settings and identity, no history.

The old store is opened read-only. Either everything below is copied, or the
import stops and leaves nothing behind.
"""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import time

from ..store import db as storage
from ..store.canonical import _json
from ..store.db import Store, StoreError
from ..store.runtime import read_marker
from .store import DIRECTORY, create_locked, maintenance

# Table -> which rows. Only what still counts today; columns are copied by name.
KEPT = {
    'repositories': '',
    'configuration': 'WHERE active=1',
    'runtime_controls': "WHERE name IN ('factory_active','onboarding_active','factory_paused','harness_login_enabled')",
    'setup_instances': '',
    'access_role_observations': '',
    'access_repository_observations': '',
    'repository_setup_observations': '',
    'provider_cooldowns': '',
    'provider_observations': "WHERE id LIKE 'login-check:%'",
    'operator_auth_configuration': '',
    'operator_identities': '',
    'operator_sessions': 'WHERE revoked_at IS NULL',
    'client_connections': 'WHERE revoked_at IS NULL',
    'consumed_refresh_tokens': 'WHERE connection_id IN (SELECT id FROM client_connections WHERE revoked_at IS NULL)',
}


def import_old(root):
    """Make the new store from the installation's old one -> CoreStore.

    Nothing may run meanwhile: the lock is held from before the first read.
    """
    root = Path(root).absolute()
    with maintenance(root):
        return import_locked(root)


def import_locked(root):
    """`import_old` for a caller that already holds `maintenance`."""
    with read_old(root) as (old, source):
        return create_locked(root, instance_id=old.instance_id, fill=lambda new: _copy(source, old.root, new))


@contextmanager
def read_old(root):
    """(the old store, a read-only connection to it), once it is proven to be the one this installation uses."""
    old, instance_id = old_store(root)
    with old.read_snapshot() as source:
        metadata = dict(source.execute('SELECT key,value FROM store_metadata'))
        if (metadata.get('runtime_root'), metadata.get('runtime_active')) != (str(root), 'true') \
                or metadata.get('import_only') == 'true':
            raise StoreError('runtime_inactive', 'The old store is not in use by this installation')
        if old.instance_id != instance_id:
            raise StoreError('instance_mismatch', 'The old store does not belong to this installation')
        yield old, source


def old_store(root):
    """(the old store, the instance it must belong to). It is only ever read here."""
    root = Path(root)
    found = read_marker(root / 'state/storage')
    if found is None:
        raise StoreError('runtime_unselected', 'There is no old store to import')
    _, directory, instance_id = found[0]
    old, new = Path(directory).resolve(), (root / DIRECTORY).resolve()
    if old == new or old in new.parents or new in old.parents:
        raise StoreError('store_overlap', 'The old store lies where the new one belongs. Nothing was changed')
    return Store(directory), instance_id  # Not Store.open: that opens the database for writing.


def _copy(source, directory, new):
    with new.write() as target:
        for table, rows in KEPT.items():
            for row in source.execute(f'SELECT * FROM {table} {rows}'):
                values = dict(row)
                if table == 'provider_cooldowns':
                    values['source_job_id'] = None
                if table == 'setup_instances':
                    values['settings_json'] = _json({**json.loads(values['settings_json']), '_probe_execution_ids': []})
                target.execute(f"INSERT INTO {table}({','.join(values)}) VALUES({','.join('?' * len(values))})",
                               tuple(values.values()))
        target.execute('INSERT INTO ready_after SELECT id,? FROM repositories WHERE enabled=0', (time.time(),))
    # Only sign-in records the digest of its file; another file must at least be there.
    secrets = {row[0]: None for row in source.execute(
        'SELECT credential_ref FROM configuration WHERE active=1 AND credential_ref IS NOT NULL')}
    secrets.update(map(tuple, source.execute('SELECT credential_ref,credential_digest FROM operator_auth_configuration')))
    for reference, digest in secrets.items():
        _secret(directory, new.root, reference, digest)


def _secret(old, new, reference, digest):
    path = old / reference
    if path.parent != old / 'credentials':
        raise StoreError('secret_invalid', 'A secret is not where it should be')
    storage._private(path.parent, directory=True)
    storage._private(path)
    raw = path.read_bytes()
    if digest is not None and hashlib.sha256(raw).hexdigest() != digest:
        raise StoreError('secret_invalid', 'The sign-in secret does not match its record')
    (new / 'credentials').mkdir(mode=0o700, exist_ok=True)
    storage._new_file(new / reference, raw)
    storage._fsync_directory(new / 'credentials')
    storage._fsync_directory(new)
