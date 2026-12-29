from pathlib import Path
import unittest


class RunnerContextTests(unittest.TestCase):
    def test_runner_context_contains_runtime_startup_and_build_helper(self):
        root = Path(__file__).resolve().parents[1]
        rules = (root / '.dockerignore').read_text().splitlines()
        # These files are needed after COPY: Docker's successful source tests
        # cannot reveal that an allowlisted build context omitted them.
        for filename in ('forge/factory/startup.py', 'forge/harnesses/claude/prepare_launch.py',
                         'forge/store/sqlite.json', 'deploy/runner/build_sqlite.py'):
            self.assertIn('!' + filename, rules)
            self.assertTrue((root / filename).is_file())


if __name__ == '__main__':
    unittest.main()
