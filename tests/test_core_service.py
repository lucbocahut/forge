"""After the switch nothing touches the old store, and the service runs only the new core."""
import contextlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, Mock, patch

from forge.core import importer, screens
from forge.core.github_effects import Paused
from forge.core.supervisor import Supervisor
from forge.onboarding import Onboarding
from forge.operator_auth import SESSION_COOKIE, digest
from forge.settings import Settings
from forge.setup_service import Service, service
from forge.store import runtime
from forge.store.db import StoreError
from tests.core_fixture import REPO, CoreCase
from tests.test_core_switch import SOURCE, installation
from tests import test_settings_http
from tests.test_dashboard import dashboard

TOUCHED, WATCHED = [], []


def _watch(event, arguments):
    if WATCHED and event in ('open', 'sqlite3.connect', 'os.listdir', 'os.scandir'):
        name = os.fsdecode(arguments[0]) if isinstance(arguments[0], (str, bytes, os.PathLike)) else ''
        if any(name.removeprefix('file://').startswith(path) for path in WATCHED):
            TOUCHED.append(event + ' ' + name)


sys.addaudithook(_watch)  # It cannot be removed again. Without a path in WATCHED it does nothing.


class SwitchedTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.old = installation(self.root)
        importer.import_old(self.root)
        runtime._stores.clear()
        # Unreadable as well as watched: a module that reaches for it fails, even one that hides the error is seen.
        marker = self.root / 'state/storage'
        for path in (self.old.root, marker):
            path.chmod(0)
        self.addCleanup(self.old.root.chmod, 0o700)
        TOUCHED.clear()
        WATCHED[:] = [str(self.old.root) + '/', str(marker) + '\0', str(self.old.root) + '\0']
        self.addCleanup(WATCHED.clear)
        self.addCleanup(lambda: self.assertEqual(TOUCHED, []))

    def get(self, path):
        handler = test_settings_http.SettingsHTTPTests.handler(self, path)
        handler.do_GET()
        return handler

    def test_every_kept_view_of_the_status_api_answers_from_the_new_store(self):
        with patch.object(dashboard, 'WD', str(self.root)):
            with runtime.required(self.root).write() as db:
                db.execute('INSERT INTO operator_sessions(id,operator_id,token_hash,authorization_epoch,created_at,expires_at) '
                           'SELECT ?,id,?,authorization_epoch,1,4102444800 FROM operator_identities', ('session', digest('t' * 43)))
            self.session_headers = {'Cookie': SESSION_COOKIE + '=' + 't' * 43, 'X-Forwarded-Host': 'forge.example.test'}
            for path in ('/api/auth/session', '/api/auth/identity', '/api/board', '/api/runtime', '/api/settings', '/api/settings?summary=1',
                         '/api/repositories', '/api/accounts', '/api/installation', '/api/onboarding', '/api/connections', '/api/updates'):
                with self.subTest(path=path):
                    handler = self.get(path)
                    handler.send_error.assert_not_called()
                    self.assertIs(json.loads(handler._send.call_args.args[0]).get('ok', True), True, handler._send.call_args.args[0])
            for path in ('/api/issues', '/api/factory?section=board', '/api/delivery', '/api/pull-requests', '/api/repositories/planning'):
                self.get(path).send_error.assert_called_once_with(404)

    def test_the_other_kept_modules_use_the_new_store(self):
        from forge import configuration_authority, factory_identity, host_update, install_reset, view_cache
        from forge.client_connections import ClientConnections
        from forge.installation_smoke import InstallationSmoke
        from forge.mirror_daemon import MirrorDaemon, health
        from forge.store.migration.probe_cleanup import cleanup_fenced_probe
        from forge.store.migration.auxiliary_cleanup import cleanup_unstarted_auxiliary
        from forge.store.migration.upgrade import Upgrade
        upgrade = Upgrade(Mock(root=self.root, identity=lambda: 'a' * 40))
        self.assertEqual(upgrade.status()['blockers'], [])
        self.assertEqual((cleanup_fenced_probe(self.root, upgrade.store()), cleanup_unstarted_auxiliary(self.root, upgrade.store())), (0, 0))
        for made in (Settings(self.root), Onboarding(self.root), InstallationSmoke(self.root)):
            self.assertTrue((getattr(made, 'database', None) or made.store).core)
        self.assertEqual(Settings(self.root).admission('owner/project')['allowed'], False)
        self.assertEqual(configuration_authority.ConfigurationAuthority(self.root).phase(), 'active')
        factory_identity.display_name(self.root)
        ClientConnections(self.root)
        host_update.Record(self.root), host_update.desired_units(self.root, '127.0.0.1')
        MirrorDaemon(self.root, runtime.required(self.root)).close()
        self.assertFalse(health(self.root, runtime.required(self.root), timeout=0)['ok'])
        view_cache.ViewCache().response(str(self.root), 'key', dict, None, None)
        with patch.object(install_reset, 'require'):  # This copy has no services to own.
            with patch.object(install_reset, 'Record', return_value=Mock(data={'managed': MagicMock()})):
                self.assertEqual(install_reset.inspect(self.root)['leases'], 0)

    def test_the_service_starts_paused_checks_the_host_and_then_runs(self):
        ready, github = Mock(side_effect=RuntimeError('Docker is not there')), Mock()
        github.return_value.app_ids.return_value = {1}
        running = service(self.root)
        self.assertIs(type(running), Service)
        running.runner_class, running.github_class = Mock(return_value=Mock(ready=ready)), github
        modes = []
        with runtime.required(self.root).write() as db:
            db.execute('UPDATE repositories SET enabled=0')
        with patch.object(Settings, 'start_refresh'), patch('forge.mirror_daemon.health', return_value={'ok': True}), \
                patch('forge.core.engine.Engine.tick', autospec=True, side_effect=lambda engine: modes.append(engine.mode())):
            with self.assertRaisesRegex(RuntimeError, 'Docker is not there'):
                running.tick()
            ready.side_effect = None
            for enabled in (True, False):
                config = Onboarding(self.root).active_runtime()
                Onboarding(self.root).save_runtime({**config, 'enabled': enabled}, active=True)
                running.next_cycle = 0
                running.tick()
            # Another worker image proves itself again before it gets work.
            ready.side_effect = RuntimeError('The image is not there')
            config = Onboarding(self.root).active_runtime()
            Onboarding(self.root).save_runtime({**config, 'enabled': True, 'image': 'sha256:' + 'b' * 64}, active=True)
            running.next_cycle = 0
            with self.assertRaisesRegex(RuntimeError, 'image is not there'):
                running.tick()
        self.assertEqual(modes, ['paused', 'running', 'draining', 'paused'])
        self.assertLess(time.time() - screens.runtime_view(self.root)['observation']['at'], 60)

    def test_a_reset_retires_the_new_core(self):
        running = service(self.root)
        running.runner_class, running.github_class = Mock(), Mock()
        setup = Onboarding(self.root)
        setup.queue('reset', setup.revision(setup.read()), generation=setup.read()['generation'])
        running.tick()
        self.assertEqual(setup.read()['phase'], 'setup')
        self.assertEqual(running.core.engine.mode(), 'paused')

    def test_only_switching_off_and_on_again_makes_a_label_old(self):
        settings, store = Settings(self.root), runtime.required(self.root)

        def save(enabled):
            config = settings.load()
            config['repositories'][0]['enabled'] = enabled
            settings.save_config(config)
            with store.read_snapshot() as db:
                return [row[0] for row in db.execute('SELECT at FROM ready_after')]
        self.assertEqual(save(True), [])
        off, on = save(False), save(True)
        self.assertLess(off, on)
        self.assertEqual(save(True), on)

    def test_a_reset_takes_every_authority_away_in_one_transaction(self):
        from forge.core import work as works
        from forge.core.people import Actor
        from forge.core.types import Answer, Question
        repository = Settings(self.root).load()['repositories'][0]['id']
        store, now = runtime.required(self.root), time.time()
        writer = Actor('octo', 'github', 'User', 'write')

        def make(db, number, labeled_at):
            key = works.propose(db, repository_id=repository, issues=[(number, 'Title', 'Body')], goal='Title', done_when=(), risk='low',
                                needs=(), base_branch='main', now=now)
            works.approve(db, key, scope_hash=works.get(db, key).scope_hash, actor=writer, labeled_at=labeled_at, edited_at=None, now=now)
            return key
        with store.write() as db:
            asking, going = make(db, 1, now - 5), make(db, 2, now - 5)
            works.ask(db, asking, Question('want', 'About', 'Which?', (Answer('a', 'One', 'Then.', 'resume'), Answer('b', 'Drop', 'Gone.', 'drop')),
                                           'It waits.'), version=works.get(db, asking).version, now=now)
            works.show_status(db, going, body='Text', now=now)
        running = service(self.root)
        running.runner_class, running.github_class = Mock(), Mock()
        setup = Onboarding(self.root)
        setup.queue('reset', setup.revision(setup.read()), generation=setup.read()['generation'])
        with patch('forge.core.engine.Engine.tick'):
            running.tick()
        self.assertEqual(setup.read()['phase'], 'setup')
        with store.read_snapshot() as db:
            self.assertEqual([tuple(row) for row in db.execute('SELECT state,outcome,moved_why FROM works')],
                             [('finished', 'dropped', 'Forge was reset.')] * 2)
            self.assertEqual(db.execute('SELECT count(*) FROM works WHERE ask_json IS NOT NULL').fetchone()[0], 0)
            self.assertEqual([row[0] for row in db.execute('SELECT status FROM effects')], ['refused'])
        with store.write() as db:
            db.execute('UPDATE repositories SET enabled=1 WHERE id=?', (repository,))
        with self.assertRaisesRegex(StoreError, 'switched on'), store.write() as db:
            make(db, 3, now - 5)
        with store.write() as db:
            make(db, 3, time.time() + 5)

    def test_the_real_service_loads_no_old_controller(self):
        old = ('forge.factory.old_service', 'forge.factory.sqlite_runtime', 'forge.factory.sqlite_supervisor',
               'forge.factory.discussions', 'forge.store.transitions', 'forge.deployments')
        script = ('import sys, forge.setup_service as s\n'
                  'from unittest.mock import Mock\n'
                  'running = s.service(sys.argv[1]); running.runner_class = running.github_class = Mock()\n'
                  'running.core._build(); print([m for m in sys.argv[2:] if m in sys.modules])')
        found = subprocess.run([sys.executable, '-c', script, str(self.root), *old], cwd=SOURCE, capture_output=True, text=True, timeout=60)
        self.assertEqual((found.returncode, found.stdout.strip()), (0, '[]'), found.stderr)


