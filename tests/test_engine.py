"""The real engine and the real store in a simulated world. The long runs are in `python3 -m simulation.run`."""
import ast
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from forge.engine import RULES, Engine, Store, findings
from forge.engine.account import WORDS, account
from forge.engine.needed import unneeded
from forge.engine.reports import awaits_simulator, reasons
from forge.github.project import Project
from forge.service import briefs
from forge.web.picture import Picture
from simulation import run
from simulation.scenarios import ALL, chaos, play
from simulation.world import DAY, H, World, furnish
from tests.service.world import Model

ROOT = Path(__file__).resolve().parents[1]
number = {s[0]: i for i, s in enumerate(ALL)}


class Shape(unittest.TestCase):
    def test_engine_touches_nothing_outside(self):
        allowed = {'json', 'sqlite3', 'contextlib', 'pathlib', 'reports', 'engine', 'store', 'forge.machines', 'fnmatch', 'findings', 're'}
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
        events = [(e, json.loads(e['data'])) for c in w.seen.values() for e in c['events'] if e['kind'] == 'failed']
        event, more = max((e for e in events if e[1]['cause'] == 'finding' and len(e[1]['tries']) == 4), key=lambda e: e[0]['id'])
        self.assertEqual([t['ended'] for t in more['tries']], ['it handed in a commit'] * 4)
        self.assertEqual([(f['commit'], f['check'], 'missing' in f['finding']) for f in more['findings']], [(t['commit'], 'code', True) for t in more['tries']])
        self.assertEqual((more['commit'], more['may_be_dropped'], more['owner_is_next']), (more['tries'][-1]['commit'], True, False))
        project = SimpleNamespace(repo='atlas', about='', test='')
        told = briefs.facts(w.db, {'task': 'manage', 'project': 'atlas', 'events': [event]}, project, lambda n: {'number': n, 'title': 't', 'author': 'a', 'trusted': True, 'open': True, 'body': '', 'comments': []}, None, None)['facts']
        got = told['events'][0]['more']
        self.assertEqual(([i['number'] for i in told['issues']], {**got, 'findings': more['findings']}), ([1], {**more, 'earlier_findings': got['earlier_findings']}))
        self.assertEqual((got['findings'], [f['commit'] for f in got['earlier_findings']]), (more['findings'][-1:], [f['commit'] for f in more['findings'][:-1]]))
        self.assertEqual([(m['tries'][0]['ended'], m['missing'][0]['name']) for _, m in events if m['cause'] == 'lacks something'], [('It could not go on: The commit in the assignment is not here. Missing: the older commit', 'the older commit')])
        self.assertEqual(list(reasons(w.db, 1).values()) + list(reasons(w.db, 2).values()), ['It could not go on: The commit in the assignment is not here. Missing: the older commit'])
        works = {r['id'] for r in w.db.all('SELECT id FROM work')}
        self.assertIn('stopped: It could not go on: The commit in the assignment is not here.', ' '.join(x for n in works for x in Picture(w.db).past({'id': n})))

    def store(self, project, checks, works=1):
        db = Store()
        furnish(db)
        db.set('mode', 'running')
        p = db.value('SELECT id FROM project WHERE name = ?', project)
        db.write('INSERT INTO issue VALUES (?, 1, 1, 1, 1, ?, ?)', p, 'Issue 1', 'a')
        for n in range(works):
            db.add('work', project=p, title=f'job {n + 1}', why='Old words.', checks=checks, minutes_limit=100, made_at=0, head=f'h{n + 1}')
            db.add('work_issue', work=n + 1, project=p, number=1)
        return db, p

    def session(self, db, p, name, task, made=None, ended=False, **more):
        agent = db.row('SELECT id, memory_mb FROM agent WHERE name = ?', name)
        n = db.value('SELECT count(*) FROM session')
        s = db.add('session', **{'agent': agent['id'], 'about': '', 'fence': f's{n + 1}', 'project': p, 'machine': 2, 'memory_mb': agent['memory_mb'], 'started_at': n, 'progress_at': n, 'deadline': 9e9, 'reason': '', 'task': task, 'tip': 't', **more})
        if made or ended:
            db.write("UPDATE session SET ended_at = ?, ending = 'done', released_at = ?, made = ? WHERE id = ?", n + .5, n + .5, made, s)
        return s

    def manager(self, db, p):
        return db.value('SELECT name FROM agent WHERE manages = ?', p)

    def test_what_the_mac_said_after_the_event_was_written(self):
        """The manager reads what is known when its session starts, and the next builder too."""
        db, p = self.store('pocket', ['test', 'code', 'mac'])
        s = self.session(db, p, self.manager(db, p), 'manage')
        db.add('event', project=p, kind='failed', key='failed:1:h1', work=1, at=0, session=s, data={'cause': 'finding'})
        read = lambda: [json.loads(e['data']) for c in Engine(db).commands() if c.get('fence') == 's1' for e in c['events']]
        [more] = read()
        self.assertEqual((more['mac_build'], more['commit'], more['findings']), ('not known', 'h1', []))
        db.write("INSERT INTO public VALUES (1, 'h1', 'failed', ?, 1)", json.dumps({'mac': 'test X failed'}))
        [more] = read()
        self.assertEqual((more['cause'], more['mac_build'], [f['finding'] for f in more['findings']]), ('finding', 'failed', ['test X failed']))
        self.assertEqual(read(), [more])
        project = SimpleNamespace(repo='pocket', about='', test='')
        text = lambda n: {'number': n, 'title': 't', 'author': 'a', 'trusted': True, 'open': True, 'body': '', 'comments': []}
        brief = lambda: briefs.facts(db, {'task': 'build', 'project': 'pocket', 'work': 1, 'head': 'h1', 'tip': 't', 'reason': '', 'findings': []}, project, text, lambda s: '', None)
        self.assertEqual(brief()['mac_build'], 'failed')
        db.write("UPDATE public SET state = 'passed'")
        self.assertEqual(brief()['mac_build'], 'passed')
        db.write('DELETE FROM public')
        self.assertNotIn('mac_build', brief())

    def test_the_manager_answers_shortly(self):
        """Empty words keep the old ones, also what the job needs. The cause is kept, for the history and for a question."""
        db, p = self.store('atlas', ['test', 'code'])
        db.write("UPDATE work SET needs = '[\"database\"]'")
        s = self.session(db, p, self.manager(db, p), 'manage')
        db.add('event', project=p, kind='failed', key='failed:1:h1', work=1, at=0, session=s, data={'cause': 'conflict'})
        answer = {'go_on': [{'work': 1, 'why': '', 'wish': 'Juno', 'needs': [], 'lacks': None}], 'because': [{'work': 1, 'text': 'The main branch moved.'}]}
        engine = Engine(db)
        self.assertEqual(engine.report(5, {'kind': 'done', 'fence': 's1', 'result': answer}), 'taken')
        w = db.row('SELECT why, needs, wish_by, (SELECT name FROM agent WHERE id = wish) AS wish, fresh_from FROM work')
        self.assertEqual(tuple(w), ('Old words.', '["database"]', 'manager', 'Juno', 0))
        self.assertTrue(db.value("SELECT 1 FROM history WHERE did = 'Why it failed (conflict): The main branch moved.' AND work = 1"))
        self.assertEqual(db.value("SELECT json_extract(data, '$.because') FROM event WHERE handled_at IS NOT NULL"), 'The main branch moved.')

    def test_a_missing_part_is_planned_beside_the_work_that_goes_on_but_never_the_same_twice(self):
        db, p = self.store('atlas', ['test', 'code'])
        s = self.session(db, p, self.manager(db, p), 'manage')
        db.add('event', project=p, kind='failed', key='failed:1:h1', work=1, at=0, session=s, data={'cause': 'finding'})
        work = lambda title, why: {'title': title, 'why': why, 'issues': [1]}
        answer = {'go_on': [{'work': 1, 'why': 'Better words.'}], 'because': [{'work': 1, 'text': 'A part was never planned.'}],
                  'works': [work('The second part', 'Its own words.'), work('JOB  1', 'Other words.'), work('Another name', 'better words.')]}
        self.assertEqual(Engine(db).report(5, {'kind': 'done', 'fence': 's1', 'result': answer}), 'taken')
        self.assertEqual([tuple(r) for r in db.all('SELECT title, why, dropped FROM work ORDER BY id')], [('job 1', 'Better words.', None), ('The second part', 'Its own words.', None)])
        told = [(e['number'], json.loads(e['data'])) for e in db.all("SELECT * FROM event WHERE kind = 'refused' ORDER BY id")]
        self.assertEqual([(n, m['title'], m['refused']) for n, m in told], [(1, 'JOB  1', 'Work 1 is the same and still open.'), (1, 'Another name', 'Work 1 is the same and still open.')])
        again = self.session(db, p, self.manager(db, p), 'manage')
        db.write("UPDATE event SET session = ? WHERE kind = 'refused'", again)
        Engine(db).report(6, {'kind': 'done', 'fence': 's2', 'result': {'works': [work('job 1', '')]}})
        self.assertEqual(db.value("SELECT count(*) FROM event WHERE kind = 'refused'"), 2)       # it is told once
        self.assertEqual((db.value('SELECT count(*) FROM work'), db.value('SELECT count(*) FROM event WHERE handled_at IS NULL')), (2, 0))

    def test_an_update_while_the_person_is_asked_too_early(self):
        """The version before asked the person after four failures of a work that replaced another one: its manager had one turn for the first, and never heard of the second."""
        db, p = self.store('atlas', ['test', 'code'], works=2)
        db.write('UPDATE work SET head = NULL')
        for work in (1, 2):
            for n in range(4):
                self.session(db, p, 'Cleo', 'build', work=work, made=f'c{work}{n}')
                db.write('UPDATE work SET head = ? WHERE id = ?', f'c{work}{n}', work)
                s = self.session(db, p, 'Rune', 'check', about='code', work=work, head=f'c{work}{n}', ended=True)
                db.add('verdict', work=work, head=f'c{work}{n}', name='code', passed=0, session=s, finding=f'finding {n}')
        s = self.session(db, p, self.manager(db, p), 'manage', ended=True)
        db.add('event', project=p, kind='tries', key='tries:1:0', work=1, at=1, session=s, handled_at=2)
        db.write("UPDATE work SET dropped = 'the manager planned it differently' WHERE id = 1")
        q = db.add('question', project=p, kind='stuck', cause='stuck:2', text='"job 2" failed 4 times.', why='', options=[{'text': 'a'}, {'text': 'b'}], advice=0, quiet='x', asked_at=3, default_at=9e9)
        db.write('INSERT INTO question_work VALUES (?, 2)', q)
        engine = Engine(db)
        for m in db.all('SELECT name, version FROM machine'):
            engine.report(10, {'kind': 'machine', 'name': m['name'], 'version': m['version'] + 1, 'up': True, 'running': [], 'moved': []})
        commands = engine.step(11)
        self.assertEqual(tuple(db.row('SELECT how, choice FROM question')), ('withdrawn', None))
        self.assertEqual(tuple(db.row('SELECT head, dropped FROM work WHERE id = 2')), ('c23', None))
        [e] = [e for c in commands if c['do'] == 'start' and c['task'] == 'manage' for e in c['events'] if e['kind'] == 'failed']
        more = json.loads(e['data'])
        self.assertEqual((e['work'], more['cause'], [f['finding'] for f in more['findings']], more['commit'], more['owner_is_next']), (2, 'finding', [f'finding {n}' for n in range(4)], 'c23', False))
        self.assertFalse([c for c in commands if c['do'] == 'start' and c['work'] == 2])
        [start] = [c for c in commands if c['do'] == 'start' and c['task'] == 'manage' and c['project'] == 'atlas']
        engine.report(12, {'kind': 'done', 'fence': start['fence'], 'result': {'go_on': [{'work': 2, 'why': '', 'wish': 'Cleo', 'needs': [], 'lacks': None}]}})
        [build] = [c for c in engine.step(13) if c['do'] == 'start' and c['work'] == 2]
        self.assertEqual((build['task'], build['agent'], build['head'], len(build['findings'])), ('build', 'Cleo', 'c23', 4))


