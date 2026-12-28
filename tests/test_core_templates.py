import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from forge.core import templates
from forge.core.types import Check, Finding, Issue, Missing, Run, Work
from forge.factory import build_environment
from forge.harnesses.registry import adapter

ROOT = Path(__file__).resolve().parents[1]
OID, BASE = 'a' * 40, 'b' * 40
FACTS = {'version': 1, 'providers': {'codex': '1.0.0'}, 'services': {},
         'tools': {'git': '2.47.3', 'python': '3.12.4', 'node': '24.1.0', 'npm': '11.3.0', 'pnpm': '10.23.0',
                   'cc': '14.2.0', 'chromium': '140.0.1', 'sqlite': '3.51.3'}}
LOADED = {t.name: t for t in templates.load()}


def changed(source='reviewer', /, **fields):
    text = (templates.DIRECTORY / (source + '.toml')).read_text().splitlines()
    kept = [line for line in text if line.split(' = ')[0] not in fields]
    return '\n'.join(kept + [f'{key} = {json.dumps(value)}' for key, value in fields.items()]).encode()


def work(**fields):
    return Work(**{**dict(id='w1', repository_id=7, repository='example/project', goal='Show the date', done_when=('It is shown',),
        risk='normal', needs=(), state='building', issues=(Issue(3, 'Date', 'Add a date', 'h', 'h'),),
        scope_hash='s1', base_branch='main'), **fields})


def run(name='builder', **fields):
    return Run(**{**dict(id='r1', work_id='w1', ordinal=1, template=name, template_hash=LOADED[name].hash, provider='codex',
        model=None, input_oid=OID, base_oid=BASE, scope_hash='s1', fence='f', state='starting', started_at=0,
        minutes_reserved=45), **fields})


class LoadTests(unittest.TestCase):
    def test_the_four_templates_load_and_only_the_builder_writes(self):
        self.assertEqual(set(LOADED), {'planner', 'builder', 'reviewer', 'security'})
        self.assertEqual([t.name for t in LOADED.values() if t.code == 'write'], ['builder'])
        self.assertEqual(len({t.hash for t in LOADED.values()}), 4)

    def test_a_file_above_its_ceiling_fails_to_load(self):
        for name, fields in (('reviewer', {'code': 'write'}), ('reviewer', {'model': 'any'}), ('reviewer', {'minutes': 51}),
                             ('reviewer', {'minutes': 0}), ('reviewer', {'network': 'internet'}), ('planner', {'network': 'packages'}),
                             ('security', {'services': ['postgres']}), ('builder', {'services': ['docker']})):
            with self.subTest(name=name, fields=fields), self.assertRaisesRegex(templates.TemplateError, 'more than'):
                templates.parse(changed(name, **fields), name)

    def test_unknown_missing_and_malformed_fields_are_refused(self):
        for fields in ({'credentials': 'github'}, {'minutes': True}, {'minutes': '20'}, {'tools': 'git'}, {'tools': ['git; rm']},
                       {'tools': ['git', 'git']}, {'gets': ['secrets']}, {'returns': 'merge'}, {'name': 'other'},
                       {'job': ' '}, {'job': 'x' * 301}):
            with self.subTest(fields=fields), self.assertRaises(templates.TemplateError):
                templates.parse(changed(**fields), 'reviewer')
        with self.assertRaisesRegex(templates.TemplateError, 'minutes'):
            templates.parse(changed().replace(b'minutes = 20', b''), 'reviewer')


