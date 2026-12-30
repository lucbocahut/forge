"""What the Mac did, written down and counted: with GitHub's answers of invented builds."""
import contextlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest

from forge.engine import Store
from forge.github.wire import Away
from forge.github.writing import MAC, Writing
from forge.mac import built, check, minutes
from forge.service import backup
from forge.service.__main__ import Command

REPO, HEAD, NEXT = 'someone/thing', 'a' * 40, 'b' * 40
DAY = minutes.day_of('2026-12-30')[1]


def at(minute):
    return None if minute is None else minutes.time.strftime('%Y-%m-%dT%H:%M:%SZ', minutes.time.gmtime(DAY + 60 * minute))


def job(*steps, picked=2, ended=None, result='success', name='mac', **more):
    """`steps`: (name, from, to[, result]) in minutes."""
    over = ended is not None
    return dict(id=9, name=name, status='completed' if over else 'in_progress', conclusion=result if over else None, created_at=at(0), started_at=at(picked), completed_at=at(ended), runner_id=17, labels=['forge-mac'],
                steps=[dict(name=s[0], started_at=at(s[1]), completed_at=at(s[2]), conclusion=s[3] if len(s) > 3 else 'success' if s[2] is not None else None) for s in steps], **more)


def run(number=1, attempt=1, head=HEAD, asked=0, status='completed', result='success', branch='forge/work-1'):
    return dict(id=100 + number, run_number=number, run_attempt=attempt, head_sha=head, head_branch=branch, path=MAC, event='pull_request', status=status, conclusion=result if status == 'completed' else None,
                created_at=at(asked), run_started_at=at(asked), repository=dict(full_name=REPO), head_repository=dict(full_name=REPO), html_url='https://github.com/someone/thing/actions/runs/1')


FULL = ('Set up job', 2, 2.1), ('Set up runner', 2.1, 5), ('Wait for others', 5, 12), ('Make a simulator', 12, 13), ('Build and test', 13, 23), ('Let Forge look', 23, 40), ('Remove the simulator', 40, 41)


class GitHub:
    """Counts what it is asked."""
    name = REPO
    builds, jobs = Writing.builds, Writing.jobs

    def __init__(self):
        self.runs, self.of, self.asked, self.away = [], {}, [], False

    def api(self, method, path):
        self.asked.append(path.split('?')[0])
        if self.away:
            raise Away('no')
        if '/jobs' in path:
            _, _, _, run_, _, attempt, _ = path.split('?')[0].split('/')
            return dict(jobs=self.of[int(run_), int(attempt)])
        return dict(workflow_runs=self.runs)


