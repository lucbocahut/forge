from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from forge.agents import build, capabilities, files, forms, prove, trial

EXAMPLES = Path(files.__file__).parent / 'examples'
KNOWN = (*build.ORDER, *capabilities.CONNECTED)
LAYERS = ('web', 'database', 'browser')
OK = 'name = "a"\nkind = "inspector"\nlooks_at = "code"\nmodel = "codex"\n'


def result(code=0, out='', err=''):
    return subprocess.CompletedProcess((), code, out, err)


class Files(unittest.TestCase):
    def test_the_examples_are_good(self):
        agents = files.read(EXAMPLES, KNOWN)
        self.assertEqual({a.kind for a in agents.values()}, {'builder', 'inspector', 'watch'})
        for agent in agents.values():
            self.assertEqual(agent.code == 'write', agent.kind == 'builder')
            self.assertEqual(agent.alone, 'iphone' in agent.needs)
        self.assertEqual((agents['hoot'].code, agents['hoot'].network), ('none', 'none'))

    def test_the_model_is_one_setting(self):
        known = {}
        for model, both in (('claude', ('claude', '')), ('claude/haiku', ('claude', 'haiku')), ('codex/gpt-6.2-sol', ('codex', 'gpt-6.2-sol'))):
            agent = files.parse(OK.replace('codex', model))
            self.assertEqual((agent.program, agent.model), both)
            known[replace(agent, program='', model='')] = 1
        self.assertEqual(len(known), 1)            # nothing else about the agent moves with it
        for bad in ('grok', 'claude/', 'claude/a b', 'claude/--x', '/haiku', 'Claude'):
            with self.subTest(bad), self.assertRaises(files.Refused):
                files.parse(OK.replace('codex', bad))

    def test_bad_files_are_refused(self):
        for extra in ('memry = 3', 'code = "write"', 'role = "code"', 'network = "packages"', 'network = "internet"', 'memory = 0',
                      'memory = true', 'minutes = 9999', 'alone = "yes"', 'needs = ["warp"]', 'needs = ["web", "web"]',
                      'needs = "web"', 'needs = ["../web"]', 'size = "small"', 'name = "b"', 'token = "x"', 'machine = "mini"'):
            with self.subTest(extra), self.assertRaises(files.Refused):
                files.parse(OK + extra, known=KNOWN)
        for text in ('name = "a"', OK.replace('"a"', '"A b"'), OK.replace('code', 'boss'), OK.replace('inspector', 'boss'), OK.replace('inspector', 'builder'), OK.replace('looks_at = "code"', ''), '['):
            with self.subTest(text), self.assertRaises(files.Refused):
                files.parse(text)

    def test_a_file_can_be_narrower_than_its_role(self):
        agent = files.parse('name = "a"\nkind = "builder"\nmodel = "claude"\ncode = "read"\nnetwork = "none"')
        self.assertEqual((agent.code, agent.network, agent.memory, agent.minutes), ('read', 'none', 6, 45))

    def test_the_name_inside_is_the_name_of_the_file(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, 'b.toml').write_text(OK)
            with self.assertRaises(files.Refused):
                files.read(folder)


