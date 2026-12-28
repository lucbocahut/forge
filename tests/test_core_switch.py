"""The switch to the new store, the way back, and what happens when either is interrupted."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from forge.app_access import APP_PERMISSIONS, ROLE_PERMISSIONS
from forge.core import store as core, switch
from forge.credentials import Credentials
from forge.harnesses.accounts import owner
from forge.operator_auth import OperatorAuth
from forge.settings import DEFAULT, Settings
from forge.status_api import upstream_secret
from forge.store import runtime
from forge.store.db import Store, StoreError
from forge.store.migration.snapshot import MigrationError
from tests.sqlite_fixture import old_store
from tools import rehearse_switch

SOURCE = Path(__file__).resolve().parents[1]
OLD_VERSION = 'aa08cc2'  # The last commit before the new core.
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
    upstream_secret(root / rehearse_switch.SECRET)
    Settings(root).save_config({**DEFAULT, 'repositories': [{'id': 7, 'name': 'owner/project', 'enabled': True}]})
    observe(root)
    runtime_settings = setup.runtime()
    runtime_settings['image'] = 'sha256:' + 'a' * 64
    setup.save_runtime(runtime_settings, active=True)
    return store


def observe(root, **permissions):
    """What the old version saves after it asked GitHub about the App."""
    Settings(root).save_observation({'observed_at': 1, 'roles': {role: {
        'status': 'ok', 'observed_at': 1, 'permissions': {**APP_PERMISSIONS, **permissions}} for role in ROLE_PERMISSIONS}})


class Host:
    """Services as systemd has them and workers as Docker has them, and nothing else."""
    def __init__(self, root):
        self.root, self.running, self.calls = root, ['forge-status.service', 'forge-supervisor.service'], []
        self.docker = {'container': {}, 'network': {}, 'volume': {}}  # kind -> {name: its labels}

    def units(self):
        return list(self.running)

    def command(self, *arguments):
        self.calls.append(arguments)
        if arguments[0] == 'systemctl':
            self.running = ['started on ' + runtime.required(self.root).root.name] if arguments[2] == 'start' else []
            return ''
        _, kind, action, *rest = arguments
        if action == 'ls':
            wanted = [value.removeprefix('label=') for flag, value in zip(rest, rest[1:]) if flag == '--filter']
            return '\n'.join(name for name, labels in self.docker[kind].items()
                             if all(want in labels or want in [key + '=' + value for key, value in labels.items()] for want in wanted))
        if action == 'rm':
            del self.docker[kind][rest[-1]]
        return ''

    def quiet(self):
        if self.running:
            raise MigrationError('writers_not_stopped')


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
        self.copy, self.saved = self.root.parent / 'copy', self.root.parent / 'saved'

    def switch(self):
        return switch.switch(self.host, services=['forge-supervisor.service'],
                             update=lambda: self.host.command('systemctl', '--user', 'start', 'all of them'))

    def assert_old(self):
        self.assertEqual(runtime.required(self.root).root, self.old.root)
        self.assertEqual(rehearse_switch.checksums(self.root), self.before)

    def refused(self, code, call, *arguments):
        with self.assertRaises(StoreError) as caught:
            call(*arguments)
        self.assertEqual(caught.exception.code, code)

    def test_it_backs_up_imports_selects_and_starts(self):
        backup = self.switch()
        self.assertEqual(core.unused(self.root), [])
        self.assertEqual(self.host.running, ['started on sqlite-v2'])
        self.assertEqual(rehearse_switch.checksums(self.root), self.before)
        self.assertEqual(set(switch.verify(backup)), set(self.before))
        self.assertEqual(Settings(self.root).load()['repositories'][0]['name'], 'owner/project')
        self.assertEqual(Credentials(self.root).environment()['OPENAI_API_KEY'], SECRETS[1])
        self.assertIsNone(self.switch())  # Repeating it only brings the services up.

    def test_the_backup_comes_first_and_the_old_store_is_only_read(self):
        opened, connection, order = [], Store._connection, []

        def watched(store, *arguments, **options):
            opened.append((store.core, options.get('read_only', False)))
            return connection(store, *arguments, **options)

        def noted(name):
            function = getattr(switch, name)
            return patch.object(switch, name, side_effect=lambda *a, **k: order.append(name) or function(*a, **k))

        with patch.object(Store, '_connection', watched), noted('back_up'), noted('import_locked'):
            switch.switch(self.host, services=[], update=lambda: order.append('update'))
        self.assertEqual(order, ['back_up', 'import_locked', 'update'])
        self.assertIn((False, True), opened)
        self.assertNotIn((False, False), opened)

    def test_the_backup_holds_every_secret_and_refuses_anything_unusual(self):
        for name in ('credentials/device/login.json', 'sqlite/credentials/deeper/one', 'state/other.secret', 'state/provider-grants/a.json'):
            (self.root / name).parent.mkdir(mode=0o700, exist_ok=True)
            (self.root / name).write_text('x')
            (self.root / name).chmod(0o600)
        switch.back_up(self.root, self.saved)
        saved = switch.verify(self.saved)
        self.assertLessEqual({'credentials/device/login.json', 'sqlite/credentials/deeper/one', 'state/other.secret', 'state/provider-grants/a.json',
                              'state/storage', 'sqlite/state/instance.json', 'sqlite/state/forge.sqlite3', 'credentials/index.json'}, set(saved))
        for path in [self.saved, *self.saved.rglob('*')]:
            self.assertEqual(path.stat().st_mode & 0o077, 0, path)
        odd = self.root / 'credentials/odd'
        for make in (lambda: odd.symlink_to(self.root / 'state/storage'), lambda: os.mkfifo(odd, 0o600), lambda: (odd.touch(), odd.chmod(0o644))):
            make()
            self.refused('unsafe_permissions', switch.back_up, self.root, self.copy)
            self.assertFalse(self.copy.exists())
            odd.unlink()

    def test_a_missing_secret_is_a_refusal_and_not_a_smaller_backup(self):
        key = self.root / 'credentials' / json.loads((self.root / 'credentials/index.json').read_text())['OPENAI_API_KEY']['name']
        sign_in = next((self.root / 'sqlite/credentials').glob('*.secret'))
        for path in (self.root / rehearse_switch.SECRET, key, sign_in, self.root / 'credentials/index.json'):
            with self.subTest(path=path.name[:12]):
                content = path.read_bytes()
                path.unlink()
                self.refused('secret_missing', switch.back_up, self.root, self.saved)
                self.assertFalse(self.saved.exists())
                path.write_bytes(content)
                path.chmod(0o600)
        with runtime.required(self.root).write() as db:  # An App key that only the settings name.
            db.execute("UPDATE configuration SET settings_json=json_set(settings_json,'$.connections',json('{\"build\":\"FORGE_SETUP_BUILD_KEY\"}')) "
                       "WHERE domain='factory.json' AND active=1")
        self.refused('secret_missing', switch.back_up, self.root, self.saved)

    def test_a_wrong_backup_is_refused_and_restored_only_into_a_new_place(self):
        switch.back_up(self.root, self.saved)
        sums, index = self.saved / 'checksums.json', self.saved / 'credentials/index.json'
        self.refused('place_taken', switch.restore, self.saved, self.root)
        link = self.root.parent / 'link'
        link.symlink_to(self.root)
        self.refused('place_taken', switch.restore, self.saved, link / 'copy')
        listed, content = sums.read_text(), index.read_bytes()
        for name in ('../outside', '/outside', 'credentials/../../outside', './outside', 'not-there'):
            sums.write_text(json.dumps({**json.loads(listed), name: '0' * 64}))
            self.refused('backup_invalid', switch.restore, self.saved, self.copy)
        sums.write_text(listed)
        index.write_bytes(b'{}')
        self.refused('backup_invalid', switch.restore, self.saved, self.copy)
        index.unlink()
        self.refused('backup_invalid', switch.restore, self.saved, self.copy)
        self.assertFalse(self.copy.exists())
        index.write_bytes(content)
        index.chmod(0o600)
        switch.restore(self.saved, self.copy)

    def test_a_missing_permission_of_the_app_is_named_before_anything_stops(self):
        def refused(code, text):
            self.before = rehearse_switch.checksums(self.root)
            with self.assertRaisesRegex(StoreError, text + '.*Refresh access in Settings.*reads the permissions anew') as caught:
                self.switch()
            self.assertEqual(caught.exception.code, code)
            self.assertEqual(self.host.calls, [])
            self.assertFalse((self.root / 'backups').exists())
            self.assert_old()
        observe(self.root, actions='none')
        refused('permission_missing', 'lacks actions: read')
        for change in ("UPDATE access_role_observations SET details_json=json_remove(details_json,'$.permissions') WHERE role='controller'",
                       "DELETE FROM access_repository_observations", "DELETE FROM access_role_observations"):
            with runtime.required(self.root).write() as db:
                db.execute(change)
            refused('permissions_unknown', 'does not know which permissions')
        observe(self.root)
        self.before = rehearse_switch.checksums(self.root)
        self.switch()
        self.assertEqual(self.host.running, ['started on sqlite-v2'])

    def test_running_work_blocks_it(self):
        with patch.object(switch.Upgrade, 'blockers', return_value=['uncleaned_jobs']):
            self.refused('jobs_running', self.switch)
        self.assertEqual(self.host.calls, [])
        with patch.object(switch.Upgrade, 'blockers', side_effect=[[], ['uncleaned_jobs']]):
            self.refused('jobs_running', self.switch)
        self.assertEqual(self.host.running, ['started on sqlite'])
        self.assertFalse((self.root / 'backups').exists())

    def test_nothing_else_runs_or_changes_the_installation_meanwhile(self):
        from forge.factory.control import ControllerBusy, controller_lock
        with controller_lock(self.root), self.assertRaises(ControllerBusy):
            self.switch()
        self.assertEqual(self.host.running, ['started on sqlite'])

        # Also between the selection and the start.
        switch.switch(self.host, services=[], update=lambda: self.refused('busy', switch.switch_back, self.host))

    def test_overlapping_stores_are_refused(self):
        (self.root / 'sqlite').rename(self.root / 'sqlite-v2')
        (self.root / 'sqlite-v2/.staging').touch()
        instance = (self.root / 'state/storage').read_text().splitlines()[2]
        for place in ('sqlite-v2', 'sqlite-v2/inside', '.'):
            (self.root / 'state/storage').write_text(f'forge-sqlite-v1\n{self.root / place}\n{instance}\n')
            self.refused('store_overlap', self.switch)
        self.assertTrue((self.root / 'sqlite-v2/state/forge.sqlite3').is_file())
        self.assertEqual(self.host.calls, [])

    def kill_everywhere(self, run, after):
        """Kill the process before each step of `run` in turn, call `after` each time -> the number of steps."""
        steps = [(os, 'rename'), (os, 'link'), (shutil, 'rmtree'), (core.storage, '_new_file'), (core.storage, '_fsync_directory'),
                 (Path, 'unlink'), (self.host, 'command'), (switch, 'sign_out'), (switch, 'deselect')]
        for killed_at in range(500):
            left, dead = [killed_at], []

            def dying(function):
                def call(*arguments, **options):
                    if dead or not left[0]:
                        dead.append(True)  # A dead process does nothing more, so its cleanup fails too.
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

    def test_a_switch_killed_at_any_step_is_finished_by_the_same_command(self):
        seen = set()

        def after():
            chosen = runtime.required(self.root)  # Until the selection the old version starts as before.
            seen.add((chosen.core, bool(self.host.running)))
            self.assertEqual(rehearse_switch.checksums(self.root), self.before)
            self.assertEqual(Settings(self.root).load()['repositories'][0]['id'], 7)
            self.switch()
            self.assertEqual(self.host.running, ['started on sqlite-v2'])
            switch.switch_back(self.host)
            self.assert_old()
            (self.root / 'sqlite-v2').rename(self.root / core.dated('used'))
            self.host.running = ['forge-supervisor.service']

        self.assertGreater(self.kill_everywhere(self.switch, after), 20)
        self.assertEqual(seen, {(False, True), (False, False), (True, False)})
        aside = list(self.root.glob('sqlite-v2-unselected-*'))
        self.assertTrue(aside)
        self.assertTrue(all((path / 'state/forge.sqlite3').is_file() for path in aside))

    def test_a_way_back_killed_at_any_step_is_finished_by_the_same_command(self):
        self.switch()
        self.add_workers()

        def after():
            if runtime.required(self.root).core:
                switch.switch_back(self.host)
            else:
                switch.switch_back(self.host)  # Nothing is left to do, and doing it again is harmless.
            self.assertEqual((self.host.running, self.host.docker), ([], self.foreign))
            self.assert_old()
            (self.root / 'sqlite-v2').rename(self.root / core.dated('used'))
            self.switch()
            self.add_workers()

        self.assertGreater(self.kill_everywhere(lambda: switch.switch_back(self.host), after), 8)

    def test_the_way_back_keeps_the_new_store_and_a_person_decides_about_it(self):
        self.switch()
        switch.switch_back(self.host)
        self.assertEqual(self.host.running, [])
        self.assert_old()
        self.assertTrue((self.root / 'sqlite-v2/state/forge.sqlite3').is_file())
        self.refused('store_exists', self.switch)
        self.assertTrue((self.root / 'sqlite-v2').is_dir())

    def test_the_way_back_never_needs_the_new_store(self):
        def damage():
            (self.root / 'sqlite-v2/state/forge.sqlite3').write_bytes(b'not a database')
        for ruin in (damage, lambda: shutil.rmtree(self.root / 'sqlite-v2'), lambda: (self.root / 'state/storage-v2').write_text('?')):
            self.switch()
            ruin()
            switch.switch_back(self.host)
            self.assert_old()
            shutil.rmtree(self.root / 'sqlite-v2', ignore_errors=True)

    def test_the_way_back_without_the_marker_still_stops_and_removes_the_workers(self):
        self.switch()
        self.add_workers()
        (self.root / 'state/storage-v2').unlink()
        switch.switch_back(self.host)
        self.assertEqual((self.host.running, self.host.docker), ([], self.foreign))
        self.assert_old()

    def sign_in(self, name='s'):
        """An operator session and a client connection in the store in use."""
        with runtime.required(self.root).write() as db:
            db.execute("INSERT INTO operator_sessions(id,operator_id,token_hash,authorization_epoch,created_at,expires_at) VALUES(?,'42',?,1,1,4102444800)", (name, name))
            db.execute("INSERT INTO client_connections(id,operator_id,token_hash,client_name,authorization_epoch,scopes_json,created_at,expires_at) "
                       "VALUES(?,'42',?,'laptop',1,'[]',1,4102444800)", (name, name))

    def test_the_way_back_signs_everyone_out_and_changes_nothing_else(self):
        self.sign_in()
        before, files = rehearse_switch.contents(self.root), rehearse_switch.checksums(self.root)
        self.assertEqual(rehearse_switch.signed_in(self.root), 2)
        self.switch()
        self.assertEqual(rehearse_switch.checksums(self.root), files)
        with patch.object(switch, 'sign_out', side_effect=sqlite3.OperationalError('disk I/O error')):
            self.refused('still_signed_in', switch.switch_back, self.host)
        self.assertTrue(runtime.required(self.root).core)  # Nobody can use the old store before they are signed out.
        self.assertEqual((self.host.running, rehearse_switch.signed_in(self.root)), ([], 2))
        switch.switch_back(self.host)
        self.assertEqual(rehearse_switch.signed_in(self.root), 0)
        self.assertEqual(rehearse_switch.contents(self.root), before)
        after = rehearse_switch.checksums(self.root)
        self.assertEqual({name for name in files if after[name] != files[name]}, {'sqlite/state/forge.sqlite3'})

    def test_a_killed_way_back_never_chooses_the_old_store_with_its_sign_ins(self):
        seen = set()

        def begin():
            self.sign_in(core.dated('person'))
            self.switch()

        def after():
            chosen, left = runtime.required(self.root).core, rehearse_switch.signed_in(self.root)
            seen.add((chosen, left))
            self.assertTrue(chosen or not left)
            switch.switch_back(self.host)
            self.assertEqual((runtime.required(self.root).core, rehearse_switch.signed_in(self.root)), (False, 0))
            (self.root / 'sqlite-v2').rename(self.root / core.dated('used'))
            begin()

        begin()
        self.kill_everywhere(lambda: switch.switch_back(self.host), after)
        self.assertEqual(seen, {(True, 2), (True, 0), (False, 0)})

    def test_a_damaged_old_store_stops_the_way_back(self):
        self.switch()
        self.old.path.write_bytes(b'not a database')
        self.refused('store_invalid', switch.switch_back, self.host)
        self.assertTrue(runtime.required(self.root).core)
        self.assertEqual(self.host.running, ['started on sqlite-v2'])

    def add_workers(self):
        mine = {'forge.execution': 'run', 'forge.installation': owner(self.root)}
        self.foreign = {'container': {'elsewhere': {**mine, 'forge.installation': owner('/another')}, 'login': {'forge.login-root': owner(self.root)},
                                      'other': {'forge.installation': owner(self.root)}, 'unknown': {'forge.execution': 'run'}},
                        'network': {'uplink': {}}, 'volume': {'data': {}}}
        self.host.docker = {kind: {**names, 'worker': mine, 'second': mine} for kind, names in self.foreign.items()}

    def test_the_way_back_removes_the_workers_of_this_installation_only(self):
        self.switch()
        self.add_workers()
        command = self.host.command
        for failure in (lambda *a: '' if a[2] == 'rm' else command(*a), Mock(side_effect=FileNotFoundError)):
            with patch.object(self.host, 'units', return_value=[]), patch.object(self.host, 'quiet'), patch.object(self.host, 'command', failure):
                self.refused('workers_left', switch.switch_back, self.host)
            self.assertTrue(runtime.required(self.root).core)
        switch.switch_back(self.host)
        self.assertEqual(self.host.docker, self.foreign)

    def test_what_a_worker_is_made_of_carries_the_installation(self):
        from forge.factory.runner import ContainerRunner, RunnerError
        from forge.factory.worker_boundary import WorkerBoundary
        self.assertEqual(ContainerRunner.installation(Mock(environ={'FORGE_CREDENTIAL_ROOT': str(self.root)})), owner(self.root))
        runner = ContainerRunner({'image': 'x'}, environ={})
        with patch.object(runner, 'inspect', return_value=None), patch.object(runner, 'prepare_source') as prepare, \
                self.assertRaisesRegex(RunnerError, 'installation'):
            runner._create({'id': 'run', 'slot': 'build-1'})
        prepare.assert_not_called()
        boundary = WorkerBoundary(None, image='sha256:' + 'a' * 64, installation='here')
        self.assertEqual(boundary.labels({'forge.execution': 'run'}), ['--label', 'forge.execution=run', '--label', 'forge.installation=here'])

    @unittest.skipUnless(subprocess.run(['git', 'cat-file', '-e', OLD_VERSION], cwd=SOURCE, capture_output=True).returncode == 0,
                         'needs the history of the repository')
    def test_the_rehearsal_starts_the_real_old_version_and_shows_no_secret(self):
        checkout, shown = self.root.parent / 'old', io.StringIO()
        checkout.mkdir()
        archive = subprocess.run(['git', 'archive', OLD_VERSION, 'forge'], cwd=SOURCE, capture_output=True, check=True).stdout
        subprocess.run(['tar', '-x', '-C', str(checkout)], input=archive, check=True)
        with contextlib.redirect_stdout(shown):
            rehearse_switch.make_backup(self.root, self.saved)
            rehearse_switch.rehearse(self.copy, self.saved, checkout)
        self.assertIn('ok: the old version gives a real answer', shown.getvalue())
        self.assertIn('ok: the old version shows the repositories to a signed-in operator', shown.getvalue())
        self.assertIn('the old version is commit ', shown.getvalue())
        self.assertNotIn('FAILED', shown.getvalue())
        self.assertFalse([s for s in (*SECRETS, 'owner/project', 'forge.example.test') if s in shown.getvalue()])
        self.assert_old()
        self.assertEqual(self.host.calls, [])

    def test_the_rehearsal_refuses_an_existing_place_and_the_wrong_version(self):
        with self.assertRaisesRegex(SystemExit, 'outside the installation'):
            rehearse_switch.make_backup(self.root, self.root / 'saved')
        rehearse_switch.make_backup(self.root, self.saved)
        with self.assertRaisesRegex(SystemExit, 'belongs to'):
            rehearse_switch.rehearse(self.root / 'setup', self.saved, SOURCE)
        self.assertFalse((self.root / 'setup').exists())
        with self.assertRaisesRegex(SystemExit, 'before the switch'):
            rehearse_switch.rehearse(self.copy, self.saved, SOURCE)
        with patch.object(Path, 'exists', return_value=False):  # As if this checkout were the old version.
            self.refused('place_taken', rehearse_switch.rehearse, self.root, self.saved, SOURCE)
        self.assert_old()

    def test_making_the_backup_reports_what_the_switch_would_refuse(self):
        self.switch()
        switch.switch_back(self.host)
        shown = io.StringIO()
        with contextlib.redirect_stdout(shown), self.assertRaises(SystemExit):
            rehearse_switch.make_backup(self.root, self.saved)
        self.assertIn('Move it away', shown.getvalue())
        switch.verify(self.saved)
        self.assertTrue((self.root / 'sqlite-v2').is_dir())

    def test_the_host_commands(self):
        from forge import host_setup

        def run(*arguments):
            with patch('sys.argv', ['forge', 'update', '--root', str(self.root), *arguments]), \
                    patch.object(host_setup, 'update') as update, patch.object(host_setup, 'preflight'), \
                    patch.object(host_setup.host_update, 'pull', create=True) as pull, \
                    patch('forge.store.migration.host.Host', return_value=self.host), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(host_setup.main(), 0)
            pull.assert_not_called()
            return update.called

        for _ in range(2):
            self.assertTrue(run('--switch-store'))
            self.assertTrue(runtime.required(self.root).core)
        self.assertFalse(run('--switch-back'))
        self.assertEqual(self.host.running, [])
        self.assert_old()


if __name__ == '__main__':
    unittest.main()
