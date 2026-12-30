"""An inspector waits for its iPhone: the real engine, runner and bridge, with a clock of their own and a GitHub that brings a build late or never."""
from pathlib import Path
import shutil
from tempfile import mkdtemp
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from forge.box.runner import Runner
from forge.engine import Engine, Store
from forge.mac import check
from forge.service import simulator
from simulation.world import furnish

REPO, HEAD, NEW = 'pocket', 'a' * 40, 'b' * 40
MINUTES = 20                                                   # what this inspector may take


class Place:
    """Containers that start at once and then say nothing, unless they are told to."""
    def __init__(self):
        self.live, self.moves = {}, 0

    def look(self):
        return dict(self.live)

    def put(self, fence, settings, folder, given):
        self.live[fence] = 'ready'

    def start(self, fence):
        self.live[fence] = 'running'

    def beat(self, fence):
        return {'said': self.moves}

    def ask(self, fence, force=False):
        pass

    def remove(self, fence):
        self.live.pop(fence, None)
        return True

    def declared(self, image):
        return {}

    environment = declared


class Waiting(unittest.TestCase):
    def setUp(self):
        self.root = Path(mkdtemp(prefix='pw-', dir='/tmp'))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.path = str(self.root / 'engine.sqlite')
        self.db = db = Store(self.path)
        self.addCleanup(db.db.close)
        furnish(db)
        self.now, self.wall = 100000.0, 0.0                    # wall: what the clock on the wall is ahead of these tests' minutes
        db.set('time', self.now), db.set('clock', self.now)
        linux = db.value("SELECT id FROM machine WHERE name = 'linux'")
        db.write("UPDATE project SET state = CASE name WHEN 'pocket' THEN 'on' ELSE 'off' END, tip = 'm1'")
        db.write("UPDATE agent SET machine = ? WHERE role = 'simulator'", linux)
        self.work = db.add('work', project=db.value("SELECT id FROM project WHERE name = 'pocket'"), title='job', why='Words.', checks=['test', 'code', 'mac', 'simulator'], minutes_limit=100, made_at=0, head=HEAD, built_on='m1')
        self.passed(HEAD)
        self.place, self.asked, self.since, self.gone, self.facts, self.phone = Place(), [], {}, False, [], None
        self.store = SimpleNamespace(value=lambda *_: None)     # no request is still on its way to GitHub
        self.enterContext(patch('forge.service.simulator.check.look', self.look))
        self.begin()

    def passed(self, head):
        """Everything but the iPhone has passed this commit."""
        db, w = self.db, self.db.row('SELECT * FROM work WHERE id = ?', self.work)
        for name in ('test', 'code', 'mac'):
            a = db.row('SELECT id, model, machine FROM agent WHERE role = ? ORDER BY id LIMIT 1', name)
            s = db.add('session', fence=f'{name}:{head}', task='check', about=name, project=w['project'], work=w['id'], head=head, tip='m1', agent=a['id'], model=a['model'], machine=a['machine'], reason='x', memory_mb=1,
                       started_at=0, progress_at=0, deadline=9)
            if name == 'test':
                db.add('trial', session=s, project=w['project'], head=head, tip='m1', result='passed')
            else:
                db.add('verdict', work=w['id'], head=head, name=name, passed=1, session=s, finding='')
            db.write("UPDATE session SET ended_at = 10, released_at = 10, ending = 'done' WHERE id = ?", s)

    def begin(self):
        """Forge starts, with nothing but what is on disk."""
        self.engine = Engine(self.db)
        forge = SimpleNamespace(root=self.root, path=self.path, settings=None, hands=SimpleNamespace(poke=lambda: None), hubs={REPO: SimpleNamespace(poke=lambda: None)})
        self.bridge = simulator.Bridge(forge, Store)
        self.bridge.phones.clock = lambda: self.now
        self.bridge.phones.wanted = lambda p: (REPO, p['head'], (p['run'], 1))
        self.hub = SimpleNamespace(project=SimpleNamespace(repo=REPO, mac=17), db=self.db, github=self)
        source = SimpleNamespace(pack=lambda *_: None)
        self.runner = Runner(self.root / 'runner', 'linux', self.place, source, self.prepare, None, load=lambda: 0, clock=lambda: self.now, boot=lambda: 'one')

    def prepare(self, c):
        self.bridge.folder(c)
        return {'settings': {'image': 'i', 'code': 'none', 'limits': {'minutes': MINUTES, 'memory_mb': 1, 'processor': 1, 'processes': 1}}}

    # ---- GitHub

    def want(self, now, c):
        if any(k == c['key'] for k, _ in self.asked):
            return False
        self.asked.append((c['key'], c['head']))
        self.since[c['head']] = now
        return True

    def look(self, project, now, head, base, since, runner):
        """The first build is over. Once it was asked for again there is none yet, and GitHub's hour runs since the last request."""
        if self.gone:
            raise check.Away('no network')
        if head in self.since:
            return check.judge(now, head, None, [], since=self.since[head], runner=runner, trusted='w', used='w')
        return {'state': 'passed', 'stepped': True, 'looking': False, 'builds': 1, 'runs': 1}

    def comes(self, head=HEAD):
        self.assertTrue(self.bridge.phones.hello({'head': head, 'run': 2}))
        self.phone = self.bridge.phones.all[-1]
        self.phone.there = True

    # ---- time

    def go(self, minutes):
        for _ in range(int(minutes * 2)):
            self.now += 30
            now = self.now + self.wall
            if self.phone:
                self.phone.heard = self.now
            commands = [c for c in self.engine.step(now) if c['do'] == 'stop' or c['do'] == 'start' and c['about'] == 'simulator']
            self.runner.step(commands, lambda f: (self.facts.append(f), self.engine.report(now, f)))
            self.bridge.leave({s.fence for s in self.runner.all() if not s.has('gone')})
            self.bridge.tidy()
            self.bridge.seek(self.hub, now)

    def sessions(self):
        return self.db.all("SELECT * FROM session WHERE about = 'simulator' ORDER BY id")

    def failed(self):
        return [f['result'] for f in self.facts if f['kind'] == 'done']

    def requests(self):
        return len(list(self.bridge.requests.glob('*.json')))

    def test_a_phone_after_fifteen_minutes_finds_one_inspector_with_all_its_time(self):
        self.go(15)
        self.assertEqual((len(self.asked), self.requests(), self.place.live), (1, 1, {}))
        self.comes()
        self.go(1)
        s, = self.sessions()
        self.assertIsNone(s['ending'])
        self.assertEqual(self.place.live, {s['fence']: 'running'})
        self.assertLessEqual(self.now - s['started_at'], 60)
        self.assertGreaterEqual(s['deadline'] - self.now, 59 * 60)                                  # the engine's hour for a check
        self.assertGreaterEqual(self.runner.all()[0].task['deadline'] - self.now, (MINUTES - 1) * 60)
        self.assertEqual(self.requests(), 0)

    def test_an_inspector_that_has_its_phone_and_says_nothing_is_noticed(self):
        self.go(15), self.comes(), self.go(1)
        for _ in range(3):
            self.place.moves += 1
            self.go(4)
        self.assertIsNone(self.sessions()[0]['ending'])                                             # it works
        self.go(12)
        self.assertEqual(self.sessions()[0]['ending'], 'quiet')

    def test_a_build_that_never_comes_ends_once_also_through_restarts(self):
        for n in range(8):
            self.go(7), self.begin()
        self.assertEqual((len(self.sessions()), self.failed()), (1, []))
        for n in range(3):
            self.go(3), self.begin()
        self.assertEqual(self.failed(), [{'failed': check.WHY['not started'], 'machine': True}])    # an hour after the first request
        self.assertEqual((self.sessions()[0]['ending'], len(self.asked), self.place.live), ('failed', 1, {}))
        self.assertEqual(self.db.value("SELECT count(*) FROM event WHERE kind = 'failed' AND json_extract(data, '$.cause') = 'machine'"), 1)

    def test_no_build_and_none_asked_for_ends_too(self):
        """GitHub lists no build at all: after an hour one is asked for, and after the whole wait it ends."""
        with patch('forge.service.simulator.check.look', lambda project, now, head, base, since, runner: check.judge(now, head, None, [], since=since, runner=runner, trusted='w', used='w')):
            self.go(58)
            self.assertEqual((self.asked, self.failed()), ([], []))
            self.go(8)
        self.assertEqual((len(self.asked), [f['machine'] for f in self.failed()]), (1, [True]))

    def test_when_it_is_tried_once_more_a_build_is_asked_for_once_more(self):
        self.go(70)
        self.assertEqual((len(self.sessions()), len(self.asked), len(self.failed())), (1, 1, 1))
        while len(self.sessions()) < 2:                        # nobody answers for the manager, so after an hour it goes on by itself
            self.go(5)
            self.assertLess(self.now, 100000 + 4 * 3600)
        self.go(5)
        self.assertEqual((len(self.asked), len(self.failed())), (2, 1))
        self.comes(), self.go(1)
        self.assertEqual(list(self.place.live), [self.sessions()[1]['fence']])

    def test_when_nobody_can_say_what_became_of_the_build_it_ends_too(self):
        self.go(2)
        self.gone = True
        self.go(simulator.WAIT / 60 - 4), self.begin()
        self.assertEqual(self.failed(), [])
        self.go(4)
        self.assertEqual([f['machine'] for f in self.failed()], [True])

    def test_a_night_with_forge_off_takes_nothing_from_the_wait(self):
        self.go(30)
        self.wall = 8 * 3600                                   # the lid was closed
        self.begin()
        self.go(10)
        self.assertEqual(self.failed(), [])
        self.comes(), self.go(1)
        self.assertEqual(list(self.place.live.values()), ['running'])

    def test_whoever_did_not_get_to_say_it_leaves_the_end_to_the_next(self):
        """The session that was to report the failure ended otherwise: the next one reports it at once and waits no second time."""
        c = {'project': REPO, 'head': HEAD, 'work': self.work}
        self.go(1)
        self.bridge.change(REPO, HEAD, self.bridge.asked_for(REPO, HEAD)['first'], why='No.')
        for fence in ('s901', 's901', 's902'):
            with self.assertRaises(simulator.Equipment):
                self.bridge.folder({**c, 'fence': fence})
        s = self.sessions()[0]
        self.db.write("UPDATE session SET fence = 's902', ending = 'failed', ended_at = 1 WHERE id = ?", s['id'])
        with self.assertRaises(simulator.NotYet) as waits:     # the engine heard it, and wants it tried once more
            self.bridge.folder({**c, 'fence': 's903'})
        self.assertTrue(waits.exception.free)

    def test_a_new_commit_lets_the_request_of_the_old_one_go(self):
        self.go(5)
        self.assertEqual(self.requests(), 1)
        self.db.write("UPDATE session SET ended_at = ?, ending = 'away' WHERE ended_at IS NULL", self.now)
        self.db.write('UPDATE work SET head = ? WHERE id = ?', NEW, self.work)
        self.passed(NEW)
        self.go(5)
        self.assertEqual([k for k in self.bridge.asked], [(REPO, NEW)])
        self.assertIsNone(self.bridge.asked_for(REPO, HEAD))
        self.assertEqual([h for _, h in self.asked], [HEAD, NEW])

    def test_a_build_without_the_step_cannot_bring_a_phone(self):
        with patch('forge.service.simulator.check.look', lambda *_: {'state': 'passed', 'builds': 1, 'runs': 1}):
            self.go(2)
        self.assertEqual(self.failed(), [{'failed': simulator.NO_STEP, 'cannot': True}])
        self.assertEqual(self.asked, [])

    def test_it_is_built_only_so_often(self):
        runs = [0]
        def look(*_):
            runs[0] += 1
            return {'state': 'passed', 'stepped': True, 'looking': False, 'builds': 1, 'runs': runs[0]}       # GitHub forgets some
        with patch('forge.service.simulator.check.look', look):
            self.go(10)
        self.assertEqual((len(self.asked), [f['machine'] for f in self.failed()]), (simulator.BUILDS, [True]))


if __name__ == '__main__':
    unittest.main()