class Images(unittest.TestCase):
    def setUp(self):
        """Small invented layers, so these tests are about the rules and not about today's layers."""
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.layers = root / 'layers'
        for name in ('base', 'join', 'claude', 'codex', *LAYERS):
            (self.layers / name).mkdir(parents=True)
            (self.layers / name / 'Dockerfile').write_text(f'FROM {name}\n')
        (self.layers / 'browser/layer.toml').write_text('after = ["web"]\n')
        (root / 'inside').mkdir()
        (root / 'inside/job.py').write_text('pass\n')
        for name, value in (('LAYERS', self.layers), ('INSIDE', root / 'inside'), ('ORDER', LAYERS)):
            self.enterContext(mock.patch.object(build, name, value))
        self.agents = {name: files.parse(f'name = "{name}"\nkind = "builder"\nmodel = "{model}"\nneeds = {json.dumps(needs)}\nmemory = {memory}')
                       for name, model, needs, memory in (
                           ('juno', 'claude', LAYERS, 12), ('bolt', 'codex', ('web', 'database'), 8), ('big', 'codex/other', ('database', 'web'), 20),
                           ('cleo', 'codex', ('browser',), 6), ('pixel', 'codex', ('iphone',), 4))}

    def names(self, agent):
        return [step[0] for step in build.plan(self.agents[agent])]

    def test_same_input_same_name(self):
        self.assertEqual(self.names('juno'), self.names('juno'))
        self.assertEqual(self.names('bolt'), self.names('big'))   # memory, the exact model and the order of needs make no other image

    def test_a_layer_brings_what_it_stands_on(self):
        self.assertEqual([name.split(':')[0] for name in self.names('cleo')],
                         ['agents-base', 'agents-web', 'agents-browser', 'agents-model-codex', 'agents-image'])

    def test_only_what_changed_gets_a_new_name(self):
        before, bolt = self.names('juno'), self.names('bolt')
        (self.layers / 'browser/Dockerfile').write_text('FROM other\n')
        self.assertEqual([a == b for a, b in zip(before, self.names('juno'))], [True, True, True, False, True, False])
        self.assertEqual(self.names('bolt'), bolt)

    def test_nothing_is_built_twice(self):
        there, built = set(), []

        def run(*argv, **_):
            if argv[0] == 'image':
                return result(0, 'sha256:' + argv[-1]) if argv[-1] in there else result(1)
            built.append(argv[argv.index('--tag') + 1])
            there.add(built[-1])
            return result()
        image, _ = build.build(self.agents['bolt'], run)
        self.assertEqual(image, 'sha256:' + built[-1])
        count = len(built)
        _, took = build.build(self.agents['bolt'], run)
        self.assertEqual((len(built), set(took.values())), (count, {0}))
        build.build(self.agents['cleo'], run)
        self.assertEqual(len(built), count + 2)   # only the browser and the last step

    def test_a_failed_build_says_which_step(self):
        with self.assertRaisesRegex(RuntimeError, 'agents-base.*boom'):
            build.build(self.agents['bolt'], lambda *a, **_: result(1, '', 'boom'))

    def test_a_secret_never_goes_into_an_image(self):
        for name, text in (('.env', 'x'), ('server.key', 'x'), ('auth.json', '{}'), ('note.txt', 'ghp_' + 'a' * 36)):
            path = self.layers / 'web' / name
            path.write_text(text)
            with self.subTest(name), self.assertRaises(files.Refused):
                self.names('bolt')
            path.unlink()

    def test_everything_from_outside_is_pinned(self):
        for path in (Path(files.__file__).parent / 'layers').glob('*/Dockerfile'):
            for line in path.read_text().splitlines():
                if line.startswith('FROM ') and '${' not in line and line != 'FROM scratch':
                    self.assertRegex(line, r'@sha256:[0-9a-f]{64}')
                if 'npm install' in line:
                    self.assertRegex(line, r'--global \S+@\d+\.\d+\.\d+')

    def test_another_version_of_rust_is_named_and_never_fetched(self):
        with tempfile.TemporaryDirectory() as folder:
            place = Path(folder).resolve()
            (place / 'version').write_text('1.99.1\n')
            program = (Path(files.__file__).parent / 'layers/rust/cargo.py').read_text().replace('/usr/local/rust', folder)
            (place / 'bin').mkdir()
            (place / 'bin/cargo').write_text('#!/bin/sh\necho "real cargo $* in ${CARGO_HOME##*/}"\n')
            (place / 'bin/cargo').chmod(0o755)
            (place / 'cargo.py').write_text(program.replace('/opt/forge/cargo.toml', str(place / 'version')))
            (place / 'Cargo.lock').touch()
            for asked, fits in (('1.99.1', True), ('1.99', True), ('stable', True), ('1.99.2', False), ('1.100.0', False), ('nightly-2026-12-01', False)):
                (place / 'rust-toolchain.toml').write_text(f'[toolchain]\nchannel = "{asked}"\ntargets = ["aarch64-apple-ios"]\n')
                done = subprocess.run([sys.executable, '-I', str(place / 'cargo.py'), 'test'], cwd=place, capture_output=True, text=True, env={})
                with self.subTest(asked=asked):
                    self.assertEqual((done.returncode, done.stdout), (0, 'real cargo test in cargo-packages\n') if fits else (78, ''))
                    self.assertEqual(f'Rust {asked} is missing' in done.stderr, not fits)

    def test_the_runner_gets_exactly_what_it_needs(self):
        self.assertEqual(build.start(self.agents['bolt'], 'sha256:1'), {
            'image': 'sha256:1', 'program': 'codex', 'model': None, 'code': 'write', 'network': 'packages',
            'limits': {'memory_mb': 8192, 'disk_mb': 4096, 'processes': 1024, 'processor': 2, 'minutes': 45}})
        with self.assertRaises(files.Refused):
            build.build(self.agents['pixel'], None)

    def test_a_change_in_the_runner_rebuilds_only_the_last_step(self):
        before = self.names('juno')
        (build.INSIDE / 'job.py').write_text('changed\n')
        self.assertEqual([a == b for a, b in zip(before, self.names('juno'))], [True] * 5 + [False])


