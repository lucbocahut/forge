import base64
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import io
import tarfile
import unittest
from unittest.mock import Mock, patch

from forge.credentials import Credentials
from forge.factory import claude_auth
from forge.factory.codex_auth import snapshot, expires_at, renew_in_container, renewable
from forge.factory.config import validate
from forge.factory.runner import ContainerRunner, scrub
from forge.settings import write_json


REF = 'FORGE_SETUP_CODEX_AUTH'


def login(expiry=10000):
    payload = base64.urlsafe_b64encode(json.dumps({'exp': expiry}).encode()).decode().rstrip('=')
    return {'auth_mode': 'chatgpt', 'tokens': {'access_token': 'header.' + payload + '.signature',
            'id_token': 'synthetic-id', 'refresh_token': 'synthetic-refresh', 'account_id': 'account-1'}}


class SharedAuthTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.credentials = Credentials(self.root)
        self.credentials.put(REF, json.dumps(login()), file=True)

    def current(self):
        return json.loads(Path(self.credentials.environment()[REF]).read_text())

    def test_parallel_snapshots_never_contain_refresh_authority(self):
        renew = Mock()
        with ThreadPoolExecutor(max_workers=3) as pool:
            values = list(pool.map(lambda _: snapshot(self.root, REF, 5000, renew), range(3)))
        for value in values:
            self.assertEqual(value['auth_mode'], 'chatgptAuthTokens')
            self.assertEqual(value['tokens']['refresh_token'], '')
            self.assertEqual(value['tokens']['access_token'], login()['tokens']['access_token'])
        self.assertTrue(all(c.kwargs['reconcile'] for c in renew.call_args_list))
        self.assertEqual(self.current(), login())

    def test_concurrent_expiring_workers_refresh_only_once(self):
        calls = []
        def renew(directory, *, reconcile):
            if not reconcile:
                calls.append(1)
                write_json(directory / 'auth.json', login(20000))
        with ThreadPoolExecutor(max_workers=3) as pool:
            values = list(pool.map(lambda _: snapshot(self.root, REF, 10000, renew), range(3)))
        self.assertEqual(len(calls), 1)
        self.assertEqual(expires_at(self.current()), 20000)
        self.assertTrue(all(expires_at(v) == 20000 for v in values))

    def test_crash_after_rotation_recovers_without_reusing_old_refresh(self):
        def crash(directory, *, reconcile):
            if not reconcile:
                write_json(directory / 'auth.json', login(20000))
                raise RuntimeError('controller stopped')
        with self.assertRaises(RuntimeError):
            snapshot(self.root, REF, 10000, crash)
        self.assertEqual(expires_at(self.current()), 10000)
        renew = Mock()
        value = snapshot(self.root, REF, 10000, renew)
        self.assertEqual(expires_at(value), 20000)
        self.assertEqual(expires_at(self.current()), 20000)
        self.assertTrue(all(c.kwargs['reconcile'] for c in renew.call_args_list))

    def test_rotated_refresh_with_same_expiry_is_preserved_after_restart(self):
        def crash(directory, *, reconcile):
            if not reconcile:
                value = login(); value['tokens']['refresh_token'] = 'rotated-refresh'
                write_json(directory / 'auth.json', value)
                raise RuntimeError()
        with self.assertRaises(RuntimeError): snapshot(self.root, REF, 10000, crash)
        snapshot(self.root, REF, 5000, Mock())
        self.assertEqual(self.current()['tokens']['refresh_token'], 'rotated-refresh')

    def test_runner_only_delivers_access_snapshot_to_worker(self):
        # The default configuration: a single Codex run gets the same snapshot.
        config = validate({'provider_auth_file_env': REF, 'provider_environment': []})
        runner = ContainerRunner(config, environ=self.credentials.environment())
        runner.inspect = Mock(return_value={'status': 'created', 'id': 'worker'})
        runner.call = Mock()
        job = {'id': 'job', 'fenced': False, 'deadline': 5000}
        with patch('forge.factory.runner.assignment_note', return_value={}), \
                patch('forge.factory.codex_auth.renew_in_container'):
            runner._prepare_credentials(job)
        raw = runner.call.call_args.kwargs['input']
        with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
            delivered = json.load(archive.extractfile('credentials.json'))
        self.assertEqual(delivered['FORGE_HARNESS_AUTH']['tokens']['refresh_token'], '')
        self.assertNotIn('GH_TOKEN', delivered)
        self.assertNotIn(b'synthetic-refresh', raw)
        self.assertNotIn('synthetic-refresh', json.dumps(runner.call.call_args_list, default=str))

    def test_retired_parallel_setting_is_accepted_and_ignored(self):
        for value in (True, False):
            self.assertNotIn('codex_parallel_auth', validate({'codex_parallel_auth': value}))

    def test_scrub_redacts_labelled_refresh_tokens(self):
        for text in ('{"refresh_token": "opaque-refresh-value"}', 'refresh_token=opaque-refresh-value&x=1',
                     '"refreshToken":"opaque-refresh-value"', '{\\"refresh_token\\": \\"opaque-refresh-value\\"}'):
            scrubbed = scrub(text)
            self.assertNotIn('opaque-refresh-value', scrubbed, text)
            self.assertIn('[REDACTED]', scrubbed)

    def test_reconnect_does_not_restore_old_staged_credentials(self):
        def crash(directory, *, reconcile):
            if not reconcile:
                write_json(directory / 'auth.json', login(30000))
                raise RuntimeError()
        with self.assertRaises(RuntimeError): snapshot(self.root, REF, 10000, crash)
        new = login(20000); new['tokens']['account_id'] = 'account-2'
        self.credentials.put(REF, json.dumps(new), file=True)
        value = snapshot(self.root, REF, 10000, Mock())
        self.assertEqual(value['tokens']['account_id'], 'account-2')
        self.assertEqual(expires_at(value), 20000)

    def test_changed_account_or_insufficient_lifetime_fail_closed(self):
        for value, kept in ((login(9000), login(9000)), ({**login(20000), 'tokens': {**login(20000)['tokens'], 'account_id': 'other'}}, login())):
            self.credentials.put(REF, json.dumps(login()), file=True)
            def renew(directory, *, reconcile):
                if not reconcile: write_json(directory / 'auth.json', value)
            with self.assertRaises(ValueError): snapshot(self.root, REF, 10000, renew)
            self.assertEqual(self.current(), kept)  # Renewed but too short: saved all the same, its old code is used up.

    def test_invalid_expiry_is_never_dispatched(self):
        for token in ('opaque', 'x.e30.y', 'x.invalid.y'):
            value = login(); value['tokens']['access_token'] = token
            self.credentials.put(REF, json.dumps(value), file=True)
            with self.assertRaises(ValueError): snapshot(self.root, REF, 5000, Mock())

    def test_an_access_only_copy_never_replaces_the_managed_login(self):
        # Live incident: an access-only copy was saved back and the login
        # could no longer renew.
        import hashlib
        stored = Path(self.credentials.environment()[REF]).read_bytes()
        copy = {'auth_mode': 'chatgptAuthTokens', 'tokens': {**login()['tokens'], 'refresh_token': ''}}
        def tar(text):
            content = io.BytesIO()
            with tarfile.open(fileobj=content, mode='w') as archive:
                raw = text.encode(); member = tarfile.TarInfo('f'); member.size = len(raw)
                archive.addfile(member, io.BytesIO(raw))
            return Mock(stdout=content.getvalue())
        def call(argv, **kwargs):
            return tar(hashlib.sha256(stored).hexdigest()) if argv[1].endswith('.forge-auth-origin') else tar(json.dumps(copy))
        config = validate({'provider': 'codex', 'provider_auth_file_env': REF, 'provider_environment': []})
        runner = ContainerRunner(config, environ=self.credentials.environment())
        runner.call = Mock(side_effect=call)
        self.assertEqual(runner.refresh_auth({'id': 'worker'}), 'access_only')
        self.assertEqual(self.current(), login())

    def test_renewable_logins(self):
        self.assertIsNone(renewable(login()))
        self.assertEqual(renewable({'auth_mode': 'chatgptAuthTokens', 'tokens': login()['tokens']}), 'access_only')
        self.assertEqual(renewable({'auth_mode': 'chatgpt', 'tokens': {**login()['tokens'], 'refresh_token': ''}}), 'access_only')
        self.assertEqual(renewable(None), 'unreadable')

    def test_refresh_container_uses_no_repository_or_secret_arguments(self):
        runner = Mock()
        runner.config = validate({'image': 'sha256:' + 'a'*64})
        runner.call.side_effect = [Mock(stdout=b''), Mock(), Mock(),
                                  Mock(stdout=json.dumps([{'State': {'Running': False, 'ExitCode': 0}}]).encode()), Mock()]
        renew_in_container(runner, self.root, reconcile=False)
        argv = runner.call.call_args_list[1].args[0]
        self.assertIn('--read-only', argv)
        self.assertIn('--cap-drop', argv)
        self.assertIn('none', argv)
        self.assertNotIn('synthetic-refresh', str(argv))
        self.assertNotIn('/work/repository', str(argv))


