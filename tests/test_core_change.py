"""A later version changes the layout of the new store: `bin/forge update`, a kill in the middle, and the way back.

The second schema file here is only a test. It lives in a temporary folder.
"""
import contextlib
import io
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from forge import host_setup
from forge.core import change, store as core
from forge.core.store import CoreStore
from forge.store import db as storage, runtime
from forge.store.db import StoreError
from forge.store.migration.snapshot import MigrationError, operation_lock, shared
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

    def update(self, answer=0):
        """The real `bin/forge update`. Only the host is replaced: it starts the services on the store it finds."""
        def update(root, *_):
            self.host.command('systemctl', '--user', 'start', 'all of them')
        shown = io.StringIO()
        with patch('sys.argv', ['forge', 'update', '--no-pull', '--root', str(self.root)]), \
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
                 (Path, 'mkdir'), (self.host, 'command'), (change.schema, 'apply'), (change, '_save')]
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
        shutil.copytree(self.root / 'sqlite-v2', self.base / 'before')
        self.version(2)

        def after():
            found = self.state()
            seen.add((found[0], bool(self.host.running)))
            self.assertTrue(found[0] == 2 or found == before)
            self.update()
            self.assertEqual((self.state()[0], self.host.running), (2, ['started on sqlite-v2']))
            shutil.rmtree(self.root / 'sqlite-v2')
            shutil.copytree(self.base / 'before', self.root / 'sqlite-v2')
            runtime._stores.clear()
            self.host.running = ['forge-supervisor.service']

        self.assertGreater(self.kill_everywhere(self.update, after), 8)
        self.assertEqual(seen, {(1, True), (1, False), (2, False)})

    def test_a_kill_inside_the_transaction_changes_nothing(self):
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
        self.assertIn('newer version of Forge', self.update(answer=1))
        self.assertEqual((self.state(), sorted(self.root.rglob('*')), len(self.host.calls)), (before, files, calls))

    # Back, by hand

    def test_the_documented_way_back_by_hand(self):
        before = self.state()
        self.version(2)
        self.update()
        text = (host_setup.SOURCE / 'docs/installation.md').read_text().split('To go back from such a change')[1]
        steps = text.split('```sh\n')[1].split('```')[0]
        self.assertIn('git checkout', steps)
        steps = steps.split('git checkout')[0].replace('~/.local/share/forge', str(self.root)).replace('STORE-BACKUP', self.backups()[0].parent.name)
        tools = self.base / 'tools'
        tools.mkdir()
        (tools / 'systemctl').write_text('#!/bin/sh\necho "$@" > "$0.called"\n')
        (tools / 'systemctl').chmod(0o755)
        with contextlib.closing(sqlite3.connect(self.root / 'sqlite-v2/state/forge.sqlite3')) as db:
            db.execute("UPDATE later SET value='entered since'")
            db.commit()
            self.assertTrue((self.root / 'sqlite-v2/state/forge.sqlite3-wal').exists())  # As after a kill.
            subprocess.run(['sh', '-eu', '-c', steps], check=True, env={**os.environ, 'PATH': f'{tools}:' + os.environ['PATH']}, timeout=60)
        called = (tools / 'systemctl.called').read_text()
        self.assertTrue(all(name in called for name in ('stop', *host_setup.host_update.SERVICES)), called)
        self.assertEqual(self.state(), before)
        with contextlib.closing(sqlite3.connect(self.root / 'sqlite-v2-changed/state/forge.sqlite3')) as db:
            self.assertEqual(db.execute('SELECT value FROM later').fetchone()[0], 'entered since')
        self.version(1)
        self.host.running = []
        self.update()  # The version from before checks permissions, identity and content when it opens the store.
        self.assertEqual(self.host.running, ['started on sqlite-v2'])

    # One lock

    def test_every_update_holds_the_lock_until_the_services_run(self):
        for number in (1, 2, 2):
            self.version(number)
            with patch.object(self.host, 'command', side_effect=lambda *a, command=self.host.command: (
                    self.assertRaises(MigrationError, operation_lock(self.root, '.migration-host.lock').__enter__), command(*a))):
                self.update()
        with operation_lock(self.root, '.migration-host.lock'):
            self.assertIn('Another command', self.update(answer=1))

    def test_what_there_is_to_do_is_decided_inside_the_lock(self):
        self.version(2)
        alone = change._alone

        @contextlib.contextmanager
        def late(root):
            (self.root / 'state/storage-v2').unlink()  # Another command went back while this one waited.
            with alone(root):
                yield
        update, before = Mock(), self.state()
        with patch.object(change, '_alone', late):
            self.assertIsNone(change.change(self.host, prepare=Mock(), update=update))
        update.assert_called_once_with()
        self.assertEqual((self.state(), self.host.calls, self.backups()), (before, [], []))

    def test_the_updater_that_the_remote_upgrade_starts_shares_its_lock(self):
        script = ('import sys\nfrom forge.store.migration.snapshot import operation_lock\n'
                  'with operation_lock(sys.argv[1], ".migration-host.lock"): pass\n')

        def child(**options):
            return subprocess.run([sys.executable, '-c', script, str(self.root)], cwd=host_setup.SOURCE, capture_output=True, timeout=60, **options).returncode
        with operation_lock(self.root, '.migration-host.lock') as held:
            self.assertEqual(child(**shared(held)), 0)
            self.assertNotEqual(child(), 0)
            self.assertNotEqual(child(env={**os.environ, **{key: '0' for key in shared(held)['env'].keys() - os.environ.keys()}}), 0)
            self.assertNotEqual(child(), 0)  # The child that shared it did not release it.

    def test_the_remote_upgrade_makes_the_same_backup(self):
        self.version(2)
        change.apply(self.root, Upgrade(self.host).store())
        self.assertEqual((self.state()[0], len(self.backups())), (2, 1))
        change.apply(self.root, Upgrade(self.host).store())
        self.assertEqual(len(self.backups()), 1)


if __name__ == '__main__':
    unittest.main()
