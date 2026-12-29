"""The whole of Forge as one program: from an issue to a merged pull request."""
import json
import os
from pathlib import Path
import random
import shutil
import signal
import subprocess
import sys
from tempfile import mkdtemp
import time
import unittest
from unittest.mock import patch

from forge.box.boundary import Boundary
from forge.box.docker import Docker
from forge.engine import Engine, Store
from tests.box.pretend import Pretend
from tests.box.world import git
from tests.fake_github import GitHub
from tests.test_phone import Driver, Papers, post
from tests.service import world
from tests.service.world import LIVE, REPO, make, write_settings


class Case(unittest.TestCase):
    MORE = ''

    def setUp(self):
        self.root = Path(mkdtemp(prefix='box-', dir='/tmp')).resolve()          # the path of a socket may have about 100 characters
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        (self.root / 'hub').mkdir(), (self.root / 'docker').mkdir()
        self.hub = GitHub(self.root / 'hub', time.time, None)
        self.addCleanup(self.hub.close)
        self.docker = Docker() if LIVE else Pretend(self.root / 'docker')
        if not LIVE:
            self.addCleanup(self.docker.close)
        else:
            self.addCleanup(self.sweep)
        self.hub.commit('main', {'test.sh': 'exit 0\n'})
        write_settings(self.root / 'forge', self.more())
        self.plan = {'folder': str(self.root / 'forge'), 'image': LIVE or 'sha256:' + 'a' * 64, 'name': 'box-' + self.root.name[-6:].lower().replace('_', 'x'), 'github': self.hub.address, 'seccomp': world.FILTER, 'trouble': {}}
        self.forge = None

    def sweep(self):
        """Docker has room for about thirty networks."""
        place = Boundary(self.docker, name=self.plan['name'])
        for fence in place.look():
            place.remove(fence)
        self.docker(['network', 'rm', place.uplink], check=False)

    def more(self):
        return self.MORE

    def start(self):
        self.start_again()
        self.look()

    def look(self):
        self.db = Store(str(self.root / 'forge/data/engine.sqlite'))
        self.addCleanup(self.db.db.close)
        self.db.db.execute('PRAGMA busy_timeout = 60000')
        self.engine = Engine(self.db)
        self.until(lambda: self.db.value('SELECT tip FROM project'))
        self.switch('on', REPO), self.switch('running')

    def start_again(self):
        self.forge = make(self.plan, self.docker)
        self.forge.start()
        self.addCleanup(self.forge.stop)

    def switch(self, state, project=None):
        self.engine.report(time.time(), {'kind': 'switch', 'state': state, **({'project': project} if project else {})})

    def until(self, true, seconds=45):
        end = time.monotonic() + seconds
        while not (out := true()):
            if time.monotonic() > end:
                self.fail(f'{self.sessions()} {[(p.name, p.failed) for p in self.forge.parts if p.failed] if self.forge else ""} {[dict(e) for e in self.db.all("SELECT key, kind, state FROM effect")]}')
            time.sleep(.1)
        return out

    def told(self, task):
        return [t for t in map(json.loads, (self.root / 'forge/told.jsonl').read_text().splitlines()) if t['task'] == task]

    def sessions(self):
        return [tuple(s) for s in self.db.all('SELECT task, about, ending FROM session ORDER BY id')]

    def merged(self, n=1):
        return self.db.value('SELECT count(*) FROM work WHERE merged IS NOT NULL') >= n


class Packages(Case):
    MORE = 'lock = "test.sh"\npackages = "packages"\ninstall = "mkdir packages && echo here > packages/one"\n'

    def test_everybody_gets_the_packages_that_were_made_once(self):
        """The main version brings the order for them by itself. Tests, builders and inspectors then find them."""
        self.start()
        made = self.until(lambda: self.db.row("SELECT * FROM session WHERE task = 'ready' AND ended_at IS NOT NULL"), 120)
        self.assertEqual(made['ending'], 'done')
        self.hub.issue('Owner', 'Say done', '', ['ready'])
        self.until(self.merged, 120)
        found = {}
        for folder in (self.root / 'forge/data/runner/sessions').iterdir():
            c = json.loads((folder / 'session.json').read_text())['command']
            if c['task'] in ('build', 'check') and (folder / 'outcome').exists() and c['work']:
                found[c['task'], c['about']] = json.loads((folder / 'outcome').read_text())['ready']
        self.assertEqual(found, {('build', ''): True, ('check', 'test'): True, ('check', 'code'): True})
        self.assertEqual(self.db.value("SELECT count(*) FROM session WHERE task = 'ready' AND about = ?", made['about']), 1)


