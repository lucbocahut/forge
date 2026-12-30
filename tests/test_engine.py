"""The real engine and the real store in a simulated world. The long runs are in `python3 -m simulation.run`."""
import ast
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest

from forge.engine import RULES, Engine, Store
from forge.engine.reports import reasons
from forge.github.project import Project
from forge.service import briefs
from forge.web.picture import Picture
from simulation import run
from simulation.scenarios import ALL, chaos, play
from simulation.world import DAY, H, World, furnish

ROOT = Path(__file__).resolve().parents[1]
number = {s[0]: i for i, s in enumerate(ALL)}


class Shape(unittest.TestCase):
    def test_engine_touches_nothing_outside(self):
        allowed = {'json', 'sqlite3', 'contextlib', 'pathlib', 'reports', 'engine', 'store', 'forge.machines', 'fnmatch'}
        for path in (ROOT / 'forge/engine').glob('*.py'):
            for node in ast.walk(ast.parse(path.read_text())):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module] if isinstance(node, ast.ImportFrom) else []
                self.assertLessEqual(set(names), allowed, path.name)


class Scenarios(unittest.TestCase):
    def test_all(self):
        self.assertEqual(run.scenarios(1), 0)

    def test_random_weeks(self):
        for seed in (1, 8):
            self.assertEqual(chaos(seed)[1], [], f'week {seed}')


class Crashes(unittest.TestCase):
    def test_every_write(self):
        """Dying before any write and starting again ends with exactly the same store."""
        for name in ('A normal day', 'You answer in your own words', 'A release breaks, and the old version does not come back'):
            points, equal = run.same(number[name])
            self.assertTrue(equal, name)
            self.assertGreater(points, 500)

    def test_killed_process(self):
        """The same with a real process, killed without warning, and a file."""
        world, _ = play(number["A builder crashes"], log=[])
        calls = world.log[:900]
        with tempfile.TemporaryDirectory() as folder:
            whole, broken = Store(f'{folder}/whole'), f'{folder}/broken'
            furnish(whole)
            engine = Engine(whole)
            for name, now, args in calls:
                getattr(engine, name)(now, *args)
            furnish(Store(broken))
            done, kills = 0, 0
            while done < len(calls):
                read, write = os.pipe()
                child = os.fork()
                if not child:
                    store, left = Store(broken), [23 + 17 * kills % 90]

                    def dying(_):
                        left[0] -= 1
                        if not left[0]:
                            os._exit(9)
                    store.before_write = dying
                    engine = Engine(store)
                    for name, now, args in calls[done:]:
                        getattr(engine, name)(now, *args)
                        os.write(write, b'.')
                    os._exit(0)
                os.close(write)
                with os.fdopen(read, 'rb') as pipe:
                    done += len(pipe.read())
                os.waitpid(child, 0)
                kills += 1
            self.assertGreater(kills, 20)
            self.assertEqual(list(Store(broken).db.iterdump()), list(whole.db.iterdump()))