class MatchTests(unittest.TestCase):
    def test_needs_choose_the_template_with_the_narrowest_access(self):
        full = templates.parse(changed('builder', name='builder-full', services=['postgres', 'redis']), 'builder-full')
        every = (full, *LOADED.values())
        names = lambda needs: [t.name for t in templates.match(needs, every)]
        self.assertEqual(names(['postgres', 'mac']), ['builder-full'])
        self.assertEqual(names(['chromium', 'mac']), ['reviewer', 'builder', 'builder-full'])
        self.assertEqual(names(['sqlite>=3.51']), ['reviewer', 'builder', 'builder-full'])
        for need in ('sqlite>=3.52', 'xcode', 'postgres>=16', 'not a need'):
            self.assertEqual(names([need]), [], need)

    def test_preflight_names_each_missing_tool_version_service_and_provider(self):
        self.assertEqual(templates.preflight(LOADED['builder'], 'codex', FACTS), ())
        facts = {**FACTS, 'tools': {**FACTS['tools'], 'sqlite': '3.46.1'}}
        del facts['tools']['pnpm']
        full = templates.parse(changed('builder', services=['postgres']), 'builder')
        missing = templates.preflight(full, 'claude', facts)
        self.assertEqual([(m.kind, m.name) for m in missing],
                         [('tool', 'pnpm'), ('tool', 'sqlite>=3.51.3'), ('service', 'postgres'), ('tool', 'claude')])
        self.assertIn('3.46.1', missing[1].why)
        self.assertIsInstance(missing[0], Missing)

    def test_versions_compare_as_numbers(self):
        for found, ready in (('3.51.10', True), ('3.52', True), ('4', True), ('3.51', False), ('3.9.9', False)):
            facts = {**FACTS, 'tools': {**FACTS['tools'], 'sqlite': found}}
            self.assertEqual(not templates.preflight(LOADED['builder'], 'codex', facts), ready, found)

    def test_image_facts_must_be_a_real_manifest(self):
        self.assertEqual(templates.image_facts(json.dumps(FACTS)), FACTS)
        for bad in ({}, [], {**FACTS, 'version': 2}, {**FACTS, 'tools': {'git': 'latest'}}, {**FACTS, 'tools': {'git': None}}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                templates.image_facts(json.dumps(bad))


class AssignmentTests(unittest.TestCase):
    def test_a_worker_gets_the_work_and_nothing_about_forge(self):
        findings = (Finding('app.py', 3, 'Wrong date'),)
        tests = (Check('w1', 'tests', OID, BASE, 's1', 'changes', 0, findings),)
        self.assertEqual(templates.assignment(work(), run(), findings, tests), {
            'goal': 'Show the date', 'done_when': ['It is shown'], 'issues': [{'number': 3, 'title': 'Date', 'text': 'Add a date'}],
            'checkout': '/work/repository', 'commit': OID, 'findings': [{'file': 'app.py', 'line': 3, 'problem': 'Wrong date'}],
            'test_results': [{'name': 'tests', 'verdict': 'changes', 'findings': [{'file': 'app.py', 'line': 3, 'problem': 'Wrong date'}]}],
            'minutes': 45})
        for name in LOADED:
            note = templates.launch(work(needs=('mac',)), run(name))
            seen = note['prompt'] + json.dumps(note['result_schema'])
            self.assertNotRegex(seen.lower(), r'forge|supervisor|github|label|merge')

    def test_each_template_gets_only_what_it_declares(self):
        findings = (Finding('app.py', 3, 'Wrong date'),)
        self.assertEqual(set(templates.assignment(work(), run('planner'), findings)), {'issues', 'checkout', 'commit', 'minutes'})
        security = templates.assignment(work(), run('security'), findings)
        self.assertEqual(security['base'], BASE)
        self.assertNotIn('findings', security)
        self.assertEqual(templates.assignment(work(needs=('mac',)), run())['tested_separately'], ['mac'])

    def test_another_scope_commit_or_template_version_is_refused(self):
        with self.assertRaises(ValueError):
            templates.assignment(work(scope_hash='s2'), run())
        with self.assertRaises(ValueError):
            templates.assignment(work(), run(), (), (Check('w1', 'tests', BASE, BASE, 's1', 'pass', 0),))
        with self.assertRaises(templates.TemplateError):
            templates.assignment(work(), run(template_hash='old'))


class HarnessTests(unittest.TestCase):
    def launched(self, name, report, head=OID):
        """Run the real harness with a template; only git, the sandbox and the provider are replaced."""
        note = {**templates.launch(work(), run(name)), 'input_manifest': {'base_oid': BASE},
                'source_input': {'base_oid': BASE, 'input_oids': [OID]}}
        harness = runpy.run_path(str(ROOT / 'forge/factory/harness.py'))
        with tempfile.TemporaryDirectory() as temporary:
            (Path(temporary) / 'note').write_text(json.dumps(note))
            provider, export = Mock(return_value=0), Mock(return_value=True)
            git = Mock(return_value=SimpleNamespace(returncode=0, stdout=head, stderr=''))
            with patch.dict(harness['main'].__globals__, prepare_environment=lambda *a: {}, begin_agent=Mock(), export_child=export), \
                 patch.object(Path, 'is_file', return_value=True), patch('subprocess.run', git), \
                 patch.dict(os.environ, FORGE_ASSIGNMENT=str(Path(temporary) / 'note')), \
                 patch('runpy.run_path', return_value={'adapter': lambda _: {'run': provider}}):
                self.assertEqual(harness['main'](), 0)
            result = Path(temporary) / 'result.json'
            result.write_text(json.dumps(report))
            kept = harness['export_child']({'template': {}, 'input_manifest': note['input_manifest']}, temporary, [],
                                           lambda *a: git(), result_path=result)
            return provider, export, [call.args[0] for call in git.call_args_list if call.args], kept, json.loads(result.read_text())

    def test_only_a_change_leaves_the_container(self):
        done = {'outcome': 'done', 'change': {'commit': OID}}
        provider, export, commands, kept, report = self.launched('builder', done)
        self.assertEqual(provider.call_args.args[3], templates.forms.schema(LOADED['builder']))
        self.assertIn(['git', '-C', '/work/repository', 'checkout', '--detach', OID], commands)
        self.assertIn(['git', '-C', '/work/repository', 'checkout', '-B', 'work'], commands)
        export.assert_called_once()
        self.assertEqual((kept, report), (True, done))
        for name in ('reviewer', 'security', 'planner'):
            _, export, commands, _, _ = self.launched(name, done)
            export.assert_not_called()
            self.assertFalse([c for c in commands if '-B' in c])

    def test_a_commit_that_is_not_checked_out_becomes_a_failed_result(self):
        *_, kept, report = self.launched('builder', {'outcome': 'done', 'change': {'commit': BASE}})
        self.assertFalse(kept)
        self.assertEqual((report['outcome'], report['change']), ('failed', None))

    def test_providers_receive_the_prompt_alone_and_enforce_the_form(self):
        note = templates.launch(work(), run())
        for name in ('codex', 'claude'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temporary:
                root, module, sent = Path(temporary), adapter(name), Mock(return_value=(0, []))
                spaces = {'Path': lambda path: root / Path(path).name}
                if name == 'codex':
                    spaces['prepare_tool_environment'] = lambda *a: {}
                    module['EXECUTION']['stream'] = sent
                else:
                    sent.return_value = (1, '')
                    spaces['collect'] = sent
                with patch.dict(module['run'].__globals__, spaces), patch('runpy.run_path', return_value={}), patch('builtins.print'), \
                     patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0)):
                    module['run'](note, root, {}, note['result_schema'])
                args, prompt = sent.call_args.args[:2]
                self.assertEqual(prompt, note['prompt'])
                if name == 'codex':
                    path = args[args.index('--output-schema') + 1]
                    self.assertEqual((path, args[-1]), (str(root / 'result-schema.json'), '-'))
                    self.assertEqual(json.loads(Path(path).read_text()), note['result_schema'])
                else:
                    self.assertEqual(json.loads(args[args.index('--json-schema') + 1]), note['result_schema'])

    def test_a_broken_image_is_never_reported_as_the_workers_result(self):
        with self.assertRaises(build_environment.EnvironmentNotReady):
            build_environment.blocked(templates.launch(work(), run()), 'Not ready')