class Workshop(unittest.TestCase):
    """A builder's place on the Mac. The rest is in the scenarios."""

    def setUp(self):
        self.db = db = Store()
        furnish(db, workshop=True)
        self.p = db.value("SELECT id FROM project WHERE name = 'pocket'")
        db.set('time', 1000)
        for n in (1, 2):
            db.add('work', project=self.p, title=f'job {n}', why='Words.', checks=['test', 'code', 'mac'], minutes_limit=100, made_at=0)

    def commit(self, work, head, at):
        self.db.write('UPDATE work SET head = ? WHERE id = ?', head, work)
        self.db.add('effect', key=f'publish:{head}', project=self.p, work=work, kind='publish', data={'head': head}, state='done', made_at=at, ended_at=at)

    def may(self, what='new', project='pocket'):
        before = self.db.db.total_changes
        try:
            return Engine(self.db).workshop(project, what)
        finally:
            self.assertEqual(self.db.db.total_changes, before)

    def power(self, battery, at, charger_w=0, **more):
        Engine(self.db).report(at, {'kind': 'power', 'machines': ['mac', 'linux'], 'battery': battery, 'charger_w': charger_w, 'used_w': 40, 'speed': 1, 'theirs': False, **more})

    def test_a_check_goes_first_until_the_mac_has_answered(self):
        self.assertIsNone(self.may())
        self.commit(1, 'h1', 900)
        self.assertEqual([self.may(x) for x in ('new', 'open')], ['The Mac is needed for a check.'] * 2)
        fact = {'kind': 'done', 'fence': 'mac:1:h1', 'result': {'head': 'h1', 'state': 'passed'}}
        self.assertEqual([Engine(self.db).report(1001, dict(fact)) for _ in range(2)], ['known'] * 2)
        self.assertIsNone(self.may('open'))                    # though its other checks still run
        self.db.add('effect', key='again:1', project=self.p, work=1, kind='again', data={'head': 'h1'}, state='done', made_at=1002, ended_at=1002)
        self.assertIsNotNone(self.may())                       # built once more

    def test_no_commit_holds_the_mac_for_ever(self):
        self.commit(1, 'h1', 900)
        self.db.set('time', 900 + 160 * 60)
        self.assertIsNone(self.may())                          # nobody ever heard of its build
        self.db.set('time', 1000)
        self.db.write('''INSERT INTO public VALUES (1, 'h1', 'failed', '["lint"]', 0)''')
        self.assertIsNone(self.may())                          # sent back: its own builder needs the Mac now

    def test_somebody_elses_build(self):
        for at, free_gb, new in ((2000, 32, True), (2120, 20, False), (2240, None, False)):
            self.power(.9, at, 96, theirs=1, free_gb=free_gb)
            self.assertEqual((self.may('new') is None, self.may('open')), (new, None), free_gb)
        self.assertEqual(self.may('new'), 'Somebody else builds an app on the Mac.')

    def test_the_battery(self):
        for battery, new, open_ in ((.5, True, True), (.2, False, True), (.1, False, False)):
            self.power(battery, 1000 + 1000 * (1 - battery))
            self.assertEqual((self.may('new') is None, self.may('open') is None), (new, open_), battery)
        self.assertEqual(self.may('open'), 'The battery of the Mac is low.')

    def test_only_where_the_mac_builds(self):
        self.db.write("DELETE FROM allowed WHERE project <> ? AND agent IN (SELECT id FROM agent WHERE role = 'mac')", self.p)
        self.assertEqual([self.may(project=p) is None for p in ('pocket', 'atlas', 'nobody')], [True, False, False])
        self.db.write("UPDATE machine SET up = 0 WHERE name = 'mac'")
        self.assertEqual(self.may(), 'The Mac cannot be reached.')