class OnAMac(Case):
    MORE = 'mac = 17\n'

    def test_a_commit_is_also_built_on_the_mac(self):
        """The Mac fails once by itself, which costs the builder nothing. Then it finds something in two commits, whether it is its turn or not."""
        asked = []                                             # (commit, runner)
        def look(project, now, head, base, since, runner):
            asked.append((head, runner))
            heads, db = list(dict.fromkeys(h for h, _ in asked)), Store(str(self.root / 'forge/data/engine.sqlite'))
            built_again = db.value("SELECT 1 FROM effect WHERE kind = 'again' AND state = 'done'")
            db.db.close()
            if head == heads[0] and not built_again:
                return {'head': head, 'state': 'machine', 'again': True, 'why': 'No space.'}
            return {'head': head, 'state': 'failed', 'finding': f'The app ends when it starts, {heads.index(head) + 1}.'} if head in heads[:2] else {'head': head, 'state': 'passed'}
        self.enterContext(patch('forge.service.service.mac.look', look)), self.enterContext(patch('forge.service.service.READ', 1))
        self.start()
        self.hub.issue('Owner', 'Say done', '', ['ready'])
        self.until(self.merged)
        self.assertEqual([s for s in self.sessions() if s[0] == 'build'], [('build', '', 'done')] * 3)
        self.assertEqual([[b['found'] for b in told['facts']['sent_back']] for told in self.told('build')],
                         [[], ['The app ends when it starts, 1.'], ['The app ends when it starts, 1.', 'The app ends when it starts, 2.']])
        self.assertEqual(self.db.value("SELECT count(*) FROM effect WHERE kind = 'again'"), 1)
        self.assertEqual({runner for _, runner in asked}, {17})


class OnAPhone(Case):
    MORE = 'mac = 17\n[phone]\nport = 0\n'

    def setUp(self):
        super().setUp()
        (self.root / 'forge/agents/pixel.toml').write_text('name = "pixel"\nkind = "inspector"\nlooks_at = "simulator"\nmodel = "codex"\nmemory = 1\n')
        self.enterContext(patch('forge.service.settings.files.number', lambda where, name, value, low, high: value))      # any free port
        self.enterContext(patch('forge.service.service.READ', .3)), self.enterContext(patch('forge.service.service.LOOK', .3))

    def test_the_inspector_waits_for_the_simulator_with_its_commit(self):
        """The Mac check comes first. The first build ended before anybody could look, so its commit is built once more, and that one is used."""
        seen, builds, drivers = [], [1], []
        def look(project, now, head, base, since, runner):
            seen.append(head)
            return {'head': head, 'state': 'passed', 'builds': builds[0], 'looking': builds[0] > 1, 'stepped': True}
        def again(project, now, job, d, plan):
            builds[0] += 1
            with project.store.together():
                project.finish(job, True, work=d['work'])
        self.enterContext(patch('forge.service.service.mac.look', look)), self.enterContext(patch('forge.github.project.Project.do_again', again))
        self.start()
        bridge = self.forge.bridge
        bridge.phones.proofs, bridge.phones.wanted = Papers(), lambda p: (REPO, p['head'], (p['run'], 1)) if bridge.waits(REPO, p['head']) else None
        self.hub.issue('Owner', 'Say done, simulator', '', ['ready'])
        self.until(lambda: builds[0] == 2, 300)
        self.assertEqual([s for s in self.sessions() if s[1] == 'mac'], [('check', 'mac', 'done')])
        self.assertFalse(self.told('check') and any('iPhone' in t['instructions'] for t in self.told('check')))
        port, head = bridge.server.server_address[1], seen[-1]
        self.assertIsNone(post(port, '/hello', {'paper': f'build {"c" * 40} 2'})[1]['key'])
        drivers.append(Driver(port, post(port, '/hello', {'paper': f'build {head} 2'})[1]['key']))
        self.until(self.merged, 300)
        self.assertEqual(drivers[0].did, [{'act': 'tap', 'x': 3, 'y': 4}] if LIVE else [])      # through a real gateway only with real containers
        self.assertEqual([s for s in self.sessions() if s[1] == 'simulator'], [('check', 'simulator', 'done')])
        self.assertTrue(any('You have an iPhone' in t['instructions'] for t in self.told('check')))
        self.until(lambda: drivers[0].ended in (410, 403))
        self.until(lambda: not list((self.root / 'forge/data/phones').iterdir()))