CLAUDE = 'FORGE_SETUP_CLAUDE_AUTH'


def claude(expiry=10000, code='synthetic-refresh', key='synthetic-key'):
    return {'claudeAiOauth': {'accessToken': key, 'refreshToken': code, 'expiresAt': expiry * 1000, 'scopes': ['one']}}


class ClaudeLoginTests(unittest.TestCase):
    """Forge renews the login. No worker ever holds the code that does, and nothing a worker leaves is saved."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root, self.credentials = Path(directory.name), Credentials(Path(directory.name))
        self.credentials.put(CLAUDE, json.dumps(claude()), file=True)
        config = validate({'provider': 'claude', 'provider_auth_file_env': CLAUDE, 'provider_environment': []})
        self.runner = ContainerRunner(config, environ=self.credentials.environment())
        self.runner.call = Mock()

    def current(self):
        return json.loads(Path(self.credentials.environment()[CLAUDE]).read_text())

    def snapshot(self, until, renew):
        return snapshot(self.root, CLAUDE, until, renew, kind=claude_auth)

    def test_three_workers_at_once_renew_it_once(self):
        """What lost the login on 29 December."""
        asked = []
        def renew(directory, *, reconcile):
            if not reconcile:
                asked.append(json.loads((directory / '.credentials.json').read_text())['claudeAiOauth'])
                write_json(directory / '.credentials.json', claude(20000, 'second', 'new-key'))
        with ThreadPoolExecutor(max_workers=3) as pool:
            given = [value['claudeAiOauth'] for value in pool.map(lambda _: self.snapshot(10000, renew), range(3))]
        self.assertEqual([(login['refreshToken'], login['expiresAt']) for login in asked], [('synthetic-refresh', 1)])
        self.assertEqual([(login['accessToken'], login['refreshToken']) for login in given], [('new-key', '')] * 3)
        self.assertEqual(self.current(), claude(20000, 'second', 'new-key'))

    def test_a_key_that_outlives_the_job_is_not_renewed(self):
        renew = Mock()
        self.assertEqual(self.snapshot(5000, renew), claude(code=''))
        self.assertTrue(all(call.kwargs['reconcile'] for call in renew.call_args_list))

    def test_a_refused_renewal_keeps_the_login_and_a_later_one_can_work(self):
        def refused(directory, *, reconcile):
            if not reconcile:
                write_json(directory / '.credentials.json', claude(0, '', ''))
        with self.assertRaises(ValueError):
            self.snapshot(10000, refused)
        self.assertEqual(self.current(), claude())
        def works(directory, *, reconcile):
            if not reconcile:
                write_json(directory / '.credentials.json', claude(20000, 'second'))
        self.assertEqual(self.snapshot(10000, works), claude(20000, ''))

    def test_a_renewal_that_a_crash_cut_off_is_found_again(self):
        def crash(directory, *, reconcile):
            if not reconcile:
                write_json(directory / '.credentials.json', claude(20000, 'second'))
                raise RuntimeError('stopped')
        with self.assertRaises(RuntimeError):
            self.snapshot(10000, crash)
        self.assertEqual(self.snapshot(10000, Mock()), claude(20000, ''))
        self.assertEqual(self.current(), claude(20000, 'second'))

    def test_a_worker_is_given_no_renewal_code_and_what_it_leaves_is_never_saved(self):
        self.runner.inspect = Mock(return_value={'status': 'created', 'id': 'worker'})
        with patch('forge.factory.runner.assignment_note', return_value={}), patch('forge.factory.codex_auth.renew_in_container'):
            self.runner._prepare_credentials({'id': 'job', 'fenced': False, 'deadline': 5000})
        self.assertNotIn(b'synthetic-refresh', self.runner.call.call_args.kwargs['input'])
        for left in (claude(0, '', ''), claude(20000, '', 'changed')):
            def call(argv, **kwargs):
                content = io.BytesIO()
                with tarfile.open(fileobj=content, mode='w') as archive:
                    raw = ('a' * 64 if argv[1].endswith('.forge-auth-origin') else json.dumps(left)).encode()
                    member = tarfile.TarInfo('f'); member.size = len(raw)
                    archive.addfile(member, io.BytesIO(raw))
                return Mock(stdout=content.getvalue())
            self.runner.call = Mock(side_effect=call)
            self.assertEqual((self.runner.refresh_auth({'id': 'worker'}), self.current()), ('access_only', claude()))

    def test_a_key_that_was_refused_early_is_renewed_before_the_next_job(self):
        self.runner.distrust_login()
        self.assertEqual(self.current()['claudeAiOauth']['refreshToken'], 'synthetic-refresh')
        renew = Mock(side_effect=lambda directory, *, reconcile: reconcile or write_json(directory / '.credentials.json', claude(20000, 'second', 'new-key')))
        self.assertEqual(self.snapshot(5000, renew), claude(20000, '', 'new-key'))

    def test_the_renewal_has_its_own_container_and_no_repository(self):
        def call(argv, **kwargs):
            return Mock(stdout=json.dumps([{'State': {'Running': False, 'ExitCode': 0}}]).encode() if argv[1] == 'inspect' else b'')
        self.runner.call = Mock(side_effect=call)
        self.runner.config = {**self.runner.config, 'image': 'image', 'network': 'workers', 'proxy': 'http://proxy'}
        self.runner.seccomp_policy = Mock(return_value='/policy.json')
        renew_in_container(self.runner, self.root, reconcile=False, kind=claude_auth)
        made = next(c.args[0] for c in self.runner.call.call_args_list if c.args[0][0] == 'create')
        self.assertEqual(made.count('--mount'), 1)
        self.assertIn('CLAUDE_CONFIG_DIR=/work/home/.claude', made)
        self.assertIn('seccomp=/policy.json', made)  # Without its sandbox Claude Code stops, maybe halfway through a renewal.
        self.assertIn('PATH=/opt/forge/claude-tools:/usr/local/bin:/usr/bin:/bin', made)
        self.assertFalse([part for part in made if 'synthetic' in str(part)])


if __name__ == '__main__':
    unittest.main()
