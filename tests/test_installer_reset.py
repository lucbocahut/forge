import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from forge import install_reset, host_update
from forge.onboarding import Onboarding
from forge_client.contracts import SetupError
from tests.sqlite_fixture import selected_store

INTENT = {'id': 'a' * 32, 'name': 'Anvil', 'revision': 'b' * 40}


class DrainTests(unittest.TestCase):
    def test_identity_client_rotation_invalidates_reset_without_changing_authorization_epoch(self):
        from forge.operator_auth import OperatorAuth
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); store = selected_store(root)
            Onboarding(root).read()
            auth = OperatorAuth(root)
            secrets = ('first-client-secret-' + 'a' * 24, 'second-client-secret-' + 'b' * 24,
                       'third-client-secret-' + 'c' * 24)
            auth.configure('https://anvil.example', 'original-client', secrets[0], [7])
            units = root / '.config/systemd/user'
            record = Mock(data={'managed': {str(units / (name + '.service')): 'hash' for name in host_update.SERVICES}})
            with patch.object(install_reset, 'Record', return_value=record), \
                 patch.object(install_reset, 'source_revision', return_value='a' * 40), \
                 patch.object(Path, 'home', return_value=root):
                before = install_reset.inspect(root)
                with store.read_snapshot() as db:
                    epoch = db.execute('SELECT authorization_epoch FROM operator_auth_configuration').fetchone()[0]
                self.assertEqual(auth.rotate_client('replacement-client', secrets[1])['status'], 'rotated')
                after = install_reset.inspect(root)
                with store.read_snapshot() as db:
                    self.assertEqual(db.execute('SELECT authorization_epoch FROM operator_auth_configuration').fetchone()[0], epoch)
                self.assertEqual(after['setup_revision'], before['setup_revision'])
                self.assertNotEqual(after['setup_fingerprint'], before['setup_fingerprint'])
                # Secret-only rotation must also fence an old plan.
                auth.rotate_client('replacement-client', secrets[2])
                rotated_secret = install_reset.inspect(root)
                self.assertNotEqual(rotated_secret['setup_fingerprint'], after['setup_fingerprint'])
                # Replaying the exact identity does not invalidate a current plan.
                self.assertEqual(auth.rotate_client('replacement-client', secrets[2])['status'], 'unchanged')
                self.assertEqual(install_reset.inspect(root)['setup_fingerprint'], rotated_secret['setup_fingerprint'])
                for secret in secrets:
                    self.assertNotIn(secret, json.dumps(rotated_secret))

    def test_inspect_fingerprint_changes_with_setup_or_active_configuration(self):
        from forge.store.configuration import Configuration
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); store = selected_store(root)
            setup = Onboarding(root); setup.read()
            units = root / '.config/systemd/user'
            record = Mock(data={'managed': {str(units / (name + '.service')): 'hash' for name in host_update.SERVICES}})
            with patch.object(install_reset, 'Record', return_value=record), \
                 patch.object(install_reset, 'source_revision', return_value='a' * 40), \
                 patch.object(Path, 'home', return_value=root):
                first = install_reset.inspect(root)
                with setup.store.transaction() as data: data['error'] = 'new operator work'
                second = install_reset.inspect(root)
                self.assertGreater(second['setup_revision'], first['setup_revision'])
                self.assertNotEqual(second['setup_fingerprint'], first['setup_fingerprint'])
                Configuration(store).replace('runtime.json', {'enabled': False}, expected_revision=0)
                third = install_reset.inspect(root)
                self.assertEqual(third['setup_revision'], second['setup_revision'])
                self.assertNotEqual(third['setup_fingerprint'], second['setup_fingerprint'])

    def test_queue_uses_existing_reset_fence_and_wrong_instance_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); store = selected_store(root)
            setup = Onboarding(root); state = setup.read()
            with patch.object(install_reset, 'inspect', return_value={'phase': 'resetting'}):
                with self.assertRaises(SetupError):
                    install_reset.drain(root, 'another-store', state['generation'])
                self.assertEqual(setup.read()['phase'], 'setup')
                install_reset.drain(root, store.instance_id, state['generation'])
                self.assertEqual(setup.read()['phase'], 'resetting')
                operation = setup.read()['operation']['id']
                install_reset.drain(root, store.instance_id, state['generation'])
                self.assertEqual(setup.read()['operation']['id'], operation)


if __name__ == '__main__':
    unittest.main()
