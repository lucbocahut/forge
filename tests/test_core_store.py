"""The new store stands beside the old one and is as strict."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from forge.core import store as core
from forge.store import runtime
from forge.store.db import Store, StoreError
from forge.store.fresh import initialize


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
        return {str(path.relative_to(self.root)) for path in self.root.rglob('*')} - {'.migration-host.lock'}

    def test_both_versions_find_their_own_store(self):
        old = initialize(self.root)
        self.assertIsNone(core.selected(self.root))
        self.assert_code('runtime_unselected', core.required, self.root)
        new = core.create(self.root)
        self.assertEqual((new.root, core.selected(self.root)), (self.root / 'sqlite-v2', new))
        runtime._stores.clear()
        self.assertEqual(runtime.required(self.root).root, old.root)
        self.assertEqual(initialize(self.root).instance_id, old.instance_id)
        self.assert_code('store_exists', core.create, self.root)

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

    def test_a_power_cut_before_selection_is_made_good_but_work_is_kept(self):
        new = core.create(self.root)
        (self.root / 'state/storage-v2').unlink()
        (self.root / '.core-sqlite-left').mkdir()
        again = core.create(self.root)
        self.assertNotEqual(again.instance_id, new.instance_id)
        self.assertFalse((self.root / '.core-sqlite-left').exists())
        with again.write() as db:
            db.execute("INSERT INTO repositories VALUES(7,'owner/project',1)")
            db.execute("INSERT INTO works(id,repository_id,goal,risk,state,scope_hash,base_branch,position,created_at,"
                       "moved_at,moved_why) VALUES('w',7,'G','low','planned',?,'main',1,1,1,'Planned')", ('0' * 64,))
        (self.root / 'state/storage-v2').unlink()
        self.assert_code('store_exists', core.create, self.root)


if __name__ == '__main__':
    unittest.main()
