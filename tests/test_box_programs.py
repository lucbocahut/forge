"""How Claude Code and Codex are started and read. Without a login: nothing here proves that they work."""
import json
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory
import tomllib
from types import SimpleNamespace
import unittest

INSIDE = Path(__file__).parents[1] / 'forge/box/inside'
NUMBER, LOGIN = '01a2c249-d4ab-70b1-9a0c-b14639a0f0e3', {'key': 'invented-login-key'}


class ProgramTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(); self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)

    def job(self, name, **task):
        home = self.home / name
        home.mkdir(exist_ok=True)
        return SimpleNamespace(home=home, repository=Path('/work/repository'), env={'PATH': '/usr/bin', 'HTTPS_PROXY': 'http://forge-egress:3128'},
                               task={'fence': 'f1', 'code': 'read', 'instructions': 'Look.', 'facts': {}, 'schema': {}, 'model': 'small', **task})

    def each(self):
        for name, place in (('claude', '.claude/.credentials.json'), ('codex', '.codex/auth.json')):
            with self.subTest(name):
                yield name, runpy.run_path(str(INSIDE / (name + '.py'))), place

    def test_the_login_is_only_in_its_private_file(self):
        for name, program, place in self.each():
            job = self.job(name)
            argv, text, env, _ = program['command'](job, {'login': dict(LOGIN)}, None)
            self.assertNotIn(LOGIN['key'], json.dumps([argv, text, env]))
            self.assertEqual((job.home / place).stat().st_mode & 0o777, 0o600)
            self.assertEqual([p for p in job.home.rglob('*') if p.is_file() and LOGIN['key'] in p.read_text()], [job.home / place])

    def test_git_does_not_see_the_device_that_claudes_sandbox_lays_over_a_name(self):
        repository = self.home / 'repository'
        (repository / '.git/info').mkdir(parents=True)
        (repository / '.git/info/exclude').write_text('/packages')
        job = self.job('claude')
        job.repository = repository
        runpy.run_path(str(INSIDE / 'claude.py'))['command'](job, {}, None)
        self.assertEqual((repository / '.git/info/exclude').read_text().split(), ['/packages', '/.mcp.json'])

    def test_nothing_that_would_switch_the_sandbox_off(self):
        for name, program, _ in self.each():
            argv = ' '.join(program['command'](self.job(name), {}, None)[0])
            self.assertNotRegex(argv, 'bypass|dangerously|full-access|danger')
        policy = json.loads((INSIDE / 'claude-policy.json').read_text())
        self.assertTrue(policy['sandbox']['enabled'] and policy['sandbox']['failIfUnavailable'] and not policy['sandbox']['allowUnsandboxedCommands'])
        self.assertIn('/work/home', policy['sandbox']['filesystem']['denyRead'])
        self.assertIn('"/work/home" = "deny"', (INSIDE / 'codex-policy.toml').read_text())

    def test_only_a_session_with_a_phone_or_a_mac_gets_its_tools_and_only_those_the_policy_names(self):
        policy = tomllib.loads((INSIDE / 'codex-policy.toml').read_text())['mcp_servers']
        allowed = json.loads((INSIDE / 'claude-policy.json').read_text())['allowedMcpServers']
        for name, program, _ in self.each():
            for has in ((), ('phone',), ('mac',), ('phone', 'mac')):
                job = self.job(name, **dict.fromkeys(has, True))
                argv = program['command'](job, {}, None)[0]
                if name == 'claude':
                    servers = json.loads(argv[argv.index('--mcp-config') + 1])['mcpServers']
                    self.assertEqual([{'serverCommand': [s['command'], *s['args']]} for s in servers.values()], [a for a, n in zip(allowed, ('phone', 'mac'), strict=True) if n in has])
                    self.assertEqual([n for n in ('phone', 'mac') if 'mcp__' + n in argv[argv.index('--allowedTools') + 1]], list(has))
                else:
                    config = tomllib.loads((job.home / '.codex/config.toml').read_text())
                    self.assertEqual({n: {'identity': {'command': s['command']}} for n, s in config.get('mcp_servers', {}).items()}, {n: p for n, p in policy.items() if n in has})
                    self.assertEqual([n for n in ('phone', 'mac') if f'mcp__{n}__' in config['developer_instructions']], list(has))

    def test_an_inspector_has_no_tool_to_change_files(self):
        program = runpy.run_path(str(INSIDE / 'claude.py'))
        tools = lambda code: (lambda argv: argv[argv.index('--tools') + 1])(program['command'](self.job('claude', code=code), {}, None)[0])
        self.assertEqual((tools('read'), 'Edit' in tools('write')), ('Bash,Read,Glob,Grep', True))

    def test_a_conversation_goes_from_one_home_to_another(self):
        for name, program, _ in self.each():
            one, two = self.job(name + '1', conversation=NUMBER), self.job(name + '2', conversation=NUMBER)
            (self.home / 'talk').write_text('what was said')
            self.assertEqual(program['restore'](one, self.home / 'talk'), NUMBER)
            self.assertEqual(program['conversation'](one), NUMBER)
            self.assertEqual(program['restore'](two, one.home / 'conversation'), NUMBER)
            self.assertIn(NUMBER, program['command'](two, {}, NUMBER)[0])
            self.assertIsNone(program['conversation'](self.job(name + '3')))
            with self.assertRaises(ValueError):
                program['restore'](self.job(name + '1', conversation='../../x'), self.home / 'talk')

    def test_how_it_ended(self):
        claude, codex = (runpy.run_path(str(INSIDE / f))['outcome'] for f in ('claude.py', 'codex.py'))
        job, line = self.job('x'), lambda **v: (json.dumps({'type': 'result', **v}) + '\n').encode()
        self.assertEqual(claude(job, 0, b'noise\n' + line(structured_output={'outcome': 'done'}, usage={'input_tokens': 20, 'cache_creation_input_tokens': 279, 'cache_read_input_tokens': 9938, 'output_tokens': 197})),
                         {'status': 'ok', 'answer': {'outcome': 'done'}, 'tokens': {'in': 10237, 'cached': 9938, 'out': 197}})
        self.assertEqual(codex(job, 1, b'{"type":"turn.completed","usage":{"input_tokens":23099,"cached_input_tokens":19905,"output_tokens":24}}')['tokens'], {'in': 23099, 'cached': 19905, 'out': 24})
        self.assertIsNone(claude(job, 1, b'')['tokens'])
        for status, why in ((401, 'signed out'), (429, 'limit'), (529, 'busy')):
            self.assertEqual(claude(job, 1, line(is_error=True, api_error_status=status))['why'], why)
        self.assertEqual(claude(job, 0, b'I am done, all passed')['status'], 'failed')
        (job.home / 'answer.json').write_text('{"outcome": "done"}')
        self.assertEqual(codex(job, 0, b'{"type":"turn.completed"}')['status'], 'ok')
        self.assertEqual(codex(job, 1, b'{"type":"turn.failed","error":{}}')['status'], 'refused')
        self.assertEqual(codex(job, 1, b'')['status'], 'failed')


if __name__ == '__main__':
    unittest.main()
