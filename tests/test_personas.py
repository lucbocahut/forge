"""Each provider has one stable persona."""
import unittest

from forge.factory.personas import persona


class PersonasTest(unittest.TestCase):
    def test_stable_with_fallback(self):
        self.assertEqual(persona('claude')['name'], 'Ember')
        self.assertEqual(persona('codex')['name'], 'Bolt')
        self.assertEqual(persona('grok')['name'], 'Nova')
        self.assertEqual(persona('mistral')['name'], 'Mistral')
        self.assertEqual(persona(None)['name'], 'Agent')


if __name__ == '__main__': unittest.main()