class Place(unittest.TestCase):
    """GitHub builds in its own order: a commit takes the place on the Mac once the Mac has answered about it."""

    def setUp(self):
        self.db = db = Store()
        furnish(db)
        self.p = p = db.value("SELECT id FROM project WHERE name = 'pocket'")
        self.t = 100000.0
        db.set('time', self.t), db.set('clock', self.t), db.set('mode', 'running')
        db.write("UPDATE machine SET up = 1, heard_at = ?", self.t)
        db.write("UPDATE project SET tip = 'm0', checks = ? WHERE id = ?", '["mac"]', p)
        for n in (1, 2):
            db.add('work', project=p, title=f'job {n}', why='Words.', checks=['mac'], minutes_limit=100, made_at=0, head=f'h{n}', built_on='m0')
            db.add('effect', key=f'publish:h{n}', project=p, work=n, kind='publish', data={'head': f'h{n}'}, state='done', made_at=self.t, ended_at=self.t)

    def mac(self, after=0, without=()):
        self.db.set('time', self.t + after)
        engine = Engine(self.db, without)
        engine.look()
        return [w['id'] for _, _, _, w, about, *_ in engine.turns() if about == 'mac']

    def says(self, head, state='passed'):
        Engine(self.db).report(self.t + 1, {'kind': 'done', 'fence': f'mac:0:{head}', 'result': {'head': head, 'state': state, 'finding': '', 'why': ''}})

    def test_whichever_is_built_first_goes_first(self):
        self.assertEqual((self.mac(), self.mac(without=('heard',))), ([], [1, 2]))
        self.says('h2')
        self.assertEqual(self.mac(2), [2])
        self.says('h1', 'machine')                             # the Mac's own fault is an answer too
        self.assertEqual(self.mac(3), [1, 2])

    def test_a_new_build_or_a_new_commit_waits_for_its_own_answer(self):
        self.says('h1')
        self.db.add('effect', key='again:1', project=self.p, work=1, kind='again', data={'head': 'h1'}, state='done', made_at=self.t + 5, ended_at=self.t + 5)
        self.assertEqual(self.mac(6), [])
        self.says('h2')
        self.db.write("UPDATE work SET head = 'h3' WHERE id = 2")
        self.assertEqual(self.mac(7), [])

    def test_what_another_thread_wrote_counts_at_once(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'engine.sqlite'
            self.db.db.execute('VACUUM INTO ?', (str(path),))
            one, other = Store(str(path)), Store(str(path))
            engine = Engine(one)
            engine.look()
            self.assertEqual(engine.asked_at(1), self.t)
            other.add('effect', key='again:1', project=self.p, work=1, kind='again', data={'head': 'h1'}, state='done', made_at=self.t, ended_at=self.t + 5)
            engine.report(self.t + 6, {'kind': 'done', 'fence': 'mac:1:h1', 'result': {'head': 'h1', 'state': 'passed'}})
            self.assertTrue(one.value("SELECT 1 FROM event WHERE key = ?", f'mac said:h1:{self.t + 5}'))
            engine.step(self.t + 7)
            self.assertEqual(engine.asked_at(1), self.t + 5)
            one.db.close(), other.db.close()

    def test_a_silent_mac_is_noticed(self):
        self.assertEqual((self.mac(161 * 60), self.mac(159 * 60, ('overdue',)), self.mac(161 * 60, ('overdue',))), ([], [], [1, 2]))
        self.db.write("UPDATE machine SET up = 0 WHERE name = 'mac'")
        self.assertEqual(self.mac(10), [1, 2])                 # so that the reason is shown
        self.db.write("UPDATE machine SET up = 1 WHERE name = 'mac'")
        self.db.set('time', self.t)
        for minute in range(0, 336, 5):                         # the manager hears of both, and the place on the Mac stays free
            self.db.write('UPDATE machine SET heard_at = ?', self.t + minute * 60)
            Engine(self.db).step(self.t + minute * 60)
        self.assertEqual([r[0] for r in self.db.all("SELECT work FROM event WHERE kind = 'machine' ORDER BY work")], [1, 2])
        self.assertFalse(self.db.all('SELECT 1 FROM session WHERE on_mac'))


class Overdue(unittest.TestCase):
    """Each commit has its own time to be answered by the Mac."""

    def setUp(self):
        self.db = db = Store()
        furnish(db)
        self.t, self.last = 100000.0, 0
        db.set('time', self.t), db.set('clock', self.t), db.set('mode', 'running')
        self.p = db.value("SELECT id FROM project WHERE name = 'pocket'")
        self.other = db.value("SELECT id FROM project WHERE name = 'atlas'")
        db.write('UPDATE project SET checks = ? WHERE id IN (?, ?)', '["mac"]', self.p, self.other)
        for n, p in ((1, self.p), (2, self.other)):
            db.add('work', project=p, title=f'job {n}', why='Words.', checks=['mac'], minutes_limit=100, made_at=0, head=f'h{n}', built_on=db.value('SELECT tip FROM project WHERE id = ?', p))
            self.asked(n, 0)

    def asked(self, work, at, key='publish'):
        project = self.db.value('SELECT project FROM work WHERE id = ?', work)
        e = self.db.add('effect', key=f'{key}:{work}:{at}', project=project, work=work, kind=key, data={'head': f'h{work}', 'tip': '', 'with': [], 'base': ''}, made_at=self.t + at * 60)
        self.db.write("UPDATE effect SET state = 'done', ended_at = ? WHERE id = ?", self.t + at * 60, e)

    def until(self, minutes, anew=True):
        """Steps every five minutes, by an engine that starts anew each time. The machines are heard all the time."""
        while self.last < minutes:
            self.last += 5
            self.db.write('UPDATE machine SET heard_at = ?', self.t + self.last * 60)
            Engine(self.db).step(self.t + self.last * 60)

    def said(self, head, at, state='passed'):
        Engine(self.db).report(self.t + at * 60, {'kind': 'done', 'fence': f'mac:x:{head}', 'result': {'head': head, 'state': state, 'why': 'Words.', 'again': False}})

    def told(self):
        return [(e['work'], round((e['at'] - self.t) / 60)) for e in self.db.all("SELECT work, at FROM event WHERE kind = 'machine' ORDER BY id")]

    def test_answers_about_later_commits_change_nothing(self):
        for at in (50, 100, 150):
            self.until(at)
            self.asked(2, at - 1, 'again')
            self.said('h2', at)
        self.until(155)
        self.assertEqual(self.told(), [])
        self.until(200)
        self.assertIn(self.told(), ([(1, 160)], [(1, 165)], [(1, 170)]))
        self.assertFalse(self.db.all("SELECT 1 FROM session WHERE on_mac AND work = 1"))

    def test_a_commit_that_came_before_moves_it(self):
        self.asked(1, 10, 'again')
        self.until(100)
        self.said('h2', 100)
        self.until(415)
        self.assertEqual([x for x in self.told() if x[0] == 1], [])
        self.until(435)                                        # nothing at all from the Mac since then: twice as long
        self.assertIn([x for x in self.told() if x[0] == 1], ([(1, 420)], [(1, 425)], [(1, 430)]))        # it is looked at every eight minutes

    def test_a_long_line_is_no_silence(self):
        """Earlier commits are answered one after the other; only when a later one is does somebody hear of it."""
        for n in range(3, 9):
            self.db.add('work', project=self.other, title=f'job {n}', why='Words.', checks=['mac'], minutes_limit=100, made_at=0, head=f'h{n}', built_on='x')
            self.asked(n, 0 if n < 8 else 20)
        self.asked(1, 10, 'again')
        for n in range(3, 8):
            self.until(100 * (n - 2))
            self.said(f'h{n}', 100 * (n - 2))
        self.assertNotIn(1, [w for w, _ in self.told()])
        self.said('h8', 505)
        self.until(530)
        self.assertNotIn(1, [w for w, _ in self.told()])
        self.until(550)
        self.assertIn(1, [w for w, _ in self.told()])

    def test_time_without_listening_does_not_count(self):
        self.until(100)
        self.db.write("UPDATE project SET state = 'off'")
        self.until(300)
        self.db.write("UPDATE project SET state = 'on'")
        self.until(600)
        self.assertEqual(self.told(), [])
        self.until(640)
        self.assertEqual({w for w, _ in self.told()}, {1, 2})

    def test_an_answer_after_all(self):
        self.until(335)
        self.assertEqual({w for w, _ in self.told()}, {1, 2})
        self.db.write('UPDATE event SET session = NULL, handled_at = NULL')
        self.said('h1', 336)
        self.assertEqual([r[0] for r in self.db.all("SELECT work FROM event WHERE kind = 'machine' AND handled_at IS NULL")], [2])

    def test_a_late_answer_about_a_replaced_commit(self):
        self.until(335)
        self.db.write("UPDATE work SET head = 'h1b' WHERE id = 1")
        self.said('h1', 336)
        self.assertFalse(self.db.all("SELECT 1 FROM event WHERE kind = 'mac said'"))
        self.assertEqual(self.db.value('SELECT head FROM work WHERE id = 1'), 'h1b')


class Receipt(unittest.TestCase):
    """A merge and the new main version it made are told one after the other, and the engine may take a step, or start anew, in between."""

    def setUp(self):
        self.db = db = Store()
        furnish(db)
        self.p = db.value("SELECT id FROM project WHERE name = 'atlas'")
        self.t = 100000.0
        db.set('time', self.t), db.set('clock', self.t), db.set('mode', 'running')
        db.write('UPDATE machine SET up = 1, heard_at = ?', self.t)
        db.write("UPDATE project SET tip = 'm0', tip_version = 1, checks = ? WHERE id = ?", '["test"]', self.p)
        for n in (1, 2):
            db.add('work', project=self.p, title=f'job {n}', why='Words.', checks=['test'], minutes_limit=100, made_at=0, head=f'h{n}', built_on='m0')
        a = db.row("SELECT id, model FROM agent WHERE role = 'test'")
        s = db.add('session', agent=a['id'], machine=db.value("SELECT id FROM machine WHERE name = 'linux'"), memory_mb=1, model=a['model'], project=self.p, work=1, task='check', about='test', head='h1', tip='m0', reason='check', fence='s1', started_at=1, progress_at=1, deadline=9)
        db.write("UPDATE session SET ended_at = 2, ending = 'done', released_at = 2 WHERE id = ?", s)
        db.add('trial', session=s, project=self.p, head='h1', tip='m0', result='passed')
        db.add('effect', key='merge:1:0', project=self.p, work=1, kind='merge', data={'head': 'h1', 'tip': 'm0'}, made_at=self.t)

    def wanted(self, after=0):
        """Which commits would be tested now, by an engine that has just started. '' is the main branch."""
        self.db.set('time', self.t + after)
        engine = Engine(self.db)
        engine.look()
        return sorted((w['head'] if w else '') for _, _, p, w, about, *_ in engine.turns() if about == 'test' and p['id'] == self.p)

    def tip(self, tip='m1', version=2, after=1):
        Engine(self.db).report(self.t + after, {'kind': 'tip', 'project': 'atlas', 'tip': tip, 'version': version})

    def receipt(self, on='m0', ok=True, after=2, tip='m1', version=2):
        Engine(self.db).report(self.t + after, {'kind': 'effect', 'key': 'merge:1:0', 'project': 'atlas', 'ok': ok, 'tip': tip, 'version': version, 'on': on})

    def test_the_tip_first_and_the_receipt_first(self):
        self.tip()
        self.assertEqual(self.wanted(1.5), ['h2'])             # another job needs its tests on the new version in any case
        self.receipt()
        self.assertEqual(self.wanted(3), ['h2'])

    def test_the_receipt_first(self):
        self.receipt()
        self.assertEqual(self.wanted(3), ['h2'])
        self.tip(after=4)
        self.assertEqual(self.wanted(5), ['h2'])

    def test_another_parent_than_the_tested_one(self):
        self.tip()
        self.receipt(on='somebody else')
        self.assertEqual(self.wanted(3), ['', 'h2'])

    def test_a_merge_that_did_not_happen(self):
        self.tip('pushed')
        self.receipt(ok=False, tip='pushed')
        self.assertEqual(self.wanted(3), ['', 'h1', 'h2'])

    def test_no_receipt_at_all(self):
        self.tip()
        self.tip('m2', 3, after=100)                           # that it moves again gives nobody a new time to wait
        self.assertEqual(self.wanted(115), ['h2'])
        self.assertEqual(self.wanted(125), ['', 'h1', 'h2'])

    def test_other_projects_do_not_wait(self):
        self.tip()
        self.db.write("UPDATE project SET tip = 'x1' WHERE name = 'letters'")
        self.db.set('time', self.t + 2)
        engine = Engine(self.db)
        engine.look()
        self.assertTrue([1 for _, _, p, w, about, *_ in engine.turns() if about == 'test' and p['name'] == 'letters'])


class Account(unittest.TestCase):
    """Why something waited is kept, and the time of each job adds up."""

    def test_the_table_stays_small_and_holds_no_words(self):
        jobs = 0
        for seed in (21, 22):
            w, bad, _ = chaos(seed, crash=False)
            self.assertEqual(bad, [])
            jobs += (n := w.db.value('SELECT count(*) FROM work'))
            size = w.db.value('SELECT sum(length(turn) + length(code) + length(data) + 40) FROM waited')          # 40: the numbers, and the two indexes
            self.assertLess(size / n, 1000)                    # below 1 MB for 1000 jobs
            known = {r[0] for t in ('machine', 'model', 'project', 'agent') for r in w.db.all(f'SELECT name FROM {t}' if t != 'agent' else 'SELECT id FROM agent')}
            for r in w.db.all('SELECT turn, code, data FROM waited'):
                self.assertIn(r['code'], WORDS)
                for key, value in json.loads(r['data']).items():
                    self.assertTrue(isinstance(value, (int, float)) or value in known or key in ('thing', 'needs', 'what'), (key, value))
                self.assertRegex(r['turn'], r'^(forge|program|(rest|ready|project):\d+|(manage|build|check):[\w-]+:\w*)$')
            wishes = [i['title'] for i in w.db.all('SELECT title FROM issue')] + [r[0] for r in w.db.all('SELECT title FROM work')]
            text = json.dumps([tuple(r) for r in w.db.all('SELECT * FROM waited')])
            self.assertEqual([t for t in wishes if t in text], [])
        self.assertGreater(jobs, 50)

    def test_a_switch_is_written_once_with_who_and_a_start_with_its_version(self):
        db = Store()
        furnish(db)
        t = 100000.0
        db.set('time', t), db.set('clock', t), db.set('mode', 'running')
        engine = Engine(db)
        for i, fact in enumerate(({'kind': 'began', 'version': 'abc123'}, {'kind': 'switch', 'state': 'stopped', 'by': 'page'}, {'kind': 'switch', 'state': 'stopped', 'by': 'page'},
                                  {'kind': 'switch', 'project': 'atlas', 'state': 'stopped', 'by': 'command'}, {'kind': 'switch', 'state': 'running'})):
            engine.report(t + 60 * i, fact)
        self.assertEqual([tuple(r) for r in db.all('SELECT code, did FROM history WHERE code IS NOT NULL ORDER BY id')],
                         [('version', 'Forge started with version abc123.'), ('forge off', 'Forge was switched off on the page.'), ('project off', 'atlas was switched off with the command.'), ('forge on', 'Forge was switched on by hand.')])
        self.assertEqual([(r['code'], r['since'], r['until']) for r in db.all('SELECT * FROM waited ORDER BY id')], [('forge off', t + 60, t + 240), ('project off', t + 180, None)])

    def test_the_time_the_program_was_off_is_a_part(self):
        db = Store()
        furnish(db)
        t = 100000.0
        db.set('time', t), db.set('clock', t), db.set('mode', 'running')
        db.add('work', project=1, title='job', why='Words.', checks=json.loads(db.value('SELECT checks FROM project WHERE id = 1')), minutes_limit=100, made_at=t)
        Engine(db).report(t + 5 * 3600, {'kind': 'began', 'version': 'x'})
        got = account(db, 1)
        self.assertEqual(round(dict(got['parts'])[WORDS['program off']]), 299)
        self.assertAlmostEqual(got['minutes'], 300)
        self.assertAlmostEqual(sum(m for _, m in got['parts']), 300)
        self.assertIsNone(account(db, 99))


class Needed(unittest.TestCase):
    """A build that has just got the Mac asks whether its commit is still needed."""

    def setUp(self):
        self.db = db = Store()
        furnish(db)
        self.p = p = db.value("SELECT id FROM project WHERE name = 'pocket'")
        db.set('time', 100000.0), db.set('clock', 100000.0), db.set('mode', 'running')
        db.write("UPDATE machine SET up = 1, heard_at = 100000")
        db.write("UPDATE project SET tip = 'm1' WHERE id = ?", p)
        self.agent = db.row("SELECT id, model FROM agent WHERE role = 'builder' AND needs = '[]' ORDER BY id LIMIT 1")
        self.code = db.row("SELECT id, model FROM agent WHERE role = 'code' ORDER BY id LIMIT 1")
        self.linux = db.value("SELECT id FROM machine WHERE name = 'linux'")
        self.one = self.work('h1', 'm1')

    def work(self, head, on, checks=('test', 'code', 'mac')):
        w = self.db.add('work', project=self.p, title='job ' + head, why='Words.', checks=list(checks), minutes_limit=100, made_at=0, head=head, built_on=on)
        self.db.add('effect', key='publish:' + head, project=self.p, work=w, kind='publish', data={'head': head}, state='done', made_at=100000, ended_at=100000)
        return w

    def session(self, work, head, about='code', task='check', agent=None):
        a = agent or self.code
        return self.db.add('session', fence=f'{task}:{work}:{head}:{about}', task=task, about=about, project=self.p, work=work, head=head, agent=a['id'], model=a['model'], machine=self.linux,
                           reason='x', memory_mb=1, started_at=0, progress_at=0, deadline=200000)

    def says(self, head='h1', project='pocket'):
        before = self.db.db.total_changes
        try:
            return unneeded(Engine(self.db), project, head)
        finally:
            self.assertEqual(self.db.db.total_changes, before)

    def pass_all_but_the_mac(self, work, head):
        s = self.checked(work, head, 1)
        self.db.add('trial', session=s, project=self.p, head=head, tip='m1', result='passed')

    def checked(self, work, head, passed):
        s = self.finished(work, head)
        self.db.add('verdict', work=work, head=head, name='code', passed=passed, session=s, finding='' if passed else 'A.swift:3: wrong')
        return s

    def finished(self, work, head):
        s = self.session(work, head)
        self.db.write("UPDATE session SET ended_at = 10, released_at = 10, ending = 'done' WHERE id = ?", s)
        return s

    def test_what_can_be_merged_is_built_and_so_is_what_forge_does_not_know(self):
        self.assertEqual([self.says(), self.says('h9'), self.says('h1', 'atlas'), self.says('h1', 'nothing')], [None] * 4)
        self.pass_all_but_the_mac(self.one, 'h1')
        self.assertIsNone(self.says())

    def test_dropped_work(self):
        self.db.write("UPDATE work SET dropped = 'you chose to' WHERE id = ?", self.one)
        self.assertEqual(self.says(), 'over')

    def test_a_newer_commit_took_its_place(self):
        self.finished(self.one, 'h1')
        self.db.write("UPDATE work SET head = 'h2' WHERE id = ?", self.one)
        self.assertEqual((self.says(), self.says('h2')), ('replaced', None))
        self.db.add('effect', key='update:x', project=self.p, work=self.one, kind='update', data={'head': 'h2', 'tip': 'm1'}, made_at=100000)      # GitHub may be ahead of Forge
        self.assertEqual((self.says(), self.says('h2')), (None, None))

    def test_a_refused_commit(self):
        self.checked(self.one, 'h1', 0)
        self.assertIsNone(self.says())                         # nobody repairs it yet, and nobody else waits: what the Mac says helps the next builder
        two = self.work('h2', 'm1')
        self.assertEqual((self.says(), self.says('h2')), ('refused', None))
        self.db.write("UPDATE work SET dropped = 'x' WHERE id = ?", two)
        self.assertIsNone(self.says())
        self.session(self.one, 'h1', about='', task='build', agent=self.agent)
        self.assertEqual(self.says(), 'refused')

    def test_a_commit_behind_the_main_branch(self):
        self.db.write("UPDATE project SET tip = 'm2' WHERE id = ?", self.p)
        self.assertIsNone(self.says())                         # an early failure is worth something while other checks run
        two = self.work('h2', 'm2')
        self.assertEqual((self.says(), self.says('h2')), ('behind', None))       # but not while one waits that can be merged
        self.db.write("UPDATE work SET dropped = 'x' WHERE id = ?", two)
        self.assertIsNone(self.says())
        s = self.checked(self.one, 'h1', 1)
        self.db.add('trial', session=s, project=self.p, head='h1', tip='m2', result='passed')
        self.assertEqual(self.says(), 'behind')                # all it still needs is the Mac, so it gets a new commit first

    def test_an_inspector_with_an_open_session_gets_its_app(self):
        self.db.write("UPDATE work SET dropped = 'x' WHERE id = ?", self.one)
        w = self.work('h3', 'm1', ['test', 'code', 'mac', 'simulator'])
        self.pass_all_but_the_mac(w, 'h3')
        a = self.db.row("SELECT id, model FROM agent WHERE role = 'simulator'")
        self.db.write('UPDATE agent SET machine = ? WHERE id = ?', self.linux, a['id'])
        self.session(w, 'h3', about='simulator', agent=a)
        self.db.write("UPDATE project SET tip = 'm2' WHERE id = ?", self.p)
        self.assertIsNone(self.says('h3'))

    def test_a_commit_left_out_once_is_built_when_its_turn_comes(self):
        """No verdict, no failure and nothing for the manager: only one more order to build it."""
        self.pass_all_but_the_mac(self.one, 'h1')
        no = {'head': 'h1', 'state': 'machine', 'what': 'not needed', 'why': 'x', 'again': True}
        engine = Engine(self.db)
        engine.report(100001, {'kind': 'done', 'fence': 'mac:1:h1', 'result': no})
        engine.step(100002)
        s = self.db.row("SELECT * FROM session WHERE about = 'mac' AND ended_at IS NULL")
        self.assertEqual(s['head'], 'h1')
        engine.report(100003, {'kind': 'done', 'fence': s['fence'], 'result': no})
        self.assertEqual([r[0] for r in self.db.all("SELECT kind FROM effect WHERE state = 'open' AND work = ?", self.one)], ['again'])
        self.assertEqual([self.db.value('SELECT count(*) FROM ' + x) for x in ("verdict WHERE name = 'mac'", 'public', "event WHERE kind IN ('machine', 'failed')", 'question')], [0] * 4)

    def test_the_question_is_what_keeps_the_next_to_merge_from_waiting(self):
        i = next(i for i, (name, *_) in enumerate(ALL) if name == 'The Mac is asked for commits that the main branch has moved past')
        self.assertEqual(play(i)[1], [])
        self.assertIn('the next to merge waited behind them', play(i, asks=False)[1])


class Unanswered(unittest.TestCase):
    """When nobody answers: what can be undone is done after an hour, twice for one issue. Each time an engine that has just started."""

    def setUp(self):
        self.db = db = Store()
        furnish(db)
        self.p = db.value("SELECT id FROM project WHERE name = 'atlas'")
        self.t = 100000.0
        db.set('mode', 'running')

    def job(self, n):
        w = self.db.add('work', project=self.p, title=f'job {n}', why='Words.', checks=['test', 'code'], minutes_limit=100, made_at=0, repairs='main')
        return self.db.row('SELECT * FROM work WHERE id = ?', w)

    def asks(self, w, after=0):
        """How long the question stays, in minutes, and what it says."""
        self.db.set('time', self.t + after)
        engine = Engine(self.db)
        engine.stuck(w, [{'id': 'x', 'cause': 'finding'}])
        q = self.db.row('SELECT * FROM question ORDER BY id DESC LIMIT 1')
        return round((q['default_at'] - q['asked_at']) / 60), q

    def follow(self, q):
        self.db.set('time', q['default_at'])
        Engine(self.db).settle(q, 'default', q['advice'])

    def test_twice_and_then_a_day(self):
        w = self.job(1)
        for k, minutes in enumerate((60, 60, 1440, 1440)):
            got, q = self.asks(w, k * 200000)
            self.assertEqual(got, minutes)
            self.assertIn('After an hour' if minutes == 60 else 'After a day', q['quiet'])
            self.follow(q)

    def test_a_merge_begins_anew(self):
        w = self.job(1)
        for k in range(2):
            self.follow(self.asks(w, k * 200000)[1])
        self.db.db.execute('DROP TRIGGER merge_checked')       # that it passed its checks does not matter here
        self.db.add('effect', key='merge:1:0', project=self.p, work=w['id'], kind='merge', data={}, state='done', made_at=self.t, ended_at=self.t + 390000)
        self.assertEqual(self.asks(w, 400000)[0], 60)

    def test_what_was_taken_back_does_not_count(self):
        w = self.job(1)
        for k in range(2):
            self.follow(self.asks(w, k * 200000)[1])
        engine = Engine(self.db)
        self.assertEqual(engine.report(self.t + 300000, {'kind': 'answer', 'question': 1, 'choice': 1}), 'taken')
        self.assertEqual(engine.report(self.t + 300001, {'kind': 'answer', 'question': 1, 'choice': 0}), 'known')
        self.assertEqual(self.asks(w, 400000)[0], 60)

    def test_the_setting(self):
        self.db.set('advice_minutes', 25)
        minutes, q = self.asks(self.job(1))
        self.assertEqual((minutes, 'After 25 minutes' in q['quiet']), (25, True))

    def test_what_is_final_never_answers_itself(self):
        q = Engine(self.db).ask('x', 'manager', self.p, 'Delete it?', '', [{'text': 'Yes', 'allows': True}, {'text': 'No'}], 1, 'It waits.', final=True, after=60)
        self.assertIsNone(self.db.value('SELECT default_at FROM question WHERE id = ?', q))


class Progress(unittest.TestCase):
    def test_a_question_asked_too_early_goes_away_and_the_job_goes_on(self):
        w = World(0, without=('progress',))
        w.at(9 * H, lambda: w.issue('atlas', 20, impossible=True, patience=7, pieces=[{'size': 8, 'fail': 0}, {'size': 50, 'fail': 0, 'first': 'code'}]))
        w.answer = lambda q: None                              # the person is asleep
        while not w.db.row("SELECT 1 FROM question WHERE kind = 'stuck' AND ended_at IS NULL"):
            self.assertLess(w.now, 2 * DAY)
            w.run(w.now + 1)
        builds = lambda: w.db.value("SELECT count(*) FROM session WHERE task = 'build'")
        before = builds()
        w.engine.without = frozenset()
        w.run(w.now + 4 * H)
        self.assertEqual([tuple(q) for q in w.db.all("SELECT kind, how FROM question")], [('stuck', 'withdrawn')])
        self.assertEqual((builds() - before, len(w.merged)), (1, 2))


class Overruled(unittest.TestCase):
    def test_only_the_inspector_hears_of_it_and_no_other_verdict_can_go(self):
        w, bad = play(number['An inspector asks for what the issue does not ask for'])
        self.assertEqual(bad, [])
        checks = [c for c in w.seen.values() if c['task'] == 'check' and c['work'] == 1]
        self.assertEqual([(c['about'], [(o['check'], o['head'] == c['head'], o['why']) for o in c['overruled']]) for c in checks if c['overruled']], [('code', [('code', True, 'The issue does not ask for it.')])])
        for v in w.db.all('SELECT * FROM verdict'):
            with self.assertRaises(sqlite3.IntegrityError):
                w.db.write('DELETE FROM verdict WHERE work = ? AND head = ? AND name = ?', v['work'], v['head'], v['name'])
        self.assertIn('Rune sent it back, but the manager overruled that: a.py:1: The issue does not ask for it', ' | '.join(Picture(w.db).past(w.db.row('SELECT * FROM work WHERE id = 1'))))

    def test_what_may_be_overruled(self):
        w, bad = play(number['A manager wants to overrule the security inspector'])
        told = [json.loads(e['data']) for c in w.seen.values() for e in c['events'] if e['kind'] == 'failed']
        self.assertEqual((bad, [t['may_be_overruled'] for t in told]), ([], [[]] * len(told)))
        w, bad = play(number['An inspector says the same again although it was overruled'])
        told = [json.loads(e['data']) for c in w.seen.values() for e in c['events'] if e['kind'] == 'failed']
        self.assertEqual((bad, [t['may_be_overruled'] for t in told]), ([], [['code'], ['code'], [], []]))


class Advice(unittest.TestCase):
    def test_it_is_shown_and_repaired_by_nobody(self):
        """The same job with and without advice from its inspector: the same turns, and only the person sees a difference."""
        plain, _ = play(number['An inspector asks for what the issue does not ask for'])
        check = World.do_check
        with mock.patch.object(World, 'do_check', lambda w, c: (lambda out: {**out, 'advice': [{'where': 'Empty list', 'text': 'A picture would be nice.'}]} if 'passed' in out else out)(check(w, c))):
            w, bad = play(number['An inspector asks for what the issue does not ask for'])
        turns = lambda w: [tuple(s) for s in w.db.all('SELECT task, about, ending FROM session ORDER BY id')]
        self.assertEqual((bad, turns(w)), ([], turns(plain)))
        self.assertFalse([e for c in w.seen.values() for e in c['events'] if e['kind'] == 'advice' or 'picture' in e['data']])
        shown = lambda w: ' | '.join(Picture(w.db).past(w.db.row('SELECT * FROM work WHERE id = 1')))
        self.assertIn('Rune passed it. Only advice, nobody repairs it: Empty list: A picture would be nice.', shown(w))
        self.assertNotIn('advice', shown(plain))


class Judged(unittest.TestCase):
    def found(self, w):
        return [json.loads(e['data']) for e in w.db.all("SELECT data FROM event WHERE kind = 'finding' ORDER BY id")]

    def play(self, **answers):
        """One job that is sent back once. `answers`: how the manager's answer is changed, by the number of its turn about a failure."""
        w, manage, turns = World(3), World.do_manage, []
        w.issue('atlas', 20, fail=0, first='code')
        def answer(w, c):
            out = manage(w, c)
            if any(e['kind'] == 'failed' for e in c['events']):
                turns.append(c)
                out = {**out, **answers.get(f'turn_{len(turns)}', {})}
            return out
        with mock.patch.object(World, 'do_manage', answer):
            w.run(DAY)
        return w, turns

    def test_each_finding_gets_one_word_and_what_is_certain(self):
        w, turns = self.play()
        f, = self.found(w)
        self.assertEqual((f['check'], f['where'], f['word'], f['changed'] in (0, 1), len(turns), len(w.merged)), ('code', 'a.py:1', 'right', True, 1, 1))
        w, _ = play(number['An inspector asks for what the issue does not ask for'])
        self.assertEqual({f['word'] for f in self.found(w)}, {'more than asked'})

    def test_an_answer_without_a_word_is_asked_for_again(self):
        w, turns = self.play(turn_1={'judged': []})
        self.assertEqual(([f['word'] for f in self.found(w)], len(turns), len(w.merged)), (['right'], 2, 1))
        self.assertEqual(w.db.value("SELECT count(*) FROM session WHERE task = 'manage' AND ending = 'failed'"), 1)
        self.assertEqual(w.db.value("SELECT count(*) FROM session WHERE task = 'build'"), 2)       # nobody built before the answer was whole

    def test_only_a_named_file_can_have_changed(self):
        db = Store()
        furnish(db)
        db.add('work', project=1, title='t', why='', checks=['test', 'code'], minutes_limit=1, made_at=0)
        for n, where in enumerate(('src/Menu.swift:12', 'Menu.swift', 'OtherMenu.swift:3', 'The list, after "Add"')):
            db.add('event', project=1, kind='finding', key=str(n), work=1, at=0, data={'head': 'h1', 'where': where})
        findings.changed(db, 1, 'h1', ['src/Menu.swift'])
        findings.changed(db, 1, 'h2', [])
        self.assertEqual([f.get('changed') for f in self.found(SimpleNamespace(db=db))], [1, 1, 0, None])

    def test_a_builder_that_gives_up_at_once_is_heard_before_the_next_one_starts(self):
        """The rule `each` covers it: not after two such turns, but after the first."""
        w, build, manage, order = World(3), World.do_build, World.do_manage, []
        w.issue('atlas', 20, fail=0)
        def quick(w, c):
            order.append('build')
            return {'failed': f'it changed nothing. The builder says: reason {order.count("build")}'} if order.count('build') < 3 else build(w, c)
        def hears(w, c):
            order.extend(json.loads(e['data'])['tries'][-1]['ended'][-8:] for e in c['events'] if e['kind'] == 'failed')
            return manage(w, c)
        with mock.patch.object(World, 'do_build', quick), mock.patch.object(World, 'do_manage', hears):
            w.run(DAY)
        self.assertEqual((order, len(w.merged)), (['build', 'reason 1', 'build', 'reason 2', 'build'], 1))

    def test_few_cases_say_nothing(self):
        w, _ = self.play()
        rune = w.db.row("SELECT a.* FROM agent a JOIN session s ON s.agent = a.id WHERE s.about = 'code' ORDER BY s.id")
        r = findings.rates(w.db)[rune['id']]
        self.assertEqual((r['back'], r['words']['right']), (1, 1))
        shown = lambda: [x['text'] for x in Picture(w.db).record(rune)]
        with mock.patch('forge.web.picture.rates', lambda db: {rune['id']: r}):
            self.assertEqual(shown()[1], '1 so far, too few to judge')
            r.update(checks=20, back=8, overruled=4, minutes=6.2, words={'right': 10, 'more than asked': 5, 'wrong': 3, 'unclear': 1}, named=14, changed=9, built=1)
            self.assertEqual((shown()[0][:3], shown()[1]), ('20,', '19 so far, too few to judge'))
            r['words']['unclear'], r['checks'] = 2, 19
            self.assertEqual(shown(), ['19 so far, too few to judge', 'Of 20: 10 right, 5 more than asked, 3 wrong, 2 unclear. The next commit changed the named file for 9 of 14. The Mac built 1 that it said would not build'])

    def rounds(self, second):
        """Two rounds of the simulator's inspector, each with another finding. `second`: what it says of the first one in its second look, once for each try."""
        db = Store()
        furnish(db)
        p = db.value("SELECT id FROM project WHERE name = 'pocket'")
        db.add('work', project=p, title='Pay', why='Words.', checks=['test', 'code', 'mac', 'simulator'], minutes_limit=100, made_at=0, head='h1', built_on='m0')
        engine, look = Engine(db), lambda n, head, **x: db.add('session', **{'agent': db.value("SELECT id FROM agent WHERE role = 'simulator'") or 1, 'about': 'simulator', 'fence': f's{n}', 'project': p, 'machine': 2, 'memory_mb': 64,
            'started_at': n * 10, 'progress_at': n * 10, 'deadline': 9e9, 'reason': '', 'task': 'check', 'work': 1, 'head': head, 'tip': 't', **x})
        found = lambda what: [{'where': f'Pay screen, {what}', 'problem': f'{what} is wrong.', 'happens_when': 'Always.', 'breaks': 'use'}]
        say = lambda n, what, earlier: engine.report(n * 10 + 5, {'kind': 'done', 'fence': f's{n}', 'result': {'passed': not what, 'findings': found(what) if what else [], 'earlier': earlier, 'advice': [], 'looked_at': ['all']}})
        look(1, 'h1')
        say(1, 'plural', [])
        db.write("UPDATE work SET head = 'h2'")
        for n, earlier in enumerate(second, 2):
            look(n, 'h2')
            say(n, 'scrolling', [{'finding': db.value("SELECT min(id) FROM event WHERE kind = 'finding'"), 'repaired': r} for r in earlier])
        return db, engine, look, say

    def test_the_manager_and_the_builder_read_the_last_round_apart(self):
        project, text = SimpleNamespace(repo='pocket', about='', test=''), lambda n: None
        for repaired, word in ((True, 'yes'), (False, 'no')):
            db, engine, *_ = self.rounds([[repaired]])
            w = db.row('SELECT * FROM work')
            state = engine.state({'work': 1, 'data': '{"cause": "finding"}'})
            more = briefs.facts(db, {'task': 'manage', 'project': 'pocket', 'events': [{'kind': 'failed', 'number': None, 'work': 1, 'data': json.dumps(state)}]}, project, text, None, None)['facts']['events'][0]['more']
            self.assertEqual(([f['finding'][:23] for f in more['findings']], [(f['commit'], f['finding'][:20], f['repaired']) for f in more['earlier_findings']]), (['Pay screen, scrolling: '], [('h1', 'Pay screen, plural: ', word)]))
            build = briefs.facts(db, {'task': 'build', 'project': 'pocket', 'work': 1, 'head': 'h2', 'tip': 't', 'reason': '', 'findings': engine.findings(w)}, project, text, lambda s: '', None)
            self.assertEqual(([f['commit'] for f in build['sent_back']], [(f['commit'], f['by'], f['repaired']) for f in build['earlier_findings']]), (['h2'], [('h1', 'simulator', word)]))
            anew = briefs.facts(db, {'task': 'build', 'project': 'pocket', 'work': 1, 'head': None, 'tip': 't', 'reason': '', 'findings': engine.findings(w)}, project, text, lambda s: '', None)
            self.assertEqual(([f['commit'] for f in anew['sent_back']], anew['earlier_findings']), (['h1', 'h2'], []))

    def test_an_inspector_says_of_each_whether_it_is_repaired(self):
        db, *_ = self.rounds([[], [True]])
        self.assertEqual([r[0] for r in db.all('SELECT ending FROM session ORDER BY id')], ['done', 'failed', 'done'])
        self.assertEqual([f.get('repaired') for f in self.found(SimpleNamespace(db=db))], [1, None])
        db, engine, look, say = self.rounds([[True]])
        old, new = [r[0] for r in db.all("SELECT id FROM event WHERE kind = 'finding' ORDER BY id")]
        db.write("UPDATE work SET head = 'h3'")
        look(3, 'h3')
        brief = briefs.facts(db, {'task': 'check', 'about': 'simulator', 'project': 'pocket', 'work': 1, 'head': 'h3', 'tip': 't', 'reason': '', 'fence': 's3', 'overruled': [], 'findings': engine.findings({'id': 1})},
                             SimpleNamespace(repo='pocket', about='', test=''), lambda n: None, lambda s: '', None)
        self.assertEqual(([f['finding'] for f in brief['to_check']], [(f['commit'], f['repaired']) for f in brief['earlier_findings']]), ([new], [('h1', 'yes')]))       # each is asked once
        say(3, None, [{'finding': new, 'repaired': False}])       # it cannot pass with one that is not repaired
        self.assertEqual(db.value("SELECT ending FROM session WHERE fence = 's3'"), 'failed')
        look(4, 'h3')
        say(4, None, [{'finding': new, 'repaired': True}])
        self.assertEqual(db.value("SELECT passed FROM verdict WHERE head = 'h3'"), 1)

    def test_an_inspector_starts_with_and_without_earlier_findings(self):
        """From the brief to an answer that the engine takes, with the invented model of the whole service: here a mistake shows in a second."""
        db, engine, look, _ = self.rounds([])
        answers = Model({'folder': '.'})
        for n, about, head, known in ((2, 'simulator', 'h2', 1), (3, 'code', 'h2', 0)):
            db.write('UPDATE work SET head = ?', head)
            look(n, head, about=about, agent=db.value('SELECT a.id FROM agent a JOIN allowed l ON l.agent = a.id WHERE a.role = ? AND l.project = (SELECT project FROM work)', about))
            c = {'task': 'check', 'about': about, 'project': 'pocket', 'work': 1, 'head': head, 'tip': 't', 'reason': '', 'fence': f's{n}', 'overruled': [], 'findings': engine.findings({'id': 1})}
            brief = briefs.facts(db, c, SimpleNamespace(repo='pocket', about='', test=''), lambda n: None, lambda s: '', None)
            self.assertEqual((len(brief['to_check']), len(brief['earlier_findings'])), (known, 1 - known))
            _, answer = answers.answer(c, brief)
            engine.report(n * 10 + 5, {'kind': 'done', 'fence': f's{n}', 'result': briefs.form(c, answer)})
            self.assertEqual(db.value('SELECT passed FROM verdict WHERE name = ? AND head = ?', about, head), 1)

    def test_what_does_not_count_is_not_asked_again(self):
        for word, asked in (('right', 1), ('unclear', 1), ('more than asked', 0), ('wrong', 0)):
            db, _, look, _ = self.rounds([])
            db.write("UPDATE event SET data = json_set(data, '$.word', ?) WHERE kind = 'finding'", word)
            self.assertEqual(len(findings.before(db, look(2, 'h2'))), asked)
        db, _, look, _ = self.rounds([])
        db.add('event', project=db.value('SELECT project FROM work'), kind='overruled', key='overruled:1:h1:simulator:1', work=1, at=9, data={})
        self.assertEqual(findings.before(db, look(2, 'h2')), [])

    def test_the_simulator_is_not_held_for_scripts(self):
        """Decided from the files of the commit. It becomes a check with the first commit that changes the app."""
        app, none = ['scripts/ship.sh', 'core/src/lib.rs'], ['scripts/ship.sh', 'tools/a.sh', 'README.md']
        for always, commits, wanted in ((False, [none], [False]), (False, [app], [True]), (False, [none, none, app], [False, False, True]), (False, [app, none], [True, True]), (True, [none], [True])):
            db = Store()
            furnish(db)
            p = db.value("SELECT id FROM project WHERE name = 'pocket'")
            if always:
                db.write("UPDATE project SET checks = json_insert(checks, '$[#]', 'simulator') WHERE id = ?", p)
            db.write("INSERT INTO issue VALUES (?, 1, 1, 1, 1, 'Issue', 'a')", p)
            boss = db.row('SELECT * FROM agent WHERE manages = ?', p)
            db.add('session', agent=boss['id'], about='', fence='m', project=p, machine=boss['machine'], memory_mb=64, started_at=0, progress_at=0, deadline=9e9, reason='', task='manage', tip='t')
            Engine(db).report(1, {'kind': 'done', 'fence': 'm', 'result': {'works': [{'title': 'x', 'why': 'y', 'issues': [1], 'checks': ['simulator']}]}})
            got = []
            for n, files in enumerate(commits):
                db.add('effect', key=f'publish:{n}', project=p, work=1, kind='publish', made_at=0, data={'session': 'x', 'base': 'b', 'with': []})
                Engine(db).report(n, {'kind': 'published', 'key': f'publish:{n}', 'ok': True, 'work': 1, 'head': f'h{n}', 'pull': 1, 'files': files})
                got.append('simulator' in json.loads(db.value('SELECT checks FROM work')))
            self.assertEqual((got, db.value("SELECT count(*) FROM history WHERE did LIKE 'Nobody looks at it in the simulator%'")), (wanted, int(not wanted[0])))

    def test_what_the_mac_built_after_all(self):
        w, _ = self.play()
        e = w.db.row("SELECT e.id, e.work, s.* FROM event e JOIN session s ON s.id = json_extract(e.data, '$.session') WHERE e.kind = 'finding'")
        built = lambda: findings.rates(w.db)[e['agent']]['built']
        w.db.write("UPDATE event SET data = json_set(data, '$.text', 'This does not compile.') WHERE kind = 'finding'")
        self.assertEqual(built(), 0)
        w.db.write("INSERT INTO public VALUES (?, ?, 'passed', '{\"mac\": \"\"}', ?) ON CONFLICT DO UPDATE SET state = 'passed', failed = excluded.failed", e['work'], e['head'], 1)
        self.assertEqual(built(), 1)


class Simulator(unittest.TestCase):
    def test_it_is_held_only_for_a_commit_that_an_inspector_will_look_at(self):
        db = Store()
        furnish(db)
        p = db.value("SELECT id FROM project WHERE name = 'pocket'")
        db.write("UPDATE project SET tip = 'm0', state = 'on' WHERE id = ?", p)
        w = db.add('work', project=p, title='job', why='Words.', checks=['test', 'code', 'mac', 'simulator'], minutes_limit=100, made_at=0, head='h1', built_on='m0')
        holds = lambda head='h1': awaits_simulator(db, 'pocket', head)
        self.assertTrue(holds())                               # though its other checks still run
        self.assertFalse(holds('h0'))
        db.write("UPDATE project SET tip = 'm1' WHERE id = ?", p)
        self.assertFalse(holds())                              # the main branch moved on
        db.write("UPDATE project SET tip = 'm0' WHERE id = ?", p), db.set('mode', 'running')
        inspector = db.row("SELECT id, model, coalesce(machine, (SELECT id FROM machine WHERE name = 'linux')) AS machine FROM agent WHERE role = 'simulator'")
        s = db.add('session', agent=inspector['id'], machine=inspector['machine'], memory_mb=1, model=inspector['model'], project=p, work=w, task='check', about='simulator', head='h1', tip='m0', reason='check', fence='s1', started_at=0, progress_at=0, deadline=9)
        db.write("UPDATE project SET tip = 'm1' WHERE id = ?", p)
        self.assertTrue(holds())                               # but an inspector is on the way
        db.write("UPDATE session SET ended_at = 1, ending = 'away', released_at = 1 WHERE id = ?", s)
        self.assertFalse(holds())
        db.write("UPDATE work SET head = 'h2', built_on = 'm1' WHERE id = ?", w)
        self.assertTrue(holds('h2'))                           # brought up to date
        self.assertFalse(holds())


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


class Stranger(unittest.TestCase):
    def test_the_scenario_shows_an_engine_that_forgets_who_changed_the_branch(self):
        """The simulated GitHub only compares commits, as the real one does. An engine that asks for the merge all the same is found."""
        def forgets(engine, fact, right=Engine.on_strange):
            said = right(engine, fact)
            engine.db.write('DELETE FROM question_work WHERE work = ?', fact['work'])
            engine.db.write('UPDATE work SET strange = NULL WHERE id = ?', fact['work'])
            return said
        i = number['A stranger adds a commit to a branch of Forge']
        self.assertEqual(play(i)[1], [])
        with mock.patch.object(Engine, 'on_strange', forgets):
            self.assertIn('asked to merge a branch that it knew somebody else had changed', ' '.join(play(i)[1]))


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
