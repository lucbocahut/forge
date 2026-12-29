"""Exercise the local administrator/remote App boundary without network access."""
import unittest

from forge_client.contracts import SetupError, validate_branch

SECRET = 'synthetic-operator-credential-not-for-forge'


class ContractTests(unittest.TestCase):
    def test_branch_patterns_and_bad_identifiers_are_rejected(self):
        from forge_client.contracts import repository
        for name in ('//github.com/evil', 'owner/repo?x=1', 'owner/repo/../../other', 'o/..'):
            with self.assertRaises(SetupError): repository({'id': 1, 'name': name})
        for identifier in (True, 0, -1, 2**53, '1'):
            with self.assertRaises(SetupError): repository({'id': identifier, 'name': 'o/r'})
        for branch in ('*', 'a[bc]', 'a\nb', '../main', ''):
            with self.assertRaises(SetupError): validate_branch(branch)


if __name__ == '__main__': unittest.main()
