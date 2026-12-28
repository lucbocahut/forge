import sqlite3
import unittest

from forge.core.people import Actor, is_person


class PeopleTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE operator_identities(login TEXT, enabled INTEGER)')
        self.db.executemany('INSERT INTO operator_identities VALUES(?,?)', [('octo', 1), ('left', 0), ('', 1)])

    def test_who_is_a_person(self):
        for actor in (Actor('octo', 'operator'), Actor('Octo', 'operator'), Actor('new', 'github', 'User', 'write'),
                      Actor('octo', 'github', 'User', 'admin')):
            self.assertTrue(is_person(actor, self.db), actor)
        for actor in (Actor('', 'operator'), Actor('left', 'operator'), Actor('other', 'operator'),
                      Actor('some-bot[bot]', 'operator'), Actor(None, 'github', 'User', 'write'),
                      Actor('octo', 'github', 'Bot', 'admin'), Actor('octo', 'github', 'User', 'read'),
                      Actor('octo', 'github', '', 'write'), Actor('octo', 'agent', 'User', 'admin'), Actor('octo', '', 'User', 'admin')):
            self.assertFalse(is_person(actor, self.db), actor)
        self.assertFalse(is_person(Actor('octo', 'operator')))  # Nothing to look it up in.


if __name__ == '__main__':
    unittest.main()
