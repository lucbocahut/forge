"""The one import: all of it or none, and the old store untouched."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from forge.core import importer
from forge.core.store import selected
from forge.factory.control import ControllerBusy, controller_lock
from forge.operator_auth import OperatorAuth
from forge.store import runtime
from forge.store.db import StoreError
from tests.sqlite_fixture import old_store as initialize

SECRET = 's' * 40


class ImporterTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.old = initialize(self.root)
        self.auth = OperatorAuth(self.root, store=self.old)
        self.auth.configure('https://forge.example.test', 'client', SECRET, [42])
        with self.old.write() as db:
            db.execute("INSERT INTO repositories VALUES(7,'owner/project',1)")
            db.execute("INSERT INTO configuration VALUES('factory.json','instance',1,0,'{\"a\":1}',NULL,1)")
            db.execute("INSERT INTO configuration VALUES('factory.json','instance',2,1,'{\"a\":2}',NULL,2)")
            db.execute("INSERT INTO setup_instances VALUES('live','g7','active','owner','User',?,3)",
                       (json.dumps({'_probe_execution_ids': ['gone'], 'kept': True}),))
            db.execute("INSERT INTO runtime_controls(name,generation,enabled,updated_at) VALUES('factory_paused',4,1,1)")
            db.execute("INSERT INTO runtime_controls(name,cursor,updated_at) VALUES('provider_cursor','x',1)")
            db.execute("INSERT INTO provider_cooldowns VALUES('account','codex','blocked_auth',9,1,NULL)")
            for name, revoked in (('live', None), ('gone', 5)):
                db.execute("INSERT INTO operator_sessions VALUES(?,'42',?,1,1,99,?,NULL,'person')", (name, name, revoked))

    def files(self, *left_out):
        return {str(path.relative_to(self.root)): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in self.root.rglob('*') if path.is_file() and path.name not in ('.migration-host.lock', 'state-supervisor.lock')
                and not path.name.endswith(('-shm', '-wal')) and path.relative_to(self.root).parts[0] not in left_out}

    def rows(self, store, statement):
        with store.read_snapshot() as db:
            return [tuple(row) for row in db.execute(statement)]

    def refused(self, code):
        before = self.files()
        with self.assertRaises(StoreError) as caught:
            importer.import_old(self.root)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(self.files(), before)
        self.assertIsNone(selected(self.root))

    def test_a_repository_that_is_off_needs_a_new_label_later(self):
        with self.old.write() as db:
            db.execute("INSERT INTO repositories VALUES(8,'owner/off',0)")
        self.assertEqual(self.rows(importer.import_old(self.root), 'SELECT repository_id FROM ready_after'), [(8,)])

    def test_it_copies_settings_and_identity_and_no_history(self):
        before = self.files()
        new = importer.import_old(self.root)
        self.assertEqual(new.instance_id, self.old.instance_id)
        for table in ('operator_auth_configuration', 'operator_identities', 'repositories', 'provider_cooldowns'):
            self.assertEqual(self.rows(new, f'SELECT * FROM {table}'), self.rows(self.old, f'SELECT * FROM {table}'))
        self.assertEqual(OperatorAuth(self.root, store=new).config(), self.auth.config())
        self.assertEqual(self.rows(new, "SELECT revision,settings_json FROM configuration WHERE domain='factory.json'"),
                         [(2, '{"a":2}')])
        generation, settings, revision = self.rows(new, 'SELECT generation,settings_json,revision FROM setup_instances')[0]
        self.assertEqual((generation, json.loads(settings), revision), ('g7', {'_probe_execution_ids': [], 'kept': True}, 3))
        self.assertEqual(self.rows(new, 'SELECT id FROM operator_sessions'), [('live',)])
        self.assertEqual(self.rows(new, 'SELECT name,generation,enabled FROM runtime_controls'), [('factory_paused', 4, 1)])
        self.assertEqual(self.rows(new, 'SELECT * FROM operator_audit'), [])
        after = self.files('sqlite-v2')
        after.pop('state/storage-v2')
        self.assertEqual(after, before)
        runtime._stores.clear()
        self.assertEqual(runtime.required(self.root).instance_id, self.old.instance_id)

    def test_an_interrupted_import_leaves_nothing_and_can_run_again(self):
        for error in (KeyboardInterrupt, OSError):
            before = self.files()
            with patch.object(importer, '_secret', side_effect=error), self.assertRaises(error):
                importer.import_old(self.root)
            self.assertEqual(self.files(), before)
            self.assertEqual([path.name for path in self.root.iterdir() if 'v2' in path.name or 'core' in path.name], [])
        importer.import_old(self.root)

    def test_a_missing_or_wrong_secret_stops_the_import(self):
        secret = next((self.old.root / 'credentials').iterdir())
        secret.write_bytes(b'other')
        self.refused('secret_invalid')
        secret.unlink()
        self.refused('store_missing')

    def test_every_secret_the_settings_name_is_copied_or_the_import_stops(self):
        with self.old.write() as db:
            db.execute("INSERT INTO configuration VALUES('host.json','instance',1,1,'{}','credentials/host.secret',1)")
        self.refused('store_missing')
        secret = self.old.root / 'credentials/host.secret'
        secret.touch(0o600)
        secret.write_bytes(b'value')
        new = importer.import_old(self.root)
        self.assertEqual((new.root / 'credentials/host.secret').read_bytes(), b'value')

    def test_nothing_runs_from_the_first_read_to_the_last(self):
        with controller_lock(self.root), self.assertRaises(ControllerBusy):
            importer.import_old(self.root)
        real = importer.read_marker
        def read(marker):
            with self.assertRaises(ControllerBusy), controller_lock(self.root):
                pass
            return real(marker)
        with patch.object(importer, 'read_marker', read):
            importer.import_old(self.root)

    def test_something_that_does_not_fit_stops_the_import(self):
        with self.old.write() as db:
            db.execute("UPDATE setup_instances SET settings_json='[]'")
        with self.assertRaises(TypeError):
            importer.import_old(self.root)
        self.assertIsNone(selected(self.root))
        self.assertFalse((self.root / 'sqlite-v2').exists())

    def test_it_runs_once_and_only_from_a_store_in_use(self):
        with self.old.write() as db:
            db.execute("UPDATE store_metadata SET value='false' WHERE key='runtime_active'")
        self.refused('runtime_inactive')
        with self.old.write() as db:
            db.execute("UPDATE store_metadata SET value='true' WHERE key='runtime_active'")
        importer.import_old(self.root)
        with self.assertRaises(StoreError) as caught:
            importer.import_old(self.root)
        self.assertEqual(caught.exception.code, 'store_exists')


if __name__ == '__main__':
    unittest.main()