class ToolsManifestTests(unittest.TestCase):
    def setUp(self):
        self.tools = runpy.run_path(str(ROOT / 'deploy/runner/tools_manifest.py'))

    def test_versions_are_read_from_the_tools_and_services_only_where_installed(self):
        shown = lambda argv, **_: SimpleNamespace(stdout='db version v8.0.4' if argv[0] == 'mongod' else argv[0] + ' (Debian 14.2.0-19) 14.2.0')
        with patch('subprocess.run', shown), patch('shutil.which', lambda name: name == 'mongod'):
            found = self.tools['collect']()
        self.assertEqual(found['services'], {'mongodb': '8.0.4'})
        self.assertEqual(found['tools']['cc'], '14.2.0')
        declared = {templates.REQUIREMENT.match(tool)[1] for t in LOADED.values() for tool in t.tools}
        self.assertLessEqual(declared, set(found['tools']))
        self.assertEqual(set(self.tools['SERVICES']), set(templates.SERVICES))
        with patch('subprocess.run', return_value=SimpleNamespace(stdout='none')), self.assertRaisesRegex(RuntimeError, 'git'):
            self.tools['collect']()

    def test_the_environment_check_refuses_an_image_that_differs_from_its_manifest(self):
        with tempfile.TemporaryDirectory() as temporary:
            manifest = Path(temporary) / 'tools.json'
            manifest.write_text(json.dumps(FACTS))
            space, found = self.tools['check'].__globals__, {'tools': dict(FACTS['tools']), 'services': {}}
            with patch.dict(space, MANIFEST=manifest, collect=lambda: found):
                self.tools['check']()
                found['tools']['sqlite'] = '3.46.1'
                with self.assertRaisesRegex(RuntimeError, 'sqlite is 3.46.1; the image recorded 3.51.3'):
                    self.tools['check']()

    def test_both_images_record_it_and_a_change_rebuilds_them(self):
        from forge import host_update
        for name in ('Dockerfile', 'Dockerfile.full'):
            self.assertIn('python3 /opt/forge/tools_manifest.py', (ROOT / 'deploy/runner' / name).read_text())
        self.assertIn('deploy/runner/tools_manifest.py', host_update.RUNNER_INPUTS)
        self.assertIn('!deploy/runner/tools_manifest.py', (ROOT / '.dockerignore').read_text())


if __name__ == '__main__':
    unittest.main()
