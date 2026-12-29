import copy
import unittest

from forge.app_access import shared_app
from forge.settings import ROLES, retired_for, validate
from tests.test_settings import configured


class SingleAppValidationTests(unittest.TestCase):
    def test_every_role_may_share_the_controller_connection(self):
        config = configured()
        config['connections'] = {role: copy.deepcopy(config['connections']['controller']) for role in ROLES}
        validate(config)
        self.assertEqual(shared_app(config['connections']), config['connections']['controller'])

    def test_partial_sharing_with_controller_is_a_resumable_state(self):
        config = configured()
        config['connections']['build'] = copy.deepcopy(config['connections']['controller'])
        validate(config)
        self.assertIsNone(shared_app(config['connections']))

    def test_sharing_any_app_but_the_controller_or_a_different_installation_is_refused(self):
        config = configured()
        config['connections']['review'] = copy.deepcopy(config['connections']['build'])
        with self.assertRaisesRegex(ValueError, 'one Forge App'):
            validate(config)
        config = configured()
        config['connections']['build'] = {**config['connections']['controller'], 'installation_id': 999}
        with self.assertRaisesRegex(ValueError, 'one Forge App'):
            validate(config)

    def test_retired_apps_are_history_never_active(self):
        config = configured()
        config['retired_apps'] = [{'app_id': 77, 'slug': 'forge-review', 'roles': ['review'], 'retired_at': 1}]
        validate(config)
        self.assertEqual([row['app_id'] for row in retired_for(config, 'review')], [77])
        self.assertEqual(retired_for(config, 'audit'), [])
        config['retired_apps'][0]['app_id'] = config['connections']['build']['app_id']
        with self.assertRaisesRegex(ValueError, 'retired App'):
            validate(config)
        config['retired_apps'] = [{'app_id': 77, 'slug': 'x', 'roles': ['steward'], 'retired_at': 1}]
        with self.assertRaises(ValueError):
            validate(config)


if __name__ == '__main__':
    unittest.main()
