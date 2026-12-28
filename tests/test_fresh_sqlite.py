import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from forge.store.db import StoreError
from forge.store.fresh import initialize
from forge.store.runtime import selected


class FreshSQLiteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def test_new_store_is_selected_before_setup_and_repeated_calls_preserve_identity(self):
        first = initialize(self.root)
        self.assertIs(first, selected(self.root))
        from forge.onboarding import Onboarding
        view = Onboarding(self.root).view()
        self.assertEqual(view['phase'], 'setup')
        again = initialize(self.root)
        self.assertEqual(first.instance_id, again.instance_id)
        self.assertEqual(Onboarding(self.root).view()['generation'], view['generation'])
        self.assertFalse((self.root/'state/onboarding/setup.json').exists())

    def test_existing_legacy_data_is_never_replaced(self):
        path = self.root/'factory.json'
        path.write_text('{"existing":true}')
        with self.assertRaises(StoreError) as error:
            initialize(self.root)
        self.assertEqual(error.exception.code, 'existing_runtime')
        self.assertEqual(path.read_text(), '{"existing":true}')
        self.assertFalse((self.root/'sqlite-v2').exists())

    def test_a_fresh_installation_has_only_the_new_store(self):
        self.assertTrue(initialize(self.root).core)
        self.assertFalse((self.root/'sqlite').exists())
        self.assertFalse((self.root/'state/storage').exists())
        self.assertTrue((self.root/'state/storage-v2').is_file())

    def test_a_crash_before_the_selection_is_moved_aside_and_made_again(self):
        # A crash runs no cleanup, so the interrupted steps are left as they were.
        with patch('forge.core.store.shutil.rmtree'), patch('forge.core.store.os.rename', side_effect=self.until_the_marker):
            with self.assertRaises(OSError):
                initialize(self.root)
        self.assertIsNone(selected(self.root))
        self.assertTrue(initialize(self.root).core)
        self.assertEqual(len(list(self.root.glob('sqlite-v2-unselected-*'))), 1)

    @staticmethod
    def until_the_marker(source, target, rename=os.rename):
        if Path(target).name == 'storage-v2':
            raise OSError('connection lost')
        return rename(source, target)