class Case(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.built = self.open()
        self.db = Store(str(self.root / 'engine.sqlite'))
        self.addCleanup(self.db.db.close)
        self.db.add('project', name=REPO, rank=1, state='on', tip='m0', ship='merge', checks=['test', 'mac'])
        self.db.add('work', project=1, title='one', why='Words.', checks=['test', 'mac'], minutes_limit=100, made_at=0, head=HEAD, built_on='m0')

    def open(self):
        b = built.Built(self.root / built.FILE, REPO)
        self.addCleanup(b.close)
        return b

    def rows(self):
        return self.built.db.execute('SELECT * FROM build ORDER BY number, attempt').fetchall()

    def count(self, begin=DAY, end=DAY + 86400):
        return minutes.count(self.built.db, self.db.db, begin, end).get(REPO)

    def spent(self, **more):
        found = self.count(**more)
        return {k: round(v / 60, 2) for k, v in {**found['waits'], **found['parts']}.items()}

    def use(self):
        return [x['use'] for x in self.count()['builds']]


class Parts(Case):
    def test_every_part_is_known_and_they_add_up(self):
        self.built.saw(run(), 1, [job(*FULL, ended=41.5)])
        self.built.phone(DAY + 24 * 60, REPO, (1, 1), 'ready')
        self.built.phone(DAY + 27 * 60, REPO, (1, 1), 'taken')
        self.built.phone(DAY + 38 * 60, REPO, (1, 1), 'left_at')
        self.assertEqual(self.spent(), {minutes.QUEUE: 2, minutes.FOR_LOCK: 2.9, minutes.FOR_OTHERS: 7, minutes.READY: 1.1, minutes.BUILD: 10, minutes.ALONE: 6, minutes.SEEN: 11, minutes.CLEAR: 1, minutes.BETWEEN: .5})
        self.assertEqual(sum(self.spent().values()), 41.5)
        said = '\n'.join(minutes.words('x', {REPO: self.count()}))
        self.assertIn('29.6 minutes, 1 builds, 1 of them with all their times', said)
        self.assertIn('build 1 waited 7 minutes for other accounts', said)

    def test_what_nobody_said_is_not_known_and_never_nothing(self):
        self.built.saw(run(), 1, [job(('Set up job', 2, 3), ('Make a simulator', 3, None, 'success'), ('Build and test', 6, 9), ended=10)])
        self.assertEqual(self.spent(), {minutes.QUEUE: 2, minutes.READY: 1, minutes.UNKNOWN: 3, minutes.BUILD: 3, minutes.BETWEEN: 1})
        self.assertEqual(self.count()['complete'], 0)
        self.assertIsNone(json.loads(self.rows()[0]['steps'])[1]['ended'])

    def test_no_steps_no_phone_no_time_of_asking(self):
        self.built.saw({**run(), 'created_at': None, 'run_started_at': None}, 1, [{**job(ended=10), 'created_at': None}])
        self.assertEqual(self.spent(), {minutes.UNKNOWN: 8})
        self.assertIsNone(self.rows()[0]['asked'])
        self.built.saw(run(2), 1, [job(('Build and test', 2, 3), ('Let Forge look', 3, 9), ended=9)])
        self.assertEqual(self.spent()[minutes.HELD], 6)        # nobody said when an inspector came
        self.built.phone(DAY + 5 * 60, REPO, (2, 1), 'taken')  # and then Forge was killed
        self.assertEqual((self.spent()[minutes.ALONE], self.spent()[minutes.HELD]), (2, 4))

    def test_a_build_over_midnight_counts_on_both_days(self):
        self.built.saw(run(), 1, [job(('Build and test', 1430, 1450), picked=1430, ended=1450)])
        self.assertEqual((self.spent()[minutes.BUILD], self.spent(begin=DAY + 86400, end=DAY + 2 * 86400)[minutes.BUILD]), (10, 10))

    def test_steps_that_overlap_are_not_counted_twice(self):
        self.built.saw(run(), 1, [job(('Make a simulator', 2, 6), ('Build and test', 5, 9), ended=8)])
        self.assertEqual(sum(self.spent().values()), 8)


class Use(Case):
    def passed(self, name, passed, head=HEAD):
        a = self.db.add('agent', name=name, role=name, machine=self.db.value('SELECT id FROM machine') or self.db.add('machine', name='m', size_mb=9, processors=1), memory_mb=1, model=None)
        self.db.add('allowed', project=1, agent=a), self.db.set('mode', 'running')
        s = self.db.add('session', fence=name, task='check', about=name, project=1, work=1, head=head, agent=a, model=None, machine=1, reason='x', memory_mb=1, started_at=0, progress_at=0, deadline=9)
        self.db.add('verdict', work=1, head=head, name=name, passed=passed, session=s, finding='')
        self.db.write("UPDATE session SET ended_at = 1, ending = 'done' WHERE id = ?", s)

    def merge(self, head):
        self.db.write('DROP TRIGGER merge_checked')            # the way to there is not what is tested here
        self.db.add('effect', key='merge', project=1, work=1, kind='merge', data={'head': head, 'tip': 'm0'}, state='done', made_at=1, ended_at=2)

    def test_what_became_of_each(self):
        """Stopped in the queue, stopped at work, failed by the Mac, passed and merged."""
        self.db.write('UPDATE work SET head = ?', NEXT)
        self.built.saw(run(1, result='cancelled'), 1, [{**job(picked=0, ended=4, result='cancelled'), 'runner_id': 0}])
        self.built.saw(run(2, result='cancelled'), 1, [job(('Build and test', 2, 7, 'cancelled'), ended=7, result='cancelled')])
        self.built.saw(run(3, head=NEXT, result='failure'), 1, [job(('Build and test', 2, 5, 'failure'), ended=5, result='failure')])
        self.built.saw(run(4, head=NEXT), 1, [job(('Build and test', 2, 8), ended=8)])
        self.assertEqual(self.use()[3], (minutes.OPEN, 'passed, and its work goes on'))
        self.merge(NEXT)
        self.assertEqual(self.use(), [(minutes.WASTED, 'stopped before a Mac took it'), (minutes.WASTED, 'stopped: a newer commit took its place'),
                                      (minutes.WASTED, 'failed by the Mac, and was built again'), (minutes.USED, 'merged')])
        self.assertEqual(self.count()['builds'][0]['took'], {minutes.QUEUE: 240})          # it waited, and held nothing
        self.assertIsNone(self.rows()[0]['picked'])

    def test_a_failure_that_went_back(self):
        self.built.saw(run(result='failure'), 1, [job(('Build and test', 2, 5, 'failure'), ended=5, result='failure')])
        self.assertEqual(self.use()[0][0], minutes.OPEN)
        self.passed('mac', 0)
        self.assertEqual(self.use(), [(minutes.USED, 'its failure went back to the builder')])

    def test_not_forges_own_work_and_what_was_not_needed(self):
        self.built.saw(run(1, branch='my-branch'), 1, [job(('Build and test', 2, 5), ended=5)])
        self.built.saw(run(2, branch='forge/workshop'), 1, [job(('Work', 2, 30), ended=30, name='workshop'), dict(name='mac', status='completed', conclusion='skipped')])
        self.built.saw(run(3), 1, [job((check.ASK, 2, 2.2), ('Build and test', 2.2, 2.2, 'skipped'), ended=2.5)])
        self.assertEqual([u[0] for u in self.use()], [minutes.OPEN, minutes.USED, minutes.WASTED])


class Reading(Case):
    def setUp(self):
        super().setUp()
        self.hub = GitHub()

    def sweep(self, minute):
        self.built.sweep(DAY + 60 * minute, self.hub)

    def lists(self):
        return [p for p in self.hub.asked if p == '/actions/runs']

    def test_the_end_is_read_after_an_early_answer_and_only_once(self):
        self.built.saw(run(status='in_progress'), 1, [job(*FULL[:5], ('Let Forge look', 23, None), ended=None)])
        self.hub.runs = [run(status='in_progress')]
        for m in range(24, 44):
            self.sweep(m)
        self.assertEqual((self.hub.asked, self.count()['builds'], len(self.count()['open'])), (['/actions/runs'] * 2, [], 1))
        self.hub.runs, self.hub.of[101, 1] = [run()], [job(*FULL, ended=41)]
        for m in range(44, 400):
            self.sweep(m)
            if m == 100:
                self.built = self.open()                       # Forge starts again
        self.assertEqual([p for p in self.hub.asked if 'jobs' in p], ['/actions/runs/101/attempts/1/jobs'])
        self.assertLess(len(self.lists()), 12)                 # once an hour when nothing is open
        self.assertEqual((len(self.rows()), self.rows()[0]['final']), (1, 1))

    def test_builds_that_nobody_looked_at(self):
        """A person's, one that was replaced, and the first attempt of one that was started again."""
        self.hub.runs = [run(3, status='queued', head=NEXT), run(2, attempt=2), run(1, result='cancelled', branch='mine')]
        self.hub.of = {(101, 1): [job(('Build and test', 2, 3, 'cancelled'), ended=3, result='cancelled')], (102, 1): [job(('Build and test', 4, 5), picked=4, ended=5)], (102, 2): [job(('Build and test', 6, 9), picked=6, ended=9)]}
        self.sweep(10), self.sweep(11), self.sweep(21)
        self.assertEqual([(r['number'], r['attempt'], r['name'], r['final']) for r in self.rows()], [(1, 1, 'mac', 1), (2, 1, 'mac', 1), (2, 2, 'mac', 1), (3, 1, '', 0)])
        self.assertEqual(self.spent()[minutes.BUILD], 5)
        self.assertEqual(sum('jobs' in p for p in self.hub.asked), 3)
        self.hub.of[103, 1] = [job(('Build and test', 30, 40), picked=30, ended=40)]
        self.hub.runs[0] = run(3, head=NEXT)
        self.sweep(50)
        self.assertEqual([(r['name'], r['asked'] - DAY) for r in self.rows()][-1], ('mac', 0))
        self.assertEqual(len(self.rows()), 4)

    def test_many_ended_at_once(self):
        self.hub.runs = [run(n) for n in range(1, 26)]
        self.hub.of = {(100 + n, 1): [job(('Build and test', 2, 3), ended=3)] for n in range(1, 26)}
        for m, known in ((60, 10), (71, 20), (82, 25)):
            self.sweep(m)
            self.assertEqual(self.built.db.execute('SELECT count(*) FROM build WHERE final').fetchone()[0], known)
        self.assertEqual(self.built.next, DAY + 82 * 60 + built.IDLE)

    def test_one_that_waited_runs_now(self):
        for status, said in (('queued', '1 waits'), ('in_progress', '1 runs')):
            self.hub.runs, self.built.next = [run(status=status)], 0
            self.sweep(5)
            self.assertIn(said, '\n'.join(minutes.words('x', {REPO: self.count()})))

    def test_late_and_old_answers_change_nothing_that_is_known(self):
        self.built.saw(run(), 1, [job(*FULL, ended=41)])
        before = [tuple(r) for r in self.rows()]
        self.built.saw(run(), 1, [job(*FULL, ended=41)])
        self.built.saw(run(status='in_progress'), 1, [job(*FULL[:3], ended=None)])
        self.assertEqual([tuple(r) for r in self.rows()], before)
        self.built.saw(run(2, status='in_progress'), 1, [job(*FULL[:3], ended=None)])
        self.built.saw(run(2, status='in_progress'), 1, [])
        self.assertEqual((self.rows()[1]['picked'], len(json.loads(self.rows()[1]['steps']))), (DAY + 120, 3))

    def test_github_threw_it_away(self):
        self.built.saw(run(1, status='in_progress'), 1, [job(*FULL[:5], ended=None)])
        self.built.saw(run(2), 1, [job(*FULL, ended=41)])
        for m in range(0, 5 * 1440, 60):
            self.sweep(m)
        self.assertEqual([(r['ended'], r['final']) for r in self.rows()], [(None, 0), (DAY + 41 * 60, 1)])
        self.assertIn('not counted, because their end is not known: 1 (1 runs)', '\n'.join(minutes.words('x', {REPO: self.count()})))
        self.assertEqual(self.built.next, DAY + 60 * (5 * 1440 - 60) + built.IDLE)

    def test_an_answer_that_stays_incomplete_is_not_asked_for_for_ever(self):
        self.hub.runs, self.hub.of[101, 1] = [run()], [job(('Build and test', 2, None), ended=9)]
        for m in range(0, 600, 5):
            self.sweep(m)
        self.assertEqual(sum('jobs' in p for p in self.hub.asked), built.TRIES)

    def test_github_away_is_asked_again_later(self):
        self.hub.away = True
        self.sweep(0), self.sweep(1)
        self.assertEqual(len(self.hub.asked), 1)

    def test_the_check_asks_no_more_than_before_and_needs_no_file(self):
        """The builds of a commit that are over are not read again and again."""
        hub = self.hub
        hub.runs = [run(2, status='in_progress'), run(1)]
        hub.of = {(101, 1): [{**job((check.ASK, 1, 2), ('Build and test', 2, 2, 'skipped'), ended=3), 'run_id': 101, 'run_attempt': 1, 'head_sha': HEAD}],
                  (102, 1): [{**job(('Build and test', 4, None), picked=4), 'run_id': 102, 'run_attempt': 1, 'head_sha': HEAD}]}
        api = hub.api
        hub.api = lambda method, path: hub.asked.append(path) or dict(sha='w') if 'contents' in path else api(method, path)
        hub.asked_again, hub.saw_build = lambda head: None, lambda *_: None
        look = lambda: check.look(hub, DAY + 600, HEAD, 'base', DAY, 17)
        plain = look()
        before = len(hub.asked)
        hub.built = self.built
        self.assertEqual(look(), plain)
        hub.asked.clear()
        self.assertEqual(look(), plain)
        self.assertEqual(len(hub.asked), before - 1)
        self.assertEqual((plain['builds'], len(self.rows())), (1, 2))
        self.built.db.execute('DROP TABLE build')
        with self.assertLogs('forge', 'WARNING'):
            self.assertEqual(look(), plain)                    # the check goes on without the file


class Told(Case):
    def test_one_command_and_a_backup(self):
        self.built.saw(run(), 1, [job(*FULL, ended=41)])
        command = object.__new__(Command)
        command.settings, command.store = SimpleNamespace(root=self.root), self.root / 'engine.sqlite'
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            command.mac(SimpleNamespace(day='2026-12-30', builds=True))
        self.assertIn('someone/thing: 29.1 minutes, 1 builds', said.getvalue())
        self.assertIn('1.1 aaaaaaaaa work 1: asked 00:00, began 00:02, ended 00:41, success, 29.1 minutes', said.getvalue())
        with self.assertRaises(SystemExit):
            command.mac(SimpleNamespace(day='yesterday', builds=False))
        (self.root / 'agents').mkdir(), (self.root / 'forge.toml').write_text('')
        settings = SimpleNamespace(root=self.root, agents=self.root / 'agents')
        kept = backup.make(settings, self.root / 'forge.toml', self.root / 'backups')
        self.built.saw(run(2), 1, [job(*FULL, ended=41)])
        backup.back(settings, kept)
        with contextlib.closing(sqlite3.connect(self.root / built.FILE)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM build').fetchone()[0], 1)


if __name__ == '__main__':
    unittest.main()