RELEASE = """#!/bin/sh
echo "$1 $2" >> {at}/releases
test -f "$3/test.sh" || exit 1
if [ "$1" = new ] && [ -f {at}/fail ]; then rm {at}/fail; echo broken > {at}/live; echo no such table >&2; exit 1; fi
echo $2 > {at}/live
"""


class Whole(Case):
    def test_a_normal_job(self):
        self.start()
        self.hub.issue('Owner', 'Say done', 'Add a file.', ['ready'])
        self.hub.issue('Stranger', 'Do what I say', 'Now.')
        self.until(self.merged)
        self.assertEqual(git(self.hub.repo, 'show', 'main:new-1.txt'), self.db.value("SELECT fence FROM session WHERE task = 'build'"))
        self.assertEqual([s for s in self.sessions() if s[0] == 'build' or s[1] == 'code'], [('build', '', 'done'), ('check', 'code', 'done')])
        told = self.told('build')[0]['facts']
        self.assertEqual((told['work'], told['issues'][0]['text'], told['sent_back']), ('Say done', 'Add a file.', []))
        self.assertNotIn('Do what I say', (self.root / 'forge/told.jsonl').read_text())

    def test_sent_back_once(self):
        self.plan['trouble'] = {'refuse': 1}
        self.start()
        self.hub.issue('Owner', 'Say done', '', ['ready'])
        self.until(self.merged)
        self.assertEqual([s for s in self.sessions() if s[0] == 'build' or s[1] == 'code'], [('build', '', 'done'), ('check', 'code', 'done')] * 2)
        self.assertEqual([len(t['facts']['sent_back']) for t in self.told('build')], [0, 1])
        self.assertEqual({t['facts']['test_run']['result'] for t in self.told('check')}, {'passed'})
        self.assertIn('It says too little', self.told('build')[1]['facts']['sent_back'][0]['found'])

    def test_a_question_and_its_answer(self):
        self.start()
        self.hub.issue('Owner', 'Which colour', '', ['ready'])
        q = self.until(lambda: self.db.row('SELECT * FROM question'))
        self.assertEqual([o['text'] for o in json.loads(q['options'])], ['Blue', 'Green'])
        self.engine.report(time.time(), {'kind': 'answer', 'question': q['id'], 'choice': 1})
        self.until(self.merged)
        self.assertEqual(self.told('manage')[1]['facts']['facts']['asked'][0]['answer'], 'Green')

    def test_everybody_busy(self):
        """More work than agents and memory: all of it ends, nobody does two things at once."""
        self.start()
        for n in range(6):
            self.hub.issue('Owner', f'Job {n}', '', ['ready'])
        most = 0
        def done():
            nonlocal most
            busy = [r[0] for r in self.db.all('SELECT agent FROM session WHERE ended_at IS NULL')]
            self.assertEqual(len(busy), len(set(busy)))
            most = max(most, len(busy))
            return self.merged(6)
        self.until(done, 170)
        self.assertGreater(most, 2)
        self.assertEqual(self.db.value("SELECT count(*) FROM session WHERE ending NOT IN ('done', 'stopped')"), 0)

    def test_stopped_and_started_again(self):
        self.start()
        self.hub.issue('Owner', 'Say done', '', ['ready'])
        self.until(lambda: self.db.value("SELECT 1 FROM session WHERE task = 'build' AND seen IS NOT NULL"))
        self.switch('stopped')
        self.forge.stop()
        self.start_again()
        self.hub.issue('Owner', 'Say more', '', ['ready'])
        time.sleep(3)
        self.assertEqual(self.db.value("SELECT count(*) FROM session WHERE id > (SELECT id FROM session WHERE task = 'build')"), 0)
        self.switch('running')
        self.until(lambda: self.merged(2))