class RetireTests(CoreCase):
    """With the real engine, publisher and a GitHub in memory."""

    def setUp(self):
        super().setUp()
        self.supervisor = Supervisor.__new__(Supervisor)
        self.supervisor.store, self.supervisor.clock, self.supervisor.engine = self.store, self.clock, self.engine
        self.supervisor._build = lambda: self.engine

    def test_it_waits_for_every_publication_that_is_not_settled(self):
        run = self.built()
        self.hub.lose.add('ref')
        while self.hub.lose:
            self.effects.publish(run.id, dict(pr_title='Add alerts', commit_message='Add alerts', pr_body='Alerts work.'))
            self.now += 31
        for status in ('pending', 'working', 'uncertain'):
            with self.subTest(status), patch.object(self.engine, 'tick'):
                self.sql('UPDATE publication_intents SET status=?', status)
                self.assertEqual(self.supervisor.retire(), 'effects')
        for _ in range(20):
            if self.supervisor.retire() is None:
                break
            self.now += 31
        self.assertIsNone(self.supervisor.retire())
        self.assertEqual((self.engine.mode(), self.work().state, self.hub.count('refs/heads/')), ('paused', 'checking', 1))

    def test_what_was_never_sent_is_cancelled(self):
        run = self.built()
        with patch.object(self.effects.publications, 'claim_step', side_effect=Paused), contextlib.suppress(Paused):
            self.effects.publish(run.id, dict(pr_title='Add alerts', commit_message='Add alerts', pr_body='Alerts work.'))
        self.assertEqual(self.sql('SELECT status FROM publication_intents'), [('pending',)])
        self.assertIsNone(self.supervisor.retire())
        self.assertEqual((self.sql('SELECT status FROM publication_intents'), self.hub.writes), ([('superseded',)], []))

    def test_a_label_from_before_the_switch_on_starts_nothing(self):
        self.approve()
        self.hub.issue_row(2)
        for enabled in (0, 1):
            self.sql('UPDATE repositories SET enabled=? WHERE id=?', enabled, REPO)
        self.engine.tick()
        self.assertEqual((len(self.snapshot().works), self.work().approved, self.engine.errors), (1, True, {}))
        self.hub.issue_row(2, at='2090-01-02T00:00:00Z')
        self.engine.tick()
        self.assertEqual([w.approved for w in self.snapshot().works], [True, True])


if __name__ == '__main__':
    unittest.main()