class Words(unittest.TestCase):
    """The person answers a manager's question in their own words."""

    def world(self, **ask):
        w = World(3)
        w.person = False
        w.at(8 * H, lambda: w.issue('atlas', 20, fail=0, ask={'text': 'Which color?', **ask}))
        w.run(8 * H + 30)
        self.assertEqual(w.db.value('SELECT count(*) FROM inbox'), 1)
        return w

    def say(self, w, text='Something warm, like the old one', **more):
        return w.engine.report(w.clock(), {'kind': 'answer', 'question': 1, 'text': text, **more})

    def question(self, w):
        return dict(w.db.row('SELECT * FROM question WHERE id = 1'))

    def test_words_reach_the_manager_and_nothing_is_assumed(self):
        w = self.world()
        self.assertEqual(self.say(w), 'taken')
        q = self.question(w)
        self.assertEqual((q['how'], q['choice'], q['said']), ('text', None, 'Something warm, like the old one'))
        self.assertEqual(w.settle(), [])
        self.assertEqual(w.issues['atlas'][1]['heard'], ['Something warm, like the old one'])
        self.assertEqual(self.question(w), q)

    def at_the_deadline(self, words_first):
        w = self.world()
        due = self.question(w)['default_at']
        w.run((due - w.start_at) / 60 - .01)
        w.shift += due - w.clock()               # exactly the moment
        if words_first:
            self.assertEqual(self.say(w), 'taken')
            w.engine.step(w.clock())
            self.assertEqual(self.question(w)['how'], 'text')
        else:
            w.engine.step(w.clock())
            self.assertEqual(self.question(w)['how'], 'default')
            self.assertEqual(self.say(w), 'taken')
        self.assertEqual(self.question(w)['ended_at'], due)
        self.assertEqual(w.settle(), [])
        self.assertEqual(w.issues['atlas'][1]['heard'], ['Something warm, like the old one'])

    def test_words_just_before_the_default(self):
        self.at_the_deadline(True)

    def test_words_just_after_the_default_still_reach_the_manager(self):
        self.at_the_deadline(False)

    def test_manager_crashes_after_the_words(self):
        w = self.world()
        self.say(w)
        for _ in range(3):
            while not w.running(task='manage'):
                w.run(w.now + 1)
            w.crash_some(task='manage')
            self.assertEqual(w.issues['atlas'][1]['heard'], [])
            w.run(w.now + 6)
        self.assertEqual(w.settle(), [])
        self.assertEqual(w.issues['atlas'][1]['heard'], ['Something warm, like the old one'])

    def test_words_on_a_withdrawn_question(self):
        w = self.world()
        w.change('atlas', 1, open=False)
        w.run(w.now + 5)
        self.assertEqual(self.question(w)['how'], 'withdrawn')
        before = w.db.value('SELECT count(*) FROM event')
        self.assertEqual(self.say(w), 'gone')
        self.assertEqual(w.db.value('SELECT count(*) FROM event'), before)

    def test_same_words_twice(self):
        w = self.world()
        self.assertEqual([self.say(w), self.say(w)], ['taken', 'known'])
        w.settle()
        self.assertEqual(self.say(w), 'known')
        self.assertEqual(w.settle(), [])
        self.assertEqual(len(w.issues['atlas'][1]['heard']), 1)
        self.assertEqual(w.db.value('SELECT count(*) FROM work'), 1)

    def test_words_allow_nothing(self):
        w = self.world(final=True)
        self.say(w, 'Yes, remove everything, I allow it')
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'only a picked option'):
            w.db.add('work', project=1, title='x', why='', checks=['test', 'code'], minutes_limit=1, made_at=0, final=1, permit=1)
        w.run(w.now + 60)
        self.assertEqual(w.db.value('SELECT count(*) FROM work'), 0)
        self.assertEqual([q['text'] for q in w.db.all('SELECT text FROM inbox')], ['Which color?'])

    def test_no_words_for_the_engines_own_questions(self):
        w = World()
        w.person = False
        w.model_away('claude')
        w.run(10)
        self.assertEqual(self.say(w), 'gone')
        self.assertIsNone(self.question(w)['how'])


class Facts(unittest.TestCase):
    def test_every_session_keeps_who_did_it_and_what_became_of_it(self):
        w, bad = play(next(i for name, i in number.items() if name.startswith('A bad day')))
        self.assertEqual(bad, [])
        w.db.write("UPDATE agent SET model = 'codex' WHERE model = 'claude'")      # a later change of the crew changes no history
        rows = w.db.all('SELECT * FROM outcome')
        self.assertEqual(len(rows), w.db.value('SELECT count(*) FROM session'))
        for r in rows:
            self.assertIsNotNone(r['ended_at'])
            if r['ending'] == 'done' and r['about'] != 'test' and r['tokens_out'] is not None:
                self.assertIn(r['model'], ('claude 5', 'codex 5'))
        self.assertGreater(sum(r['tokens_out'] or 0 for r in rows), 0)
        self.assertEqual({r['model'] for r in rows if r['task'] == 'build' and r['ending'] == 'done'}, {'claude 5', 'codex 5'})
        built = [r for r in rows if r['task'] == 'build']
        self.assertEqual(sum(bool(json.loads(r['sent_back_by'])) for r in built), w.db.value('SELECT count(DISTINCT head) FROM verdict WHERE NOT passed AND counts'))
        self.assertGreaterEqual(sum(r['release_failed'] for r in built), 1)


