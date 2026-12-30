"""Images are proven before use, first those somebody waits for, and a restart does not ask for the same proof twice."""
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from forge.agents import build
from forge.service import proofs
from forge.service.__main__ import Command
from forge.service.proofs import Proofs
from tests.service import world
from tests.service.world import LIVE
from tests.test_service import Case

H = 3600


class Kept(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(); self.addCleanup(folder.cleanup)
        self.path, self.now = Path(folder.name) / 'proofs.json', 1000.0

    def begin(self, on='one'):
        p = Proofs(self.path, 6, clock=lambda: self.now)
        p.stand(on)
        return p

    def one(self):
        p = self.begin()
        p.pass_('image', ['claude', 'program', 'web'], self.now, 'one')
        return p

    def test_it_counts_for_the_next_program_and_only_as_long(self):
        self.one()
        self.now += 6 * H - 1
        self.assertEqual(self.begin().age('image', ['claude', 'web']), 6 * H - 1)
        self.assertIsNone(self.begin().age('image', ['claude', 'browser']))        # never proven
        self.assertIsNone(self.begin().age('other', ['claude']))
        self.now += 1
        self.assertIsNone(self.begin().age('image', ['claude']))
        self.now = 10
        self.assertIsNone(self.begin().age('image', ['claude']))                    # from the future
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_on_another_ground_or_an_unknown_one_it_does_not_count(self):
        self.one()
        self.assertIsNone(self.begin(None).age('image', ['claude']))
        self.assertEqual(self.begin().age('image', ['claude']), 0)                  # not knowing for a moment destroys nothing
        self.assertIsNone(self.begin('two').age('image', ['claude']))
        self.assertIsNone(self.begin().age('image', ['claude']))

    def test_a_change_while_it_runs_ends_all_and_a_moment_without_an_answer_does_not(self):
        p = self.one()
        p.stand(None)
        self.assertEqual(p.age('image', ['claude']), 0)
        p.stand('two')
        self.assertIsNone(p.age('image', ['claude']))

    def test_one_made_on_an_unknown_or_changing_ground_counts_only_here(self):
        for start, end in ((None, None), ('one', 'two'), ('one', None)):
            with self.subTest(start=start, end=end):
                self.path.unlink(missing_ok=True)
                p = self.begin(start)
                p.pass_('image', ['claude'], self.now, end)
                p.stand('one')
                self.assertEqual(p.age('image', ['claude']), 0)
                self.assertIsNone(self.begin().age('image', ['claude']))

    def test_dying_during_a_new_proof_leaves_none(self):
        self.one().begin('image')
        self.assertIsNone(self.begin().age('image', ['claude']))

    def test_a_damaged_or_foreign_file_is_no_proof(self):
        self.one()
        good = self.path.read_text()
        for bad in ('', '{', '[]', '{"on": "one"}', '{"on": "one", "passed": {"image": 1}}', '{"on": "one", "passed": {"image": {"at": "x", "what": []}}}'):
            self.path.write_text(bad)
            self.assertIsNone(self.begin().age('image', ['claude']), bad)
        self.path.write_text(good); self.path.chmod(0o620)
        self.assertIsNone(Proofs(self.path, 6).read('one').get('image'))
        self.path.chmod(0o600)
        os.rename(self.path, self.path.with_name('real')); self.path.symlink_to('real')
        self.assertEqual(Proofs(self.path, 6).read('one'), {})

    def test_the_ground_is_everything_it_depends_on(self):
        folder = self.path.parent
        (folder / 'profile').write_text('closed'), (folder / 'calls').write_text('{}'), (folder / 'boot').write_text('b1'), (folder / 'kernel').write_text('1'), (folder / 'code').write_text('x')
        said = {'version': b'29', 'info': b'[]'}
        def docker(args):
            if said[args[0]] is None:
                raise RuntimeError('no answer')
            return said[args[0]]
        place = SimpleNamespace(apparmor='profile', seccomp=str(folder / 'calls'), name='forge', user='1000:1000', docker=docker)
        with patch.multiple(proofs, BOOT=folder / 'boot', KERNEL=[folder / 'kernel', folder / 'unknown'], PROFILES=folder, CODE=[folder / 'code']):
            first = proofs.ground(place)
            self.assertEqual(first, proofs.ground(place))
            for name in ('profile', 'calls', 'boot', 'kernel', 'code'):
                before = (folder / name).read_text()
                (folder / name).write_text(before + ' ')
                self.assertNotIn(proofs.ground(place), (None, first), name)
                (folder / name).write_text(before)
            for name in ('profile', 'calls', 'boot'):
                os.rename(folder / name, folder / 'away')
                self.assertIsNone(proofs.ground(place), name)
                os.rename(folder / 'away', folder / name)
            for what in said:
                before = said[what]
                said[what] = b'other'; self.assertNotIn(proofs.ground(place), (None, first))
                said[what] = None; self.assertIsNone(proofs.ground(place))
                said[what] = before
            self.assertEqual(first, proofs.ground(place))


@unittest.skipIf(LIVE, 'the images are invented')
class Started(Case):
    """The real part for images, with invented images and proofs that take as long as the test wants."""

    def setUp(self):
        super().setUp()
        self.tried, self.hold, self.broken, self.on = [], {}, set(), 'ground'
        for place, what in (('tests.service.world.Images', lambda image: None), ('forge.service.service.build.build', self.build), ('forge.service.service.prove.prove', lambda *a: 0),
                            ('forge.service.service.ground', lambda place: self.on)):
            self.enterContext(patch(place, what))
        make = world.make
        def with_proofs(plan, docker):
            forge = make(plan, docker)
            forge.sandboxes = SimpleNamespace(prove=self.prove)
            return forge
        self.enterContext(patch('tests.test_service.make', with_proofs))

    def build(self, agent):
        name = build.plan(agent)[-1][0]
        return 'sha256:' + hashlib.sha256(name.encode()).hexdigest(), {name: 0}

    def prove(self, program, image):
        self.tried.append(image)
        if image in self.hold:
            self.hold[image].wait(300)
        if image in self.broken:
            raise RuntimeError('it does not hold')

    def image(self, name):
        s = self.forge.settings
        return self.build(self.forge.tester(next(iter(s.projects.values()))) if name == 'tests' else s.crew[name])[0]

    def ready(self):
        return self.forge.images.total and not self.forge.images.progress()

    def again(self):
        self.forge.stop()
        self.tried.clear()
        self.start_again()

    def test_a_person_sees_how_far_it_is(self):
        self.start()
        self.until(self.ready)
        self.forge.stop()
        self.db.write("UPDATE session SET released_at = 1, ended_at = 1, ending = 'away' WHERE released_at IS NULL")
        self.db.add('session', agent=self.db.value("SELECT id FROM agent WHERE role = 'manager'"), machine=self.db.value('SELECT id FROM machine WHERE name = ?', 'server'), memory_mb=1, project=1, task='manage', reason='manage', fence='waits', started_at=1, progress_at=1, deadline=2)
        def said(**parts):
            (self.root / 'forge/data/parts.json').write_text(json.dumps({'at': time.time(), 'failed': {}, **parts}))
            with redirect_stdout(io.StringIO()) as out:
                Command(self.root / 'forge/forge.toml').status(None)
            return out.getvalue()
        self.assertIn('getting ready: 3 of 9', said(ready=[3, 9]))
        self.assertNotIn('at work', said(ready=[3, 9]))
        self.assertIn('0 agents at work', said(ready=None))
        self.db.write("UPDATE session SET seen = 1 WHERE fence = 'waits'")
        self.assertIn('1 agents at work', said(ready=[3, 9]))

    def test_a_person_sees_where_the_time_of_a_job_went(self):
        self.start()
        self.until(self.ready)
        self.forge.stop()
        self.assertEqual(self.db.value("SELECT did FROM history WHERE code = 'version'"), 'Forge started with version not installed.')
        name, now = self.db.value('SELECT name FROM project WHERE id = 1'), self.db.setting('time')
        w = self.db.add('work', project=1, title='A job', why='Words.', checks=json.loads(self.db.value('SELECT checks FROM project WHERE id = 1')), minutes_limit=100, made_at=now - 7200)
        self.db.add('issue', project=1, number=77, version=1, open=1, trusted=1, title='A wish')
        self.db.add('work_issue', work=w, project=1, number=77)
        self.db.add('waited', turn=f'build:{w}:', project=1, work=w, code='used up', data={'model': 'claude'}, since=now - 7200, until=now - 600)
        ask = lambda n: Command(self.root / 'forge/forge.toml').time(SimpleNamespace(project=name, issue=n))
        with redirect_stdout(io.StringIO()) as out:
            ask(77)
        for line in ('A job: 2.0 h, still going on', '1.8 h  Claude was at its limit', '10 min  nobody knows'):
            self.assertIn(line, out.getvalue())
        with self.assertRaises(SystemExit):
            ask(78)

    def test_a_restart_proves_nothing_twice_and_another_ground_everything(self):
        self.start()
        self.until(self.ready)
        n = len(self.tried)
        self.assertEqual((n, len(set(self.tried))), (self.forge.images.total,) * 2)
        self.again()
        self.until(self.ready)
        self.assertEqual(self.tried, [])
        self.on = 'after an update of Docker'
        self.again()
        self.until(self.ready)
        self.assertEqual(len(self.tried), n)

    def test_ended_in_the_middle_only_the_rest_is_proven(self):
        self.start_again()
        self.until_seen(lambda: len(self.tried) == 1 and self.forge.images.progress() or self.ready())
        last = self.image('rune')
        self.forge.stop()
        kept = json.loads((self.root / 'forge/data/proofs.json').read_text())['passed']
        kept.pop(last, None)
        path = self.root / 'forge/data/proofs.json'
        path.write_text(json.dumps({'on': 'ground', 'passed': kept}))
        self.tried.clear()
        self.hold[last] = threading.Event()
        self.start_again()
        self.until_seen(lambda: self.tried == [last])
        self.forge.over.set(); self.hold.pop(last).set()       # it ends while this one is being proven
        self.forge.stop()
        self.broken.add(last); self.tried.clear()
        path.write_text(json.dumps({'on': 'ground', 'passed': kept}))
        self.start_again()
        self.until_seen(lambda: self.forge.images.bad)
        self.assertNotIn(last, json.loads(path.read_text())['passed'])      # a failed one is never kept
        self.assertEqual(set(self.tried), {last})

    def until_seen(self, true):
        end = time.monotonic() + 60
        while not true():
            self.assertLess(time.monotonic(), end, str(self.tried))
            time.sleep(.02)

    def test_who_waits_comes_first_and_waiting_is_free(self):
        """The builder's image takes long, and one that nobody waits for fails. The manager and the tests work meanwhile."""
        agents = self.root / 'forge/agents'
        (agents / 'juno.toml').write_text((agents / 'juno.toml').read_text() + 'needs = ["web"]\n')
        (agents / 'aaa.toml').write_text('name = "aaa"\nkind = "inspector"\nlooks_at = "privacy"\nmodel = "codex"\nneeds = ["browser"]\nmemory = 1\n')
        self.start()
        self.until(lambda: self.ready() and 'web' in self.db.value('SELECT offers FROM machine'), 90)
        builder, other = self.image('juno'), self.image('aaa')
        self.forge.stop(); self.tried.clear()
        (self.root / 'forge/data/proofs.json').unlink()
        self.hold[builder] = threading.Event(); self.broken.add(other)
        self.addCleanup(self.hold[builder].set)
        with self.assertLogs('forge', 'INFO') as log:
            self.start_again()
            self.until_seen(lambda: self.tried)
            self.assertEqual(self.tried[0], self.image('manager'))
            self.hub.issue('Owner', 'Say done', '', ['ready'])
            s = self.until(lambda: self.db.row("SELECT * FROM session WHERE task = 'build'"), 90)
            passed = self.until(lambda: self.db.row('SELECT * FROM session WHERE id = ? AND deadline > ?', s['id'], s['deadline'] + 1), 90)
            self.assertIsNone(passed['seen'])
            self.assertAlmostEqual(passed['deadline'] - passed['started_at'], s['deadline'] - s['started_at'], places=3)
            self.assertLess(self.forge.images.progress()[0], self.forge.images.total)
            self.hold[builder].set()
            self.until(self.merged, 90)
        said = [line for line in log.output if 'waits: the image of juno' in line]
        self.assertEqual(len(said), 1, said)
        self.assertEqual([x for x in self.sessions() if x[2] == 'away'], [])


del Case