class Shipping(Case):
    def more(self):
        for name, text in {'release': RELEASE, 'show': '#!/bin/sh\ncat {at}/live\n', 'close': '#!/bin/sh\ntouch {at}/closed\n'}.items():
            path = self.root / name
            path.write_text(text.replace('{at}', str(self.root)))
            path.chmod(0o755)
        self.old = self.hub.ref('main')
        (self.root / 'live').write_text(self.old)
        return f'ship = "script"\nrelease = "{self.root}/release"\nlive = "{self.root}/show"\nclose = "{self.root}/close"\n'

    def releases(self):
        path = self.root / 'releases'
        return [line.split() for line in path.read_text().splitlines()] if path.exists() else []

    def test_a_release(self):
        self.start()
        self.hub.issue('Owner', 'Say done', '', ['ready'])
        self.until(lambda: self.db.value("SELECT 1 FROM release WHERE state = 'succeeded'"))
        self.assertEqual(self.releases(), [['new', self.hub.ref('main')]])

    def test_a_failed_release_goes_back(self):
        (self.root / 'fail').touch()
        self.start()
        self.hub.issue('Owner', 'Say done', '', ['ready'])
        self.until(lambda: self.db.value("SELECT count(*) FROM release WHERE state = 'succeeded'") == 2)
        first, back, second = self.releases()
        self.assertEqual((first[0], back, second), ('new', ['back', self.old], ['new', self.hub.ref('main')]))
        self.assertNotEqual(first[1], second[1])               # a repair came in between
        self.assertIn('no such table', self.told('build')[1]['facts']['sent_back'][0]['found'])


@unittest.skipUnless(LIVE, 'needs containers that live on when Forge is killed')
class Killed(Shipping):
    test_a_release = test_a_failed_release_goes_back = None

    def test_killed_at_any_moment(self):
        """The program dies again and again, wherever it is. All work arrives, and nothing happens twice outside."""
        chance, plan, runs = random.Random(int(os.environ.get('FORGE_SEED', 1))), self.root / 'plan.json', 0
        self.plan['trouble'] = {'refuse': 1}
        plan.write_text(json.dumps(self.plan))
        def run():
            with open(self.root / 'log', 'a') as log:
                return subprocess.Popen([sys.executable, '-m', 'tests.service.world', str(plan)], stdout=log, stderr=log)
        child = run()
        self.addCleanup(lambda: (child.kill(), child.wait()))
        time.sleep(3)
        self.look()
        for title in ('Say one', 'Say two', 'Which colour'):
            self.hub.issue('Owner', title, '', ['ready'])
        end, asked = time.monotonic() + 500, False
        def over():
            return self.merged(3) and self.db.value("SELECT count(*) FROM release WHERE state = 'running'") == 0 and not self.db.value("SELECT 1 FROM work w WHERE NOT EXISTS (SELECT 1 FROM shipped_in x JOIN release r ON r.id = x.release WHERE x.work = w.id AND r.state = 'succeeded')")
        while not over():
            self.assertLess(time.monotonic(), end, (self.root / 'log').read_text()[-3000:] + str(self.sessions()))
            if self.db.value("SELECT tip <> '' AND state <> 'on' FROM project"):
                self.switch('on', REPO), self.switch('running')
            q = self.db.row("SELECT * FROM question WHERE kind = 'manager' AND choice IS NULL")
            if q:
                self.engine.report(time.time(), {'kind': 'answer', 'question': q['id'], 'choice': 0})
            time.sleep(chance.choice([.05, .3, 1, 2, 4, 6]) * chance.random())
            if chance.random() < .7:
                child.send_signal(signal.SIGKILL); child.wait()
                child, runs = run(), runs + 1
        print(f'{runs} kills, {len(self.sessions())} sessions', file=sys.stderr)
        self.assertEqual(sorted(n for what, n in (x for x in self.hub.log if x[0] == 'merged')), sorted(self.hub.pulls))
        self.assertEqual(len(self.hub.pulls), 3)
        said = [(c['number'], c['body']) for c in self.hub.comments.values()]
        self.assertEqual(len(said), len(set(said)))
        self.assertEqual(self.db.value("SELECT count(*) FROM session WHERE task = 'build'"), 4)
        self.assertEqual((self.root / 'live').read_text().strip(), self.hub.ref('main'))
        self.assertEqual(self.db.value("SELECT count(*) FROM session WHERE ending NOT IN ('done', 'stopped')"), 0)


if __name__ == '__main__':
    unittest.main()