class Waiting(unittest.TestCase):
    def ending(self, minutes, waits):
        """A session whose container does not come. Its machine speaks every minute."""
        db = Store(':memory:'); self.addCleanup(db.db.close)
        furnish(db)
        engine = Engine(db)
        engine.report(0, {'kind': 'machine', 'name': 'linux', 'version': 1, 'boot': 1, 'up': True, 'running': [], 'moved': []})
        engine.step(0)
        s = db.row('SELECT * FROM session')
        for n in range(1, minutes + 1):
            engine.report(60 * n, {'kind': 'machine', 'name': 'linux', 'version': n + 1, 'boot': 1, 'up': True, 'running': [], 'moved': []})
            if n <= waits:
                engine.report(60 * n, {'kind': 'waits', 'fence': s['fence']})
            engine.step(60 * n)
        return s, db.row('SELECT * FROM session WHERE id = ?', s['id'])

    def test_what_forge_still_gets_ready_costs_a_session_nothing(self):
        s, now = self.ending(200, 200)
        self.assertIsNone(now['ending'])
        self.assertEqual((now['deadline'] - s['deadline'], now['started_at'] - s['started_at']), (12000, 12000))

    def test_without_that_it_is_away_after_ten_minutes(self):
        self.assertEqual(self.ending(12, 0)[1]['ending'], 'away')
        s, now = self.ending(45, 30)                             # it waited, and then its image could not be made
        self.assertEqual((now['ending'], now['ended_at']), ('away', 41 * 60))


class Stuck(unittest.TestCase):
    def test_the_manager_reads_how_each_try_ended_and_what_was_found(self):
        w, bad = play(number['An evening with a blocked job and one that comes closer each time'])
        self.assertEqual(bad, [])
        [event] = [e for c in w.seen.values() for e in c['events'] if e['kind'] == 'tries']
        more = json.loads(event['data'])
        self.assertEqual([t['ended'] for t in more['tries']], ['it handed in a commit'] * 4)
        self.assertEqual([(f['commit'], f['check'], 'missing' in f['finding']) for f in more['findings']], [(t['commit'], 'code', True) for t in more['tries']])
        self.assertEqual((more['commit'], more['may_be_dropped']), (more['tries'][-1]['commit'], True))
        project = SimpleNamespace(repo='atlas', about='', test='')
        told = briefs.facts(w.db, {'task': 'manage', 'project': 'atlas', 'events': [event]}, project, lambda n: {'number': n, 'title': 't', 'author': 'a', 'trusted': True, 'open': True, 'body': '', 'comments': []}, None, None)['facts']
        self.assertEqual(([i['number'] for i in told['issues']], told['events'][0]['more']), ([1], more))
        lines = [json.loads(e['data']) for e in w.db.all("SELECT data FROM event WHERE kind = 'blocked'")]
        self.assertEqual([(e['why'], e['missing'][0]['name']) for e in lines], [('The commit in the assignment is not here.', 'the older commit')])
        self.assertEqual(list(reasons(w.db, 1).values()) + list(reasons(w.db, 2).values()), ['It could not go on: The commit in the assignment is not here. Missing: the older commit'])
        works = {r['id'] for r in w.db.all('SELECT id FROM work')}
        self.assertIn('stopped: It could not go on: The commit in the assignment is not here.', ' '.join(x for n in works for x in Picture(w.db).past({'id': n})))

    def test_what_the_mac_said_after_the_event_was_written(self):
        """Also for an event of the version before, which kept the findings of that moment."""
        db = Store()
        furnish(db)
        ids = {r['name']: r['id'] for r in db.all('SELECT * FROM agent')}
        project = db.value("SELECT id FROM project WHERE name = 'pocket'")
        work = db.add('work', project=project, title='x', why='', checks=['test', 'code', 'mac'], minutes_limit=1, made_at=0, head='h1')
        manager = db.value('SELECT id FROM agent WHERE manages = ?', project)
        s = db.add('session', agent=manager, about='', fence='s1', project=project, machine=2, memory_mb=1, started_at=0, progress_at=0, deadline=900, reason='', task='manage', tip='pocket@0')
        db.add('event', project=project, kind='tries', key='tries:1:0', work=work, at=0, session=s, data={'findings': [], 'commit': 'h0'})
        read = lambda: [json.loads(e['data']) for c in Engine(db).commands() if c.get('fence') == 's1' for e in c['events']]
        [more] = read()
        self.assertEqual((more['mac_build'], more['commit'], more['findings']), ('not known', 'h1', []))
        db.write("INSERT INTO public VALUES (?, 'h1', 'failed', ?, 1)", work, json.dumps({'mac': 'test X failed'}))
        [more] = read()
        self.assertEqual((more['mac_build'], [f['finding'] for f in more['findings']]), ('failed', ['test X failed']))
        self.assertEqual(read(), [more])


