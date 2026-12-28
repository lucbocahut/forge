import unittest

from forge.core.people import Actor, is_person


class PeopleTests(unittest.TestCase):
    def test_who_is_a_person(self):
        for actor in (Actor('octo', 'operator'), Actor('octo', 'github', 'User', 'write'),
                      Actor('octo', 'github', 'User', 'admin')):
            self.assertTrue(is_person(actor), actor)
        for actor in (Actor('', 'operator'), Actor(None, 'github', 'User', 'write'), Actor('octo', 'github', 'Bot', 'admin'),
                      Actor('octo', 'github', 'User', 'read'), Actor('octo', 'github', '', 'write'),
                      Actor('octo', 'agent', 'User', 'admin'), Actor('octo', '', 'User', 'admin')):
            self.assertFalse(is_person(actor), actor)


if __name__ == '__main__':
    unittest.main()
