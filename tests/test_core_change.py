"""A later version changes the layout of the new store: `bin/forge update`, a kill in the middle, and the way back.

The second schema file here is only a test. It lives in a temporary folder.
"""
import contextlib
import io
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from forge import host_setup
from forge.core import change, store as core, switch
from forge.core.store import CoreStore
from forge.store import db as storage, runtime
from forge.store.db import StoreError
from forge.store.migration.upgrade import Upgrade
from tests.test_core_switch import Host as Services, Interrupted

GOOD = 'CREATE TABLE later (value TEXT) STRICT;\nINSERT INTO later SELECT full_name FROM repositories;\n'
BAD = GOOD + 'INSERT INTO nowhere VALUES(1);\n'


class Host(Services):
    source = Path('/nowhere')

    def identity(self):
        return 'a' * 40


class ChangeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.root, self.schema = self.base / 'live', self.base / 'schema'
        self.root.mkdir(mode=0o700)
        shutil.copytree(CoreStore.schema_directory, self.schema)
        self.fill(core.create(self.root))
        self.host = Host(self.root)

    def fill(self, store):
        with store.write() as db:
            db.execute("INSERT INTO repositories VALUES(7,'owner/project',1)")

    def version(self, number, script=GOOD):
        """This code is now the version with so many schema files."""
        runtime._stores.clear()
        (self.schema / '002_later.sql').unlink(missing_ok=True)
        if number == 2:
            (self.schema / '002_later.sql').write_text(script)
        patcher = patch.object(CoreStore, 'schema_directory', self.schema)
        patcher.start()
        self.addCleanup(patcher.stop)

    def update(self, *arguments, answer=0):
        """The real `bin/forge update`. Only the host is replaced: it starts the services on the store it finds."""
        def update(root, *_):
            self.host.command('systemctl', '--user', 'start', 'all of them')
        shown = io.StringIO()
        with patch('sys.argv', ['forge', 'update', '--no-pull', '--root', str(self.root), *arguments]), \
                patch.object(host_setup, 'update', side_effect=update), patch.object(host_setup, 'preflight'), \
                patch('forge.store.migration.host.Host', return_value=self.host), \
                contextlib.redirect_stdout(shown), contextlib.redirect_stderr(shown):
            self.assertEqual(host_setup.main(), answer, shown.getvalue())
        return shown.getvalue()

    def state(self):
        """(schema version, all that the database holds), read without the code under test."""
        with contextlib.closing(sqlite3.connect(self.root / 'sqlite-v2/state/forge.sqlite3')) as db:
            return db.execute('SELECT COUNT(*) FROM schema_migrations').fetchone()[0], list(db.iterdump())

    def backups(self):
        return sorted((self.root / 'backups').glob('store-1-*/forge.sqlite3'))

    # Forward

    def test_an_update_backs_up_stops_changes_and_starts(self):
        before, order = self.state(), []
        self.version(2)
        with self.assertRaises(StoreError):
            runtime.required(self.root)  # Nothing but an update changes it.
        with patch.object(change.schema, 'apply', side_effect=lambda store, apply=change.schema.apply: (
                order.append((self.host.units(), len(self.backups()))), apply(store))):
            self.assertIn('backup', self.update())
        self.assertEqual(order, [([], 1)])
        self.assertEqual((self.state()[0], self.host.running), (2, ['started on sqlite-v2']))
        with runtime.required(self.root).read_snapshot() as db:
            self.assertEqual(db.execute('SELECT value FROM later').fetchone()[0], 'owner/project')
        with contextlib.closing(sqlite3.connect(self.backups()[0])) as db:
            self.assertEqual(list(db.iterdump()), before[1])
        calls = len(self.host.calls)
        self.update()  # An ordinary update stops nothing and makes no backup.
        self.assertEqual((len(self.host.calls), len(self.backups())), (calls + 1, 1))

    def test_a_change_that_fails_leaves_the_store_as_it_was(self):
        before = self.state()
        self.version(2, BAD)
        self.assertIn('as it was', self.update(answer=1))
        self.assertEqual((self.state(), self.host.running), (before, []))
        self.version(1)  # The version from before.
        self.update()
        self.assertEqual(self.host.running, ['started on sqlite-v2'])

    def test_running_work_blocks_it_and_nothing_stops(self):
        self.version(2)
        with patch.object(Upgrade, 'blockers', return_value=['uncleaned_jobs']):
            self.assertIn('Work is still running', self.update(answer=1))
        self.assertEqual((self.state()[0], self.host.calls, self.backups()), (1, [], []))

    def kill_everywhere(self, run, after):
        """Kill the process before each step of `run` in turn, and in the middle of the change itself."""
        steps = [(core.storage, '_new_file'), (core.storage, '_fsync_directory'), (core.storage, '_execute_script'), (Path, 'unlink'),
                 (Path, 'mkdir'), (self.host, 'command'), (change.schema, 'apply'), (change, '_put_back')]
        for killed_at in range(200):
            left = [killed_at]

            def dying(function):
                def call(*arguments, **options):
                    if left[0] <= 0:
                        raise Interrupted
                    left[0] -= 1
                    return function(*arguments, **options)
                return call

            with contextlib.ExitStack() as patches:
                for owner, name in steps:
                    patches.enter_context(patch.object(owner, name, dying(getattr(owner, name))))
                try:
                    run()
                    return killed_at
                except Interrupted:
                    pass
            after()

    def test_an_update_killed_at_any_step_is_finished_by_the_same_command(self):
        before, seen = self.state(), set()
        self.version(2)

        def after():
            found = self.state()
            seen.add((found[0], bool(self.host.running)))
            self.assertTrue(found[0] == 2 or found == before)
            self.update()
            self.assertEqual((self.state()[0], self.host.running), (2, ['started on sqlite-v2']))
            self.update('--undo-store-change')
            self.assertEqual(self.state(), before)
            self.host.running = ['forge-supervisor.service']

        self.assertGreater(self.kill_everywhere(self.update, after), 8)
        self.assertEqual(seen, {(1, True), (1, False), (2, False)})

    def test_a_kill_inside_the_transaction_changes_nothing(self):
        import os
        import subprocess
        import sys
        before = self.state()
        self.version(2)
        script = ('import os, sys\nfrom pathlib import Path\nfrom forge.core.store import CoreStore\nfrom forge.store import upgrade\n'
                  'CoreStore.schema_directory = Path(sys.argv[2])\nstore = CoreStore(sys.argv[1])\n'
                  'CoreStore._validate = lambda *_: os.kill(os.getpid(), 9)\nupgrade.apply(store)\n')  # Its last step before the commit.
        ended = subprocess.run([sys.executable, '-c', script, str(self.root / 'sqlite-v2'), str(self.schema)],
                               cwd=host_setup.SOURCE, env={**os.environ}, timeout=60)
        self.assertEqual(ended.returncode, -9)
        self.assertEqual(self.state(), before)
        self.update()
        self.assertEqual(self.state()[0], 2)

    # An older version on a newer store

    def test_an_older_version_refuses_a_newer_store_and_changes_nothing(self):
        self.version(2)
        self.update()
        self.version(1)
        before, files, calls = self.state(), sorted(self.root.rglob('*')), len(self.host.calls)
        for call in (lambda: runtime.required(self.root), lambda: CoreStore.open(self.root / 'sqlite-v2')):
            with self.assertRaisesRegex(StoreError, 'newer version of Forge') as caught:
                call()
            self.assertEqual(caught.exception.code, 'schema_newer')
        for arguments in ((), ('--undo-store-change',)):
            self.assertIn('newer version of Forge', self.update(*arguments, answer=1))
        self.assertEqual((self.state(), sorted(self.root.rglob('*')), len(self.host.calls)), (before, files, calls))

    # Back

    def test_the_way_back_restores_the_store_from_before(self):
        before = self.state()
        self.version(2)
        self.update()
        with runtime.required(self.root).write() as db:
            db.execute("UPDATE later SET value='entered since'")
        self.assertIn('version from before', self.update('--undo-store-change'))
        self.assertEqual((self.state(), self.host.running), (before, []))
        [kept] = (self.root / 'backups').glob('undone-2-*/forge.sqlite3')
        with contextlib.closing(sqlite3.connect(kept)) as db:
            self.assertEqual(db.execute('SELECT value FROM later').fetchone()[0], 'entered since')
        self.assertIn('no change', self.update('--undo-store-change', answer=1))
        self.version(1)
        self.update()
        self.assertEqual(self.host.running, ['started on sqlite-v2'])

    def test_no_way_back_once_forge_worked_on(self):
        self.version(2)
        self.update()
        with runtime.required(self.root).write() as db:
            db.execute("INSERT INTO effects(id,key,kind,payload_json,created_at,updated_at) VALUES('e','k','comment','{}',1,1)")
        before, calls = self.state(), len(self.host.calls)
        self.assertIn('has worked since', self.update('--undo-store-change', answer=1))
        self.assertEqual((self.state(), len(self.host.calls)), (before, calls))

    def test_a_way_back_killed_at_any_step_is_finished_by_the_same_command(self):
        before = self.state()
        self.version(2)
        self.update()

        def after():
            self.assertTrue(self.state()[0] == 2 or self.state() == before)
            if self.state()[0] == 2:
                self.update('--undo-store-change')
            self.assertEqual(self.state(), before)
            self.update()

        self.assertGreater(self.kill_everywhere(lambda: self.update('--undo-store-change'), after), 5)

    def test_the_remote_upgrade_makes_the_same_backup(self):
        self.version(2)
        change.apply(self.root, Upgrade(self.host).store())
        self.assertEqual((self.state()[0], len(self.backups())), (2, 1))
        change.apply(self.root, Upgrade(self.host).store())
        self.assertEqual(len(self.backups()), 1)

    def test_a_damaged_backup_is_never_put_back(self):
        self.version(2)
        self.update()
        before = self.state()
        self.backups()[0].write_bytes(b'not a database')
        self.update('--undo-store-change', answer=1)
        self.assertEqual(self.state(), before)


if __name__ == '__main__':
    unittest.main()
