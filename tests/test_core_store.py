"""The new store stands beside the old one and is as strict."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from forge.core import store as core
from forge.factory.control import ControllerBusy, controller_lock
from forge.store import runtime
from forge.store.db import Store, StoreError
from tests.sqlite_fixture import old_store as initialize


class CoreStoreTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def assert_code(self, code, function, *arguments, **values):
        with self.assertRaises(StoreError) as caught:
            function(*arguments, **values)
        self.assertEqual(caught.exception.code, code)

    def names(self):
        return {str(path.relative_to(self.root)) for path in self.root.rglob('*')} - {'.migration-host.lock', 'state-supervisor.lock'}

    def test_both_versions_find_their_own_store(self):
        old = initialize(self.root)
        self.assertIsNone(core.selected(self.root))
        self.assert_code('runtime_unselected', core.required, self.root)
        new = core.create(self.root)
        self.assertEqual((new.root, core.selected(self.root)), (self.root / 'sqlite-v2', new))
        runtime._stores.clear()
        self.assertEqual(runtime.required(self.root).root, new.root)
        self.assert_code('store_exists', core.create, self.root)
        core.deselect(self.root)
        self.assertEqual(runtime.required(self.root).root, old.root)
        self.assertTrue((self.root / 'sqlite-v2/state/forge.sqlite3').is_file())

    def test_a_store_is_never_opened_with_the_other_schema(self):
        new = core.create(self.root)
        self.assert_code('schema_incomplete', Store.open, new.root)
        with tempfile.TemporaryDirectory() as other:
            self.assert_code('schema_newer', core.CoreStore.open, Store.create(Path(other).resolve()).root)

    def test_changed_schema_or_open_permissions_are_refused(self):
        new = core.create(self.root)
        with patch('forge.store.db._migrations', return_value=[(1, '0' * 64, '')]):
            self.assert_code('schema_checksum', core.CoreStore.open, new.root)
        new.path.chmod(0o644)
        self.assert_code('unsafe_permissions', core.CoreStore.open, new.root)

    def test_an_unqualified_sqlite_is_refused(self):
        with patch('forge.store.db.qualified_sqlite', return_value=False):
            self.assert_code('sqlite_unqualified', core.create, self.root)
        self.assertEqual(self.names(), set())

    def test_a_failure_at_any_point_leaves_nothing(self):
        (self.root / 'state').mkdir(mode=0o700)
        real = core.os.rename
        for failing in ('sqlite-v2', 'storage-v2'):
            def rename(source, target):
                if Path(target).name == failing:
                    raise OSError('full')
                real(source, target)
            with patch.object(core.os, 'rename', rename), self.assertRaises(OSError):
                core.create(self.root)
            self.assertEqual(self.names(), {'state'})
        core.create(self.root)

    def test_a_failed_sync_after_selection_leaves_nothing(self):
        real = core.storage._fsync_directory
        def fsync(path):
            if (Path(path) / 'storage-v2').exists():
                raise OSError('full')
            real(path)
        with patch.object(core.storage, '_fsync_directory', fsync), self.assertRaises(OSError):
            core.create(self.root)
        self.assertEqual(self.names(), set())

    def test_a_store_that_cannot_be_read_back_leaves_nothing(self):
        with patch.object(core, 'required', side_effect=OSError('gone')), self.assertRaises(OSError):
            core.create(self.root)
        self.assertEqual(self.names(), set())
        core.create(self.root)

    def test_an_unselected_store_is_never_touched(self):
        new = core.create(self.root)
        with new.write() as db:
            db.execute("INSERT INTO configuration VALUES('runtime.json','instance',1,1,'{}',NULL,1)")
        (self.root / 'state/storage-v2').unlink()
        before = self.names()
        self.assert_code('store_exists', core.create, self.root)
        self.assertEqual(self.names(), before)

    def test_a_staging_folder_left_behind_is_named_and_never_removed(self):
        (self.root / '.core-sqlite-ours').mkdir()
        (self.root / '.core-sqlite-ours/.staging').touch()
        core.create(self.root)
        self.assertTrue((self.root / '.core-sqlite-ours/.staging').is_file())
        self.assertEqual(core.unused(self.root), [self.root / '.core-sqlite-ours'])
        self.assertFalse((self.root / 'sqlite-v2/.staging').exists())

    def test_it_waits_for_a_stopped_supervisor(self):
        with controller_lock(self.root), self.assertRaises(ControllerBusy):
            core.create(self.root)
        self.assertEqual(self.names(), set())

    def test_every_connection_guards_replaced_rows(self):
        with core.create(self.root).write() as db:
            self.assertEqual(db.execute('PRAGMA recursive_triggers').fetchone()[0], 1)


if __name__ == '__main__':
    unittest.main()