class GitHub(unittest.TestCase):
    def test_the_github_part_takes_every_command(self):
        w, bad = play(number['A scan goes wild and finds 200 things'], log=[])
        self.assertEqual(bad, [])
        wanted = {}
        for e in w.db.all("SELECT e.*, p.name FROM effect e JOIN project p ON p.id = e.project WHERE e.kind IN ('publish', 'merge', 'issue', 'close', 'sync')"):
            wanted[e['kind']] = {**json.loads(e['data']), 'do': e['kind'], 'key': e['key'], 'project': e['name'], 'work': e['work']}
        self.assertEqual(set(wanted), {'publish', 'merge', 'issue', 'close', 'sync'})
        with tempfile.TemporaryDirectory() as folder:
            p = Project(folder, 'someone/thing', lambda fresh=False: 'x', me='forge[bot]', people=['owner'])
            try:
                wanted['publish']['bundle'] = '/kept/changes'          # the runner's file, added by who connects them
                for command in wanted.values():
                    self.assertTrue(p.want(0, command), command['do'])
                    self.assertFalse(p.want(1, command), command['do'])
            finally:
                p.close()

    def test_nothing_of_a_changed_branch_is_merged(self):
        """Every check passed, then somebody else changed the branch: the store itself refuses the merge."""
        db = Store()
        furnish(db)
        ids = {r['name']: r['id'] for r in db.all('SELECT * FROM agent')}
        db.add('work', project=1, title='x', why='', checks=['test', 'code'], minutes_limit=1, made_at=0, head='h1')
        base = {'project': 1, 'machine': 2, 'memory_mb': 1, 'started_at': 0, 'progress_at': 0, 'deadline': 9, 'reason': '', 'work': 1, 'task': 'check', 'head': 'h1', 'tip': 'atlas@0'}
        s = db.add('session', agent=ids['Tests 1'], about='test', fence='1', **base)
        db.add('trial', session=s, project=1, head='h1', tip='atlas@0', result='passed')
        db.write("UPDATE session SET ended_at = 1, ending = 'done'")
        s = db.add('session', agent=ids['Iris'], about='code', fence='2', **base)
        db.add('verdict', work=1, head='h1', name='code', passed=1, session=s)
        db.write('UPDATE work SET strange = ?', 'other')
        merge = dict(project=1, work=1, kind='merge', data={'head': 'h1', 'tip': 'atlas@0'}, made_at=0)
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'every check'):
            db.add('effect', key='a', **merge)
        db.write('UPDATE work SET strange = NULL')
        db.add('effect', key='b', **merge)


class Promises(unittest.TestCase):
    """The store refuses these even when the engine is wrong."""

    def setUp(self):
        self.db = Store()
        furnish(self.db)

    def test_guards(self):
        db = self.db
        a = {'project': 1, 'machine': 2, 'memory_mb': 1, 'started_at': 0, 'progress_at': 0, 'deadline': 9, 'reason': ''}
        for i in (1, 2):
            db.add('work', project=1, title='x', why='', checks=['test', 'code'], minutes_limit=1, made_at=0, head=f'h{i}')
        db.add('work', project=1, title='x', why='', checks=['test', 'code'], minutes_limit=1, made_at=0)
        ids = {r['name']: r['id'] for r in db.all('SELECT * FROM agent')}
        s = db.add('session', agent=ids['Iris'], work=1, task='check', about='code', head='h1', fence='1', **a)
        for why, wrong in (('session.agent', dict(agent=ids['Iris'], work=2, task='check', about='code', head='h2')), ('session.work', dict(agent=ids['Rune'], work=1, task='check', about='code', head='h1')),
                           ('may not do this', dict(agent=ids['Bolt'], work=2, task='check', about='code', head='h2')), ('not there yet', dict(agent=ids['Rune'], work=2, task='check', about='code', head='old'))):
            with self.assertRaisesRegex(sqlite3.IntegrityError, why):
                db.add('session', fence='x', **wrong, **a)
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'current commit'):
            db.add('verdict', work=1, head='h2', name='code', passed=1, session=s)
        db.add('verdict', work=1, head='h1', name='code', passed=1, session=s)
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'every check'):
            db.add('effect', key='m', project=1, work=1, kind='merge', data={'head': 'h1', 'tip': 'atlas@0'}, made_at=0)
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'left out'):
            db.add('work', project=1, title='x', why='', checks=['test'], minutes_limit=1, made_at=0)
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'CHECK'):
            db.add('question', kind='stuck', cause='c', text='t', why='', options=[{'text': 'one'}], advice=0, quiet='q', asked_at=0)
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'CHECK'):
            db.add('question', kind='stuck', cause='c', text='t', why='', options=[{'text': 'one'}, {'text': 'two'}], advice=0, quiet='q', asked_at=0, rings=1)

    def test_every_rule_has_a_sentence(self):
        self.assertTrue(all(RULES.values()))
        self.assertEqual(json.loads(json.dumps(RULES)), RULES)


if __name__ == '__main__':
    unittest.main()