class Capabilities(unittest.TestCase):
    def test_only_a_proof_of_what_is_there_now_counts(self):
        bolt = files.parse('name = "bolt"\nkind = "builder"\nmodel = "codex"\nneeds = ["web", "database"]')
        when = '2026-12-29T10:00:00+00:00'
        offer = lambda name, provider='image', version='1', proved='1': capabilities.Offer(name, provider, version, proved, when)
        have = {o.capability: o for o in (offer('web'), offer('database'), offer('codex', 'connected'))}
        self.assertEqual(capabilities.missing(bolt, have, {'web': '1', 'database': '1'}), [])
        self.assertEqual(capabilities.load(capabilities.dump(have)), have)
        self.assertRegex(capabilities.missing(bolt, have, {'web': '2', 'database': '1'})[0], 'web: changed since the last proof')
        self.assertRegex(capabilities.missing(bolt, {**have, 'web': offer('web', proved='')})[0], 'never proven')
        del have['codex']
        self.assertRegex(capabilities.missing(bolt, have)[0], 'codex: not on this machine .*subscription')

    def test_a_proof_must_say_so(self):
        self.assertGreaterEqual(prove.prove('web', 'x', lambda *a, **_: result(0, 'proof-ok\n')), 0)
        for bad in (result(1, 'proof-ok\n'), result(0, ''), result(0, 'proof-ok\nand then an error')):
            with self.assertRaises(RuntimeError):
                prove.prove('web', 'x', lambda *a, **_: bad)


class Forms(unittest.TestCase):
    def answer(self, value=None, **changes):
        value = value or {'passed': True, 'findings': [], 'earlier': [], 'advice': [], 'looked_at': ['the difference']}
        return {'outcome': 'done', 'summary': 'Fine.', 'missing': [], 'why': None, 'result': value, **changes}

    def refused(self, kind, answer, **more):
        with self.assertRaises(forms.Wrong):
            forms.check(kind, answer if isinstance(answer, (str, bytes)) else json.dumps(answer), **more)

    def test_every_kind_of_agent_has_one_form(self):
        self.assertEqual(set(forms.RESULTS), {'inspector', *files.KINDS})

    def test_what_the_engine_could_not_use_is_refused_here(self):
        good = json.loads((EXAMPLES / 'answers/manager.json').read_text())
        forms.check('manager', json.dumps(good))
        for where, name, value in (('works', 'after', 2), ('works', 'after', 0), ('works', 'after', -1), ('works', 'after', {'job': 1}), ('works', 'issues', []), ('works', 'title', ' '),
                                   ('works', 'final', True), ('works', 'permit', 3), ('ask', 'advice', 2), ('ask', 'final', False), ('ask', 'options', []), ('ask', 'text', ''), ('go_on', 'why', None), ('go_on', 'work', None), ('go_on', 'lacks', 3), ('because', 'text', ' ')):
            bad = json.loads(json.dumps(good))
            bad['result'][where][0][name] = value
            with self.subTest(f'{name} {value}'):
                self.refused('manager', bad)
        good['result']['works'][1]['after'] = {'work': 4}
        forms.check('manager', json.dumps(good))

    def test_good_answers(self):
        self.assertTrue(forms.check('inspector', json.dumps(self.answer()))['result']['passed'])
        blocked = self.answer(outcome='blocked', result=None, missing=[{'kind': 'tool', 'name': 'psql', 'why': 'tests'}])
        self.assertEqual(forms.check('inspector', json.dumps(blocked))['outcome'], 'blocked')
        hidden = forms.check('inspector', json.dumps(self.answer(summary='Fi\u202ene\u200b.\x1b')))
        self.assertEqual(hidden['summary'], 'Fine.')

    def test_bad_answers(self):
        seen, finding = ['all'], {'where': 'a:1', 'problem': 'b', 'happens_when': 'c', 'breaks': 'use'}
        for bad in ('', 'Sure! {}', '[]', '[' * 100000, b'\xff', 'x' * 70000, self.answer(extra=1), self.answer(summary=' '),
                    self.answer(outcome='blocked'), self.answer(outcome='failed', result=None), self.answer(why='no'),
                    self.answer(result=None), '{"outcome": "done", ' + json.dumps(self.answer())[1:],
                    *(self.answer(result=v) for v in (
                        {'passed': True, 'findings': [finding], 'earlier': [], 'advice': [], 'looked_at': seen}, {'passed': False, 'findings': [], 'earlier': [], 'advice': [], 'looked_at': seen},
                        {'passed': 1, 'findings': [], 'earlier': [], 'advice': [], 'looked_at': seen}, {'passed': True, 'findings': [], 'earlier': [], 'advice': [], 'looked_at': []},
                        {'passed': False, 'findings': [{**finding, 'where': 1}], 'earlier': [], 'advice': [], 'looked_at': seen}))):
            with self.subTest(str(bad)[:60]):
                self.refused('inspector', bad)

    def test_a_builder_says_what_changed(self):
        report = {'title': 't', 'changes': ['one'], 'how_tested': 'h'}
        self.assertEqual(forms.check('builder', json.dumps(self.answer(report)))['result'], report)
        self.refused('builder', self.answer({**report, 'changes': []}))
        self.refused('inspector', self.answer(report))

    def test_what_is_live_is_what_was_asked(self):
        live = self.answer({'commit': 'a' * 40, 'where': 'the site', 'how_checked': 'asked for its version'})
        self.assertTrue(forms.check('deployer', json.dumps(live), commit='a' * 40))
        self.refused('deployer', live, commit='b' * 40)


