"""The switch to the new store, the way back, and what happens when either is interrupted."""
import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from forge.core import store as core, switch
from forge.credentials import Credentials
from forge.operator_auth import OperatorAuth
from forge.settings import DEFAULT, Settings
from forge.store import runtime
from forge.store.db import StoreError
from forge.store.migration.snapshot import MigrationError
from tests.sqlite_fixture import old_store
from tools import rehearse_switch

SOURCE = Path(__file__).resolve().parents[1]
SECRETS = ('sign-in-secret-that-nobody-may-see', 'provider-key-that-nobody-may-see')


def installation(root):
    """An installation of the old version with settings, accounts, sign-in and secrets."""
    from forge.onboarding import Onboarding
    root = Path(root).resolve()
    root.chmod(0o700)
    store = old_store(root)
    OperatorAuth(root).configure('https://forge.example.test', 'client', SECRETS[0], [42])
    setup = Onboarding(root)
    setup.read()
    setup.connect('codex', api_key=SECRETS[1])
    with setup.store.transaction() as data:
        data['phase'] = 'active'
    Settings(root).save_config({**DEFAULT, 'repositories': [{'id': 7, 'name': 'owner/project', 'enabled': True}]})
    runtime_settings = setup.runtime()
    runtime_settings['image'] = 'sha256:' + 'a' * 64
    setup.save_runtime(runtime_settings, active=True)
    return store


class Host:
    """Services as systemd has them, and nothing else."""
    def __init__(self, root):
        self.root, self.running, self.calls = root, ['forge-status.service', 'forge-supervisor.service'], []

    def units(self):
        return list(self.running)

    def command(self, *arguments):
        self.calls.append(arguments)
        self.running = []

    def quiet(self):
        if self.running:
            raise MigrationError('writers_not_stopped')

    def start(self):
        self.running = ['started on ' + runtime.required(self.root).root.name]


class Interrupted(BaseException):
    """The process is gone: no cleanup of its own runs."""


class SwitchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / 'live'
        self.root.mkdir()
        self.old = installation(self.root)
        self.host = Host(self.root)
        self.before = rehearse_switch.checksums(self.root)

    def switch(self):
        return switch.switch(self.host, start=self.host.start)

    def test_it_backs_up_imports_selects_and_starts(self):
        backup, aside = self.switch()
        self.assertIsNone(aside)
        self.assertEqual(self.host.running, ['started on sqlite-v2'])
        self.assertEqual(rehearse_switch.checksums(self.root), self.before)
        saved = switch.verify(backup)
        self.assertEqual(set(saved), set(self.before))
        self.assertIn('state/storage', saved)
        self.assertIn('sqlite/state/instance.json', saved)
        self.assertTrue(any(name.startswith('sqlite/credentials/') for name in saved))
        self.assertIn('credentials/index.json', saved)
        for path in [backup, *backup.rglob('*')]:
            self.assertEqual(path.stat().st_mode & 0o077, 0, path)
        self.assertEqual(Settings(self.root).load()['repositories'][0]['name'], 'owner/project')
        self.assertEqual(Credentials(self.root).environment()['OPENAI_API_KEY'], SECRETS[1])
        with self.assertRaisesRegex(StoreError, 'nothing to switch'):
            self.switch()

    def test_running_work_blocks_it_and_nothing_stops(self):
        with patch.object(switch.Upgrade, 'blockers', return_value=['uncleaned_jobs']), self.assertRaisesRegex(StoreError, 'still running'):
            self.switch()
        self.assertEqual(self.host.calls, [])
        with patch.object(switch.Upgrade, 'blockers', side_effect=[[], ['uncleaned_jobs']]), self.assertRaisesRegex(StoreError, 'still running'):
            self.switch()
        self.assertEqual(self.host.running, ['started on sqlite'])
        self.assertFalse((self.root / 'backups').exists())

    def test_the_two_versions_never_run_together(self):
        from forge.factory.control import ControllerBusy, controller_lock
        with controller_lock(self.root), self.assertRaises(ControllerBusy):
            self.switch()
        self.assertEqual(self.host.running, ['started on sqlite'])

    def test_an_interruption_at_any_step_leaves_the_old_version_and_can_be_repeated(self):
        """Kill the process at each file operation of the switch until one run gets through."""
        operations = [(core.os, 'rename'), (core.os, 'link'), (core.shutil, 'rmtree'), (core.storage, '_new_file'), (core.storage, '_fsync_directory')]
        killed_at = 0
        while True:
            left, stopped = [killed_at], []

            def dying(function):
                def call(*arguments, **options):
                    if stopped or not left[0]:
                        stopped.append(True)  # A dead process does nothing more, so its cleanup fails too.
                        raise Interrupted
                    left[0] -= 1
                    return function(*arguments, **options)
                return call

            with contextlib.ExitStack() as patches:
                for owner, name in operations:
                    patches.enter_context(patch.object(owner, name, dying(getattr(owner, name))))
                patches.enter_context(patch.object(Path, 'unlink', dying(Path.unlink)))
                try:
                    switch.switch(self.host, start=lambda: None)
                except Interrupted:
                    pass
            chosen = runtime.required(self.root)
            self.assertEqual(rehearse_switch.checksums(self.root), self.before)
            self.assertEqual(Settings(self.root).load()['repositories'][0]['id'], 7)
            if chosen.core:
                break
            self.assertEqual(chosen.root, self.old.root)
            self.host.running = ['forge-supervisor.service']
            killed_at += 1
        self.assertGreater(killed_at, 20)
        aside = list(self.root.glob('sqlite-v2-unselected-*'))
        self.assertTrue(aside)
        self.assertTrue(all((path / 'state/forge.sqlite3').is_file() for path in aside))

    def test_the_way_back_keeps_the_new_store_and_a_person_decides_about_it(self):
        self.switch()
        self.host.running = ['forge-supervisor.service']
        self.assertEqual(switch.switch_back(self.host), [])
        self.assertEqual(self.host.running, [])
        self.assertEqual(runtime.required(self.root).root, self.old.root)
        self.assertEqual(rehearse_switch.checksums(self.root), self.before)
        self.assertTrue((self.root / 'sqlite-v2/state/forge.sqlite3').is_file())
        with self.assertRaises(StoreError) as caught:
            self.switch()
        self.assertEqual(caught.exception.code, 'store_exists')
        self.assertEqual(self.host.running, ['started on sqlite'])

    def test_the_rehearsal_runs_on_a_restored_copy_and_shows_no_secret(self):
        backup = switch.back_up(self.root)
        copy, shown = self.root.parent / 'copy', io.StringIO()
        with contextlib.redirect_stdout(shown):
            rehearse_switch.rehearse(copy, backup)
        self.assertNotIn('FAILED', shown.getvalue())
        self.assertFalse([s for s in (*SECRETS, 'owner/project', 'forge.example.test') if s in shown.getvalue()])
        self.assertEqual(rehearse_switch.checksums(self.root), self.before)
        self.assertEqual(runtime.required(self.root).root, self.old.root)

    def test_the_rehearsal_refuses_the_live_directory(self):
        with self.assertRaisesRegex(SystemExit, 'Give a copy'):
            rehearse_switch.rehearse(self.root)
        self.assertEqual(rehearse_switch.checksums(self.root), self.before)

    def test_the_host_commands(self):
        from forge import host_setup, host_update
        host_update.Record(self.root).save(bind='127.0.0.1')
        self.before = rehearse_switch.checksums(self.root)

        def run(*arguments):
            with patch('sys.argv', ['forge', 'update', '--no-pull', '--root', str(self.root), *arguments]), \
                    patch.object(host_setup, 'update') as update, patch.object(host_setup, 'preflight'), \
                    patch('forge.store.migration.host.Host', return_value=self.host), \
                    patch.object(host_update, 'reconcile_services', side_effect=lambda root, bind: self.host.start()), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(host_setup.main(), 0)
            return update.called

        self.assertTrue(run())
        self.assertFalse(runtime.required(self.root).core)
        for _ in range(2):  # Repeating it changes nothing.
            self.assertTrue(run('--switch-store'))
            self.assertEqual(self.host.running, ['started on sqlite-v2'])
        self.assertFalse(run('--switch-back'))
        self.assertEqual(self.host.running, [])
        self.assertFalse(runtime.required(self.root).core)
        self.assertEqual(rehearse_switch.checksums(self.root), self.before)

    def test_a_changed_backup_is_refused(self):
        backup = switch.back_up(self.root)
        (backup / 'credentials/index.json').write_text('{}')
        with self.assertRaisesRegex(StoreError, 'checksum'):
            switch.restore(backup, self.root.parent / 'copy')


if __name__ == '__main__':
    unittest.main()
