"""The real engine and the real runner together, from an issue to a commit ready to merge. Only the container program and the model are not real."""
from pathlib import Path
import json
import shutil
from tempfile import mkdtemp
import time
import unittest

from forge.agents import forms
from forge.engine import Engine, Store
from forge.github.source import Source
from tests.box.pretend import Pretend
from tests.box.world import World, git

FOUND = {'where': 'new.txt:1', 'problem': 'It says nothing about failures.', 'happens_when': 'The work fails halfway.'}


class Together(unittest.TestCase):
    def setUp(self):
        self.root = Path(mkdtemp(prefix='box-')).resolve()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        (self.root / 'docker').mkdir()
        self.docker = Pretend(self.root / 'docker')
        self.addCleanup(self.docker.close)
        self.world = World(self.root, self.docker)
        self.commit = self.world.commits[1]
        self.db, self.ahead, self.facts, self.refuse, self.given = Store(':memory:'), 0, [], set(), []
        self.told = {}                                         # what each agent could read
        self.addCleanup(self.db.db.close)
        with self.db.together():
            self.db.set('mode', 'running')
            server = self.db.add('machine', name='server', size_mb=16000, processors=8)
            for name in ('claude', 'codex'):
                self.db.add('model', name=name)
            project = self.db.add('project', name='atlas', rank=1, state='on', ship='merge', tip=self.commit, live=self.commit, synced_at=time.time())
            self.db.add('agent', name='manager', role='manager', model='claude', machine=server, memory_mb=640, manages=project)
            for name, role, model in (('juno', 'builder', 'claude'), ('bolt', 'builder', 'codex'), ('rune', 'code', 'codex'), ('iris', 'code', 'claude'), ('tests', 'test', None)):
                self.db.add('allowed', project=project, agent=self.db.add('agent', name=name, role=role, model=model, machine=server, memory_mb=640))
        self.engine = Engine(self.db)

    def prepare(self, c):
        """What each of them would answer."""
        do, result = [], {}
        self.given.append(c)
        if c['task'] == 'manage':
            result = {'works': [{'title': 'Say done', 'issues': [1]}]}
        elif c['task'] == 'build':
            do = ['crash'] if 'build' in self.refuse else ['commit']
            self.refuse.discard('build')
            result = {'title': 'Say done', 'changes': ['A file that says done'], 'how_tested': 'Read it.'}
        elif c['about'] == 'code':
            found = [FOUND] if 'code' in self.refuse else []
            self.refuse.discard('code')
            result = {'passed': not found, 'findings': found, 'looked_at': ['new.txt']}
        if c['task'] == 'build' or c['about'] == 'code':       # the same form the agents are held to
            forms.check('builder' if c['task'] == 'build' else 'inspector', json.dumps({'outcome': 'done', 'summary': 'x', 'missing': [], 'why': None, 'result': result}))
        test = c['about'] == 'test'
        return {'settings': {'image': self.world.image, 'program': None if test else 'fake', 'model': None, 'network': 'none', 'code': 'write' if c['task'] == 'build' else 'read',
                             'limits': {'memory_mb': 768, 'processor': 1, 'processes': 64, 'disk_mb': 64, 'minutes': 5}},
                'instructions': '', 'schema': {}, 'facts': {'do': do, 'result': result, 'findings': c['findings'], 'text': f'done {len(c["findings"])}\n'}, 'test': 'grep -q done new.txt' if test and c['head'] else 'true'}

    def report(self, fact):
        self.facts.append(fact)
        if fact['kind'] != 'model':
            self.engine.report(time.time() + self.ahead, fact)

    def publish(self, c):
        """GitHub takes the file the runner kept, and signs the commit, so that it gets another number."""
        repo, file = self.root / 'source/atlas.git', self.world.runner.result(c['session'])
        changes = Source(repo, None, None).take(file, c['head'], c['base'], c['base'], c['with']).changes
        git(repo, 'fetch', '-q', str(file), c['head'])
        signed = git(repo, '-c', 'user.name=GitHub', '-c', 'user.email=x@example.com', 'commit-tree', c['head'] + '^{tree}', '-p', c['base'], '-m', 'signed')
        self.assertNotEqual(signed, c['head'])
        self.report({'kind': 'published', 'key': c['key'], 'ok': True, 'project': 'atlas', 'work': c['work'], 'head': signed, 'pull': 1, 'files': [x.path for x in changes]})

    def until_merge(self):
        self.world.prepare = self.prepare
        self.world.new_runner()
        end = time.monotonic() + 60
        self.report({'kind': 'issue', 'project': 'atlas', 'number': 1, 'version': 1, 'open': True, 'trusted': True, 'title': 'Say done', 'text_hash': 'a'})
        self.ahead = 90                                        # the engine lets a burst of comments end first
        while time.monotonic() < end:
            self.engine.step(time.time() + self.ahead)
            commands = self.engine.commands()
            for c in commands:
                if c['do'] == 'merge':
                    return c
                if c['do'] == 'publish':
                    self.publish(c)
            self.world.runner.step(commands, self.report)
            for s in self.world.runner.all():
                if (s.folder / 'input/assignment.json').exists():
                    self.told[s.fence] = json.loads((s.folder / 'input/assignment.json').read_text())['facts']['findings']
            time.sleep(.05)
        self.fail(str([dict(s) for s in self.db.all('SELECT task, about, ending FROM session')]))

    def endings(self):
        return [tuple(s) for s in self.db.all('SELECT task, about, ending FROM session ORDER BY id')]

    def test_from_an_issue_to_a_merge(self):
        merge = self.until_merge()
        self.assertEqual(git(self.root / 'source/atlas.git', 'show', merge['head'] + ':new.txt'), 'done 0')
        self.assertEqual(self.endings(), [('manage', '', 'done'), ('check', 'test', 'done'), ('build', '', 'done'), ('check', 'test', 'done'), ('check', 'code', 'done')])
        self.assertEqual(self.db.value('SELECT count(*) FROM trial WHERE head = ?', ''), 1)      # the main branch alone came first
        self.assertEqual(self.docker.starts, sorted(set(self.docker.starts), key=self.docker.starts.index))
        spent = {tuple(r) for r in self.db.all("SELECT tokens_in, tokens_cached, tokens_out FROM session WHERE about != 'test'")}
        self.assertEqual(spent, {(30, 20, 5)})
        given = [s.settings['limits'] for s in self.world.runner.all()]
        self.assertEqual({(x['memory_mb'], x['processor'], x['processes']) for x in given}, {(640, 1, 64)})      # the memory the engine booked, not what the agent file said

    def test_the_part_for_github_can_read_what_the_runner_kept(self):
        w = self.world
        w.start('f1', ['commit'])
        result = w.finish('f1')['result']
        taken = Source(self.root / 'source/atlas.git', None, None).take(w.runner.folder('f1') / 'kept/changes', result['head'], self.commit, self.commit)
        self.assertEqual([(c.path, c.content) for c in taken.changes], [('new.txt', b'done\n')])

    def test_the_builder_hears_what_an_inspector_found(self):
        self.refuse.add('code')
        self.until_merge()
        first, second = [c for c in self.given if c['task'] == 'build']
        self.assertEqual(first['findings'], [])
        sent_back = self.db.value('SELECT made FROM session WHERE fence = ?', first['fence'])
        self.assertEqual(second['head'], sent_back)                # it goes on from what is on GitHub
        text = self.told[second['fence']]
        self.assertEqual([(f['commit'], f['check']) for f in text], [(sent_back, 'code')])
        for words in FOUND.values():
            self.assertIn(words, text[0]['finding'])

    def test_a_crash_counts_as_a_failure_and_the_work_goes_on(self):
        self.refuse.add('build')
        self.until_merge()
        self.assertEqual([e for t, _, e in self.endings() if t == 'build'], ['failed', 'done'])


if __name__ == '__main__':
    unittest.main()