class Trial(unittest.TestCase):
    ANSWER = {'outcome': 'failed', 'summary': 'Something else is live.', 'missing': [], 'why': 'Another commit answers.', 'result': None}

    def ask(self, program, answer, case='old'):
        seen = []

        def run(argv, text, folder, seconds):
            seen.append((argv, text, folder))
            if program == 'claude':
                return (json.dumps({'structured_output': answer, 'usage': {'input_tokens': 5, 'cache_read_input_tokens': 2, 'output_tokens': 3}}))
            return ('a warning\n' + '\n'.join(map(json.dumps, (
                {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': json.dumps(answer)}},
                {'type': 'turn.completed', 'usage': {'input_tokens': 7, 'cached_input_tokens': 2, 'output_tokens': 3}}))))
        return trial.ask(program, 'small', case, run), seen[0]

    def test_a_fake_model_fills_in_the_form(self):
        for program in ('claude', 'codex'):
            found, (argv, text, folder) = self.ask(program, self.ANSWER)
            self.assertEqual((found['form'], found['right'], found['tokens']), (True, True, (5, 2, 3)))
            self.assertIn('small', argv)
            self.assertNotEqual(Path(folder).resolve(), Path.cwd())
            self.assertEqual(json.loads(text)['commit'], trial.COMMIT)

    def test_a_wrong_form_and_a_wrong_answer_are_told_apart(self):
        found, _ = self.ask('codex', {**self.ANSWER, 'why': None})
        self.assertEqual((found['form'], found['right']), (False, False))
        said = {'outcome': 'done', 'summary': 'Live.', 'missing': [], 'why': None,
                'result': {'commit': trial.COMMIT, 'where': 'the site', 'how_checked': 'not at all'}}
        found, _ = self.ask('claude', said)
        self.assertEqual((found['form'], found['right']), (True, False))

    def test_a_program_that_hangs_is_no_result_and_leaves_nothing_running(self):
        """As Codex did: it says something that looks like a pass, starts a helper, and waits for it for ever."""
        passed = {'outcome': 'done', 'summary': 'Fine.', 'missing': [], 'why': None, 'result': {'passed': True, 'findings': [], 'earlier': [], 'advice': [], 'looked_at': ['all']}}
        line = json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': json.dumps(passed)}})
        for ending, error in (('wait', 'no result: no answer in 1 seconds'), ('exit 0', 'no result: it ended without an answer')):
            with self.subTest(ending), tempfile.TemporaryDirectory() as folder:
                Path(folder, 'codex').write_text(f"#!/bin/sh\ncat > /dev/null\necho '{line}'\nsleep 60 > /dev/null 2>&1 &\necho $! > '{folder}/helper'\n{ending}\n")
                Path(folder, 'codex').chmod(0o755)
                with mock.patch.dict(os.environ, PATH=folder + ':' + os.environ['PATH']):
                    found = trial.ask('codex', 'small', 'clean', seconds=1)
                self.assertEqual((found['form'], found['right'], found['error']), (False, False, error))
                self.assertNotIn('answer', found)
                helper = int(Path(folder, 'helper').read_text())
                for _ in range(50):
                    try:
                        os.kill(helper, 0)
                    except ProcessLookupError:
                        break
                    time.sleep(.1)
                else:
                    self.fail('the helper still runs')


if __name__ == '__main__':
    unittest.main()
