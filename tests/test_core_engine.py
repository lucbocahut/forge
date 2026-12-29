"""The loop, with recovery faked at its seam: `self.next` says what comes next."""
from contextlib import ExitStack
import logging
import unittest
from unittest import mock

from forge.core.github_effects import Paused
from forge.factory.github import GitHubUnavailable
from forge.factory.runner import ContainerRunner, RunnerCapacity, RunnerError
from forge.mirror import git_store
from forge.mirror.git_store import MirrorError
from forge.core import board, observe, recovery, status, types as t, work as works
from forge.core.forms import RISK_AREAS
from forge.core.people import Actor
from forge.factory import config as factory_config
from forge.core.containers import authority_in
from tests.core_fixture import NAME, REPO, CoreCase

ASK = t.Question('want', 'About this.', 'Which one?', (t.Answer('a', 'One', 'Then.', 'resume'), t.Answer('b', 'Drop', 'Gone.', 'drop')), 'It waits.')


class EngineCase(CoreCase):
    def setUp(self):
        super().setUp()
        self.engine.set_mode('running')

    def tick(self, times=1):
        for _ in range(times):
            self.engine.tick()
            self.now += 31
        self.assertEqual(self.engine.errors, {})

    def upto_published(self):
        """From the label to a published pull request, by the engine alone."""
        self.hub.issue_row(1)
        self.next = lambda work, runs, *_: t.RunNext('builder') if not runs else t.WaitNext('')
        self.tick()
        self.finish_build(self.last())
        self.tick(6)
        self.assertEqual(self.work().state, 'checking')
        self.next = t.WaitNext('')


class LoopTests(EngineCase):
    def test_from_the_label_to_the_merge(self):
        self.upto_published()
        self.ran()
        for name in ('reviewer', 'security'):
            self.next = t.RunNext(name, avoid_provider='codex')
            self.tick()
            self.assertEqual((self.last().template, self.last().provider), (name, 'claude'))
            payload = dict(verdict='pass', findings=[])
            if name == 'security':
                payload.update(risks=dict.fromkeys(RISK_AREAS, False), concern=None)
            self.finish(self.last(), self.templates[name].returns, payload)
            self.next = t.WaitNext('')
            self.tick()
        self.assertEqual({c.name: c.verdict for c in self.snapshot().checks}, dict(tests='pass', review='pass', security='pass'))
        self.next = t.MergeNext()
        self.tick()
        self.assertEqual(self.work().outcome, 'merged')
        self.assertEqual(len(self.hub.comments), 1)
        self.assertTrue(self.hub.comments[0]['body'].startswith('**Merged**'))
        self.tick(2)  # The label is still there. It does not start the same work again.
        self.assertEqual(len(self.snapshot().works), 1)

    def test_it_starts_nothing_before_it_is_told_to(self):
        self.sql('DELETE FROM runtime_controls')
        self.hub.issue_row(1)
        self.next = t.RunNext('builder')
        self.tick()
        self.assertEqual((self.engine.mode(), self.snapshot().runs), ('paused', ()))

    def test_a_drain_lets_workers_finish_and_starts_nothing(self):
        self.hub.issue_row(1)
        self.next = t.RunNext('builder')
        self.tick()
        self.engine.set_mode('draining')
        self.assertFalse(self.engine.drained())
        self.finish_build(self.last())
        self.tick(3)
        self.assertEqual((len(self.snapshot().runs), self.work().state, self.hub.pull), (1, 'building', None))
        self.assertTrue(self.engine.drained())
        self.engine.set_mode('running')
        self.next = t.WaitNext('')
        self.tick(6)
        self.assertEqual(self.work().state, 'checking')

    def test_stop_ends_the_loop_and_a_new_start_finds_the_worker(self):
        self.hub.issue_row(1)
        self.next = t.RunNext('builder')
        self.tick()
        self.engine.stop()
        self.engine.run()  # Returns at once.
        self.restart()
        self.next = t.WaitNext('')
        self.finish_build(self.last())
        self.tick()
        self.assertEqual(self.last().ending, 'done')

    def test_one_broken_work_does_not_hold_up_the_others(self):
        self.hub.issue_row(1)
        self.hub.issue_row(2, title='Other')
        self.tick()
        bad = self.work().id

        def after(work, *_):
            if work.id == bad:
                raise KeyError('broken')
            return t.AskNext(ASK)
        self.next = after
        for _ in range(3):
            self.engine.tick()
        states = {w.id: (w.state, w.problem_key) for w in self.snapshot().works}
        self.assertEqual(states.pop(bad), ('planned', 'engine:KeyError'))
        self.assertEqual(list(states.values()), [('waiting', None)])

    def test_a_new_version_asks_again_about_old_problems(self):
        key = self.approve()
        for name, stays in (('missing:x', False), ('foreign-merge:' + key, True), ('asks:builder', True), ('repeats:builder', True),
                            ('undescribed-risk:' + key, True)):
            self.do(works.set_problem, key, version=self.work().version, key=name, text='Broken.')
            self.engine.generation += 'new'
            self.engine.renew()
            self.assertEqual(self.work().problem_key == name, stays)

    def test_an_unclear_docker_changes_nothing(self):
        """Behavior 4, seen from the loop."""
        self.hub.issue_row(1)
        self.next = t.RunNext('builder')
        self.tick()
        self.docker.broken = True
        self.tick(3)
        self.assertEqual((self.last().state, len(self.snapshot().runs)), ('running', 1))


class ReviewTests(EngineCase):
    """What the review of the loop found."""

    def test_no_text_of_an_exception_reaches_the_log(self):
        self.hub.issue_row(1)
        self.tick()
        for error in (GitHubUnavailable('Authorization: SECRET'), RunnerError('SECRET'), ValueError('SECRET')):
            def fail(*_, error=error):
                raise error from KeyError('SECRET')
            self.next = fail
            with self.assertLogs('forge.core', logging.DEBUG) as logs:
                self.engine.tick()
            self.assertIn(type(error).__name__, '\n'.join(logs.output))
            self.assertNotIn('SECRET', '\n'.join(logs.output))
            self.assertFalse(any(record.exc_info for record in logs.records))

    def test_a_publication_claim_is_logged_by_its_code(self):
        self.approve()
        run = self.begin()
        self.containers.step(run.id)
        self.finish_build(run)
        self.containers.step(run.id)
        claim = dict(code='publication_refused', message='SECRET')
        with mock.patch.object(self.effects, 'publish', lambda *a: claim), self.assertLogs('forge.core', logging.DEBUG) as logs:
            self.engine.tick()
        self.assertIn('publication_refused', '\n'.join(logs.output))
        self.assertNotIn('SECRET', '\n'.join(logs.output))

    def test_one_unreadable_issue_holds_only_its_own_work(self):
        self.hub.issue_row(1)
        self.hub.issue_row(2, title='Other')
        self.tick()
        self.assertEqual(len(self.snapshot().works), 2)

        def unreadable(method, path):
            if path == '/issues/1':
                raise GitHubUnavailable('no')
        self.hub.on_call = unreadable
        self.next = t.AskNext(ASK)
        self.engine.tick()
        self.assertEqual({w.issues[0].number: w.state for w in self.snapshot().works}, {1: 'planned', 2: 'waiting'})

    def test_a_failure_that_cannot_be_saved_never_ends_the_loop(self):
        self.hub.issue_row(1)
        self.tick()

        def fail(*_):
            raise ValueError
        self.next, seen = fail, []

        def broken(*_, **__):
            seen.append(1)
            raise OSError('disk')
        with mock.patch.object(works, 'set_problem', broken):
            for _ in range(4):
                self.engine.tick()
        self.assertTrue(seen)

        def tick():
            seen.append(2)
            if seen.count(2) == 3:
                self.engine.stop()
            raise OSError('disk')
        self.engine.tick = tick
        self.engine.run(seconds=0)
        self.assertEqual(seen.count(2), 3)

    def test_a_wait_is_measured_across_restarts(self):
        self.room = False
        self.hub.issue_row(1)
        self.next = lambda work, *_: t.WaitNext('') if work.problem else t.RunNext('builder')
        self.tick()
        for _ in range(3):
            self.now += 610
            self.restart()
            self.engine.tick()
        self.assertEqual(self.work().problem, 'This computer has no room for another worker.')

    def test_a_provider_that_rests_too_long_is_seen(self):
        self.hub.issue_row(1)
        self.next = lambda work, *_: t.WaitNext('problem' if work.problem else 'provider')
        self.sql("INSERT INTO provider_cooldowns SELECT 'a'||value,value,'provider_error',?,1,NULL FROM json_each('[\"codex\",\"claude\"]')", 1e12)
        self.tick()
        self.assertIsNone(self.work().problem)
        self.now += 1800
        self.tick()
        self.assertIn('resting', self.work().problem)

    def test_work_that_a_provider_stopped_goes_on_once_the_provider_works(self):
        self.hub.issue_row(1)
        self.next = t.ProblemNext('provider:claude', 'The connection to an AI provider keeps failing.')
        fails = "INSERT OR REPLACE INTO provider_cooldowns VALUES('a','claude','provider_error',?,?,NULL)"
        self.sql(fails, self.now + 300, self.now)
        self.tick()
        self.next = t.WaitNext('')
        self.now += 600
        self.tick()
        self.assertEqual(self.work().problem_key, 'provider:claude')
        self.sql("DELETE FROM provider_cooldowns")  # What a Run that worked does, and a new sign-in.
        self.tick()
        self.assertIsNone(self.work().problem)
        self.next = t.ProblemNext('provider:claude', 'The connection to an AI provider keeps failing.')
        self.sql(fails, self.now + 300, self.now)
        self.tick()
        self.next = t.WaitNext('')
        self.now += 3601  # Nothing else ran, so nothing could show that it works.
        self.tick()
        self.assertIsNone(self.work().problem)

    def test_a_pause_that_comes_late_still_starts_nothing(self):
        self.hub.issue_row(1)
        self.next = t.RunNext('builder')
        real = self.engine.free_slots

        def pause():
            self.engine.set_mode('draining')
            return real()
        with mock.patch.object(self.engine, 'free_slots', pause):
            self.tick()
        self.assertEqual(self.snapshot().runs, ())

    def test_a_stop_between_reservation_and_launch_starts_nothing(self):
        for how in (lambda: self.engine.set_mode('draining'), lambda: self.engine.stop()):
            with self.subTest(how):
                if not self.snapshot().works:
                    self.approve()
                run = self.begin()
                how()
                self.containers.step(run.id)
                self.assertEqual((self.last().state, self.docker.workers()), ('starting', {}))
                self.engine.set_mode('running')
                self.restart()
                self.containers.step(run.id, stop='The test goes on.')

    def test_a_drain_ends_a_run_that_never_started(self):
        self.approve()
        self.begin()
        self.engine.set_mode('draining')
        self.next = t.WaitNext('')
        self.tick()
        self.assertEqual((self.last().ending, self.docker.workers()), ('failed', {}))
        self.assertTrue(self.engine.drained())

    def test_a_drain_makes_nothing_new_for_github_and_waits_for_what_is_begun(self):
        self.approve()
        self.next = t.WaitNext('')
        self.hub.refuse['comments'] = 500
        self.tick()  # The comment is wanted, and could not be sent.
        self.engine.set_mode('draining')
        self.assertFalse(self.engine.drained())
        del self.hub.refuse['comments']
        self.now += 1000
        self.tick()
        self.assertEqual(len(self.hub.comments), 1)
        self.assertTrue(self.engine.drained())
        before = self.sql('SELECT count(*) FROM effects')
        self.do(works.set_problem, self.work().id, version=self.work().version, key='new', text='Something is wrong.')
        self.tick(2)
        self.assertEqual(self.sql('SELECT count(*) FROM effects'), before)
        self.assertTrue(self.engine.drained())
        self.engine.set_mode('running')
        self.tick()
        self.assertIn('Something is wrong.', self.hub.comments[0]['body'])

    def test_a_drain_does_not_wait_for_what_is_never_sent(self):
        self.approve()
        self.next = t.WaitNext('')
        self.hub.refuse['comments'] = 500
        self.tick()
        self.engine.set_mode('draining')
        self.assertFalse(self.engine.drained())
        self.switch(0)
        self.assertFalse(self.engine.drained())  # It may still have arrived.
        self.now += 700
        self.tick()
        self.assertTrue(self.engine.drained())

    def switch(self, on):
        self.sql('UPDATE repositories SET enabled=?', on)

    def test_what_was_sent_is_read_back_where_forge_was_switched_off(self):
        """GitHub did it and the answer was lost. Behaviors 18 to 22 and 26, without sending anything."""
        for lost, kind in (('comment', 'comment'), ('check', 'check'), ('merge', 'merge')):
            with self.subTest(lost):
                self.setUp()
                self.upto_published()
                self.judged_checks()
                self.ran()
                if lost == 'comment':
                    self.hub.comments.clear()
                    self.sql('DROP TRIGGER comment_stays')
                    self.sql("UPDATE comments SET remote_id=NULL,body='old'")
                    self.now += 400
                self.hub.lose.add(lost)
                real = self.hub.pr
                if lost == 'merge':
                    self.next = t.MergeNext()
                    def pr(item, number):  # Nor can it be read right after.
                        if self.hub.count('/merge'):
                            raise GitHubUnavailable('no')
                        return real(item, number)
                    self.hub.pr = pr
                self.engine.tick()
                self.hub.pr = real
                self.assertEqual(self.hub.lose, set())
                state = "SELECT count(*) FROM effects WHERE status IN ('sent','uncertain')"
                self.assertEqual(self.sql(state), [(1,)])
                self.switch(0)
                self.engine.set_mode('draining')
                self.assertFalse(self.engine.drained())
                sent = len(self.hub.writes)
                self.now += 31
                self.tick(2)
                self.assertEqual((self.sql(state), self.engine.drained(), len(self.hub.writes)), ([(0,)], True, sent))
                self.assertEqual(self.sql('SELECT status FROM effects WHERE kind=? AND attempts>0 ORDER BY rowid DESC LIMIT 1', kind), [('confirmed',)])
                self.assertEqual(self.work().outcome, 'merged' if lost == 'merge' else None)

    def test_what_never_arrived_is_given_up_after_ten_minutes_and_sent_again_when_forge_is_back(self):
        self.upto_published()
        self.judged_checks()
        self.hub.refuse.update({'comments': 500, 'check-runs': 500})
        self.sql("UPDATE comments SET body='old'")
        self.engine.tick()
        self.engine.tick()
        self.now += 1000
        self.tick(2)
        checks, comment = len(self.hub.checks), self.hub.comments[0]['body']
        self.switch(0)
        self.engine.set_mode('draining')
        self.now += 700
        sent = len(self.hub.writes)
        self.tick()
        self.assertEqual((self.engine.drained(), len(self.hub.writes)), (True, sent))
        self.hub.refuse.clear()
        self.switch(1)
        self.engine.set_mode('running')
        self.tick(3)
        self.assertEqual(checks, 0)
        self.assertLessEqual({'forge/review', 'forge/audit'}, {c['name'] for c in self.hub.checks})
        self.assertNotEqual(self.hub.comments[0]['body'], comment)

    def test_a_publication_that_may_not_go_on_is_read_back_and_never_sent(self):
        def problem():
            self.do(works.set_problem, self.work().id, version=self.work().version, key='new', text='Something is wrong.')

        def edit():
            self.hub.issue_rows[1]['body'] = 'Something else.'
        for lost in ('tree', 'ref', 'pull', 'commit'):
            for stop in (lambda: self.switch(0), problem, edit):
                with self.subTest(lost=lost, stop=stop):
                    self.setUp()
                    self.hub.issue_row(1)
                    self.next = lambda work, runs, *_: t.RunNext('builder') if not runs else t.WaitNext('')
                    self.tick()
                    self.finish_build(self.last())
                    self.hub.lose.add(lost)
                    for _ in range(9):
                        if not self.hub.lose:
                            break
                        self.tick()
                    self.assertEqual((self.hub.lose, self.work().state), (set(), 'building'))
                    stop()
                    self.engine.set_mode('draining')
                    self.assertFalse(self.engine.drained())
                    sent = [w for w in self.hub.writes if 'comments' not in w[1]]
                    self.tick()
                    self.now += 700
                    self.tick(3)
                    self.assertTrue(self.engine.drained())
                    self.assertEqual([w for w in self.hub.writes if 'comments' not in w[1]], sent)
                    steps = dict(self.sql('SELECT CASE WHEN key LIKE \'tree:%\' THEN \'tree\' WHEN key=\'pr\' THEN \'pull\' ELSE key END,'
                                          'status FROM publication_steps'))
                    self.assertEqual(steps[lost], 'sending' if lost == 'commit' else 'confirmed')
                    if lost == 'commit':  # No branch names it, so nobody can say. It is never sent again.
                        continue
                    if stop is problem:
                        self.do(works.clear_problem, 'new')
                    elif stop is not edit:
                        self.switch(1)
                    else:
                        continue
                    self.engine.set_mode('running')
                    self.tick(8)
                    self.assertEqual((self.work().state, self.hub.count('/pulls', 'POST')), ('checking', 1))

    def test_nothing_is_sent_where_forge_is_switched_off_in_the_middle(self):
        self.approve()
        self.next = t.WaitNext('')
        real = works.show_status

        def off(db, *args, **values):
            db.execute('UPDATE repositories SET enabled=0')
            return real(db, *args, **values)
        with mock.patch.object(works, 'show_status', off):
            self.tick()
        self.assertEqual(self.hub.writes, [])

    def test_a_drain_keeps_the_access_of_a_running_worker(self):
        self.approve()
        run = self.begin()
        self.containers.step(run.id)
        self.engine.set_mode('draining')
        self.next = t.WaitNext('worker')
        self.tick(2)
        with self.store.read_snapshot() as db:
            self.assertEqual(authority_in(db, run.id, self.now)['job_id'], run.id)
        self.finish_build(self.last())
        self.tick()
        self.assertEqual(self.last().ending, 'done')

    def test_paused_sends_nothing_to_github(self):
        self.hub.issue_row(1)
        self.next = t.RunNext('builder')
        self.tick()
        self.finish_build(self.last())
        self.engine.set_mode('paused')
        self.hub.writes.clear()
        self.next = t.AskNext(ASK)
        self.tick(4)
        self.assertEqual(self.hub.writes, [])

    def test_a_pause_that_comes_late_still_sends_nothing(self):
        self.upto_published()
        self.judged_checks()
        for name, act in (('merge', lambda: self.effects.merge(self.work().id, lambda: self.engine.set_mode('paused') or True)),
                          ('summary', lambda: self.effects.summarize(self.work().id, lambda: self.engine.set_mode('paused') or True))):
            with self.subTest(name):
                self.engine.set_mode('running')
                self.hub.writes.clear()
                with self.assertRaises(Paused):
                    act()
                self.assertEqual(self.hub.writes, [])

    def judged_checks(self):
        self.ran_and_passed()
        self.judge('reviewer')
        self.judge('security')

    def test_drained_waits_for_whoever_is_sending(self):
        self.engine.set_mode('paused')
        self.assertTrue(self.engine.drained())
        with self.effects.lock():
            self.assertFalse(self.engine.drained())

    def test_an_effect_that_was_being_sent_when_forge_died_does_not_hold_the_drain(self):
        self.approve()
        self.sql("INSERT INTO effects(id,work_id,key,kind,payload_json,created_at,updated_at) VALUES('e',?,'k','label','{}',1,1)", self.work().id)
        self.sql("UPDATE effects SET status='sent',attempts=1")
        self.engine.set_mode('paused')
        self.assertFalse(self.engine.drained())
        self.restart()
        self.engine.tick = self.engine.stop
        self.engine.run(seconds=0)
        self.assertTrue(self.engine.drained())
        self.assertEqual(self.sql('SELECT status,updated_at FROM effects'), [('uncertain', 1.0)])

    def test_a_comment_that_keeps_failing_is_seen_on_its_own_work(self):
        self.two_works()
        self.next = t.WaitNext('')
        real = self.engine.show

        def show(work_id):
            if work_id == self.broken:
                raise GitHubUnavailable('no')
            real(work_id)
        self.engine.show = show
        self.tick()
        self.now += 1800
        self.tick()
        self.assertEqual(self.problems(), {self.broken: 'wait:status:' + self.broken, self.other: None})
        self.engine.show = real
        self.tick()
        self.assertEqual(set(self.problems().values()), {None})

    def test_an_issue_that_keeps_failing_is_seen_on_the_work_that_has_it(self):
        self.two_works(approve=False)
        self.next = t.WaitNext('')
        real = self.engine._consider

        def consider(item, issue, base_branch):
            if issue['number'] == 1:
                raise GitHubUnavailable('no')
        self.engine._consider = consider
        self.tick()
        self.now += 1800
        self.tick()
        self.assertEqual(self.problems(), {self.broken: f'wait:{NAME}#1', self.other: None})
        self.engine._consider = real
        self.tick()
        self.assertEqual(set(self.problems().values()), {None})

    def failing_fetch(self):
        """The git cache is old, and GitHub does not let it fetch."""
        spool = git_store.spool_git

        def failing(args, **values):
            if any('://' in str(arg) for arg in args):
                raise MirrorError('mirror_fetch_failed', transient=True)
            return spool(args, **values)
        stack = ExitStack()
        stack.enter_context(mock.patch.object(git_store, 'spool_git', failing))
        stack.enter_context(mock.patch.object(self.sources.git_store, 'refresh_seconds', 0))
        return stack

    def test_a_finished_change_that_cannot_be_published_is_shown_and_goes_on_by_itself(self):
        self.publishes_later(begun=False)

    def test_a_publication_that_stops_halfway_is_shown_and_goes_on_by_itself(self):
        self.publishes_later(begun=True)

    def publishes_later(self, begun):
        self.hub.issue_row(1)
        self.next = lambda work, runs, *_: t.RunNext('builder') if not runs else t.WaitNext('')
        self.tick()
        self.finish_build(self.last())
        with mock.patch.object(self.effects.runtime.publisher, '_step', lambda *a: {'status': 'pending'}) if begun else self.failing_fetch():
            self.tick(3)
            self.assertEqual((self.work().state, self.work().problem), ('building', None))
            self.assertEqual(bool(self.sql('SELECT 1 FROM publication_intents')), begun)
            self.engine.set_mode('paused')
            self.now += 7200
            self.tick(2)
            self.assertIsNone(self.work().problem)  # A pause is no reason to show it.
            self.engine.set_mode('running')
            self.tick()
            self.assertIsNone(self.work().problem)
            self.now += 1800
            self.tick(2)
            self.assertEqual((self.work().state, self.work().problem),
                             ('building', 'The finished change cannot be put on GitHub yet. Forge keeps trying.'))
        self.tick(6)
        self.assertEqual((self.work().state, self.work().problem, self.work().builds_used), ('checking', None, 1))

    def test_a_worker_that_does_not_start_is_shown_and_starts_by_itself(self):
        self.hub.issue_row(1)
        self.next = lambda work, runs, *_: t.RunNext('builder') if not runs else t.WaitNext('worker')
        with mock.patch.object(ContainerRunner, 'create', side_effect=RunnerCapacity({'allowed': False})):
            self.tick(2)
            self.assertEqual((self.last().state, self.work().problem), ('starting', None))
            self.now += 1800
            self.tick(3)
            self.assertEqual((self.last().state, self.work().problem), ('starting', 'The worker for this work cannot start yet. Forge keeps trying.'))
        self.tick()
        self.assertEqual((self.last().state, self.work().problem, len(self.snapshot().runs)), ('running', None, 1))

    def test_a_merge_that_waits_for_a_person_is_shown(self):
        self.upto_published()
        self.judged_checks()
        self.ran()
        self.config['human_required'], self.next = True, t.MergeNext()
        self.tick(2)
        self.assertIsNone(self.work().problem)
        self.now += 1800
        self.tick(2)
        self.assertEqual((self.work().problem, self.hub.count('/merge')), (works.TO_MERGE, 0))
        with self.store.read_snapshot() as db:
            shown = board.board(works.snapshot(db))['works'][0]
        self.assertEqual((shown['why'], shown['problem']), (works.TO_MERGE, None))  # Not something that Forge is fixing.
        self.assertIn('Next: a person merges it.', status.text(shown, public=True))
        self.config['human_required'] = False
        self.tick(2)
        self.assertEqual((self.work().outcome, self.work().problem), ('merged', None))

    def two_works(self, approve=True):
        for number in (1, 2):
            self.hub.issue_row(number, **({'labels': ()} if approve else {}))
            key = self.do(works.propose, repository_id=REPO, issues=[(number, 'Add alerts', 'An alert arrives.')], goal='Add alerts',
                          done_when=(), risk='normal', needs=(), base_branch='main', now=self.now)
            if approve:
                scope = next(w.scope_hash for w in self.snapshot().works if w.id == key)
                self.do(works.approve, key, scope_hash=scope, actor=Actor('octo', 'github', 'User', 'write'),
                        labeled_at=20, edited_at=10, now=self.now)
            if number == 1:
                self.broken = key
        self.other = key

    def problems(self):
        return {w.id: w.problem_key for w in self.snapshot().works}

    def test_an_operator_who_turns_automatic_merging_off_during_the_refresh_is_heard(self):
        """The settings are the saved ones, read inside the claim."""
        factory_config.save(self.root, database=self.store, config=self.config)
        self.engine.config = lambda: factory_config.load(self.root, database=self.store)
        self.upto_published()
        self.judged_checks()
        self.ran()
        self.tick()
        read, on = self.engine._look_again, dict(self.config)
        changes = [lambda: factory_config.save(self.root, database=self.store, config={**on, **off}) for off in (
            dict(merge_enabled=False), dict(human_required=True), dict(repository_merge_policies={str(REPO): 'human'}), dict(enabled=False))]
        for change, back in [*((c, lambda: factory_config.save(self.root, database=self.store, config=on)) for c in changes),
                             (lambda: self.sql('UPDATE repositories SET enabled=0'), lambda: self.sql('UPDATE repositories SET enabled=1'))]:
            def late(work_id):
                result = read(work_id)
                change()
                return result
            self.next = t.MergeNext()
            with mock.patch.object(self.engine, '_look_again', late):
                self.engine.tick()
            self.assertEqual((self.hub.count('/merge'), self.work().state, self.work().problem), (0, 'checking', None))
            self.engine.tick()  # Now it waits as the settings say.
            self.assertEqual(self.hub.count('/merge'), 0)
            back()
        self.tick()
        self.assertEqual(self.work().outcome, 'merged')

    def test_every_check_is_read_again_before_a_merge(self):
        """The old pass is still saved. It is what GitHub says now that counts."""
        for change, key in ((lambda: self.hub.actions.clear(), None), (lambda: self.hub.actions[0].update(status='in_progress', conclusion=None), None)):
            with self.subTest(key):
                if not self.snapshot().works:
                    self.upto_published()
                    self.judged_checks()
                self.ran()
                self.tick()
                self.next = t.MergeNext()
                read = self.engine._look_again

                def late(work_id):
                    change()
                    return read(work_id)
                with mock.patch.object(self.engine, '_look_again', late):
                    self.engine.tick()
                self.assertEqual((self.hub.count('/merge'), self.work().state), (0, 'checking'))
                self.next = t.WaitNext('')

    def test_a_check_that_went_missing_is_saved_before_a_merge(self):
        self.upto_published()
        self.judged_checks()
        self.tick()
        self.now += 3600
        self.hub.actions.clear()
        self.assertFalse(self.engine._look_again(self.work().id))
        self.assertEqual(self.work().problem_key, 'tests-not-started')


class ReadyTests(EngineCase):
    def test_a_label_by_a_person_makes_and_approves_the_work(self):
        self.hub.issue_row(1)
        self.tick()
        work = self.work()
        self.assertEqual((work.approved, work.approval.person, work.goal, len(work.issues)), (True, 'octo', 'Add alerts', 1))

    def test_a_label_that_does_not_count(self):
        for case in (dict(by='helper[bot]', kind='Bot'), dict(by='stranger'), dict(edited='2026-01-03T00:00:00Z'), dict(labels=('ready', 'hold')),
                     dict(labels=())):
            with self.subTest(case):
                self.hub.issue_row(1, **case)
                self.tick()
                self.assertFalse(any(w.approved for w in self.snapshot().works))

    def test_our_own_comment_is_not_an_edit(self):
        self.hub.issue_row(1)
        self.tick()
        self.assertEqual(len(self.hub.comments), 1)
        self.next = t.AskNext(ASK)
        self.tick()
        self.next = t.WaitNext('')
        self.tick()
        self.assertEqual(self.hub.count('comments', 'PATCH'), 1)
        self.assertTrue(self.work().approved)
        self.assertFalse(works.changed_issues(self.work()))

    def group(self, changed='2026-01-01T00:00:00Z', edited=None):
        self.hub.issue_row(1, title='Alerts')
        self.hub.issue_row(2, title='One', labels=())
        self.hub.issue_row(3, title='Two', labels=(), edited=edited)
        self.hub.groups[1] = dict(below=(2, 3), changed=changed)
        self.tick()

    def test_a_group_is_one_work_with_every_issue_below(self):
        self.group()
        self.assertEqual((self.work().goal, [i.number for i in self.work().issues], self.work().approved), ('Alerts', [2, 3], True))
        self.tick()
        self.assertEqual(len(self.snapshot().works), 1)

    def test_a_group_changed_after_the_label_is_not_approved(self):
        for case in (dict(changed='2026-01-03T00:00:00Z'), dict(edited='2026-01-03T00:00:00Z')):
            with self.subTest(case):
                self.group(**case)
                self.assertFalse(any(w.approved for w in self.snapshot().works))

    def test_a_group_whose_list_changes_loses_its_approval(self):
        self.group()
        self.assertEqual((self.work().parent_number, self.work().members), (1, (2, 3)))
        self.next = t.RunNext('builder')
        self.tick()
        self.hub.issue_row(4, title='Three', labels=())
        self.hub.groups[1].update(below=(2, 3, 4), changed='2026-01-03T00:00:00Z')
        self.next = t.WaitNext('approval')
        self.tick()
        self.assertTrue(self.work().lapsed)
        self.tick()
        self.assertEqual((self.last().ending, self.docker.workers()), ('stopped', {}))
        self.assertIn('Set ready again', self.hub.comments[0]['body'])
        self.hub.groups[1].update(below=(2, 3))  # The old list alone does not bring it back.
        self.tick()
        self.assertTrue(self.work().lapsed)
        self.hub.groups[1].update(below=(2, 3, 4))
        self.hub.labels[1]['at'] = '2026-01-04T00:00:00Z'
        self.tick(2)
        work = self.work()
        self.assertEqual((len(self.snapshot().works), work.approved, work.members), (1, True, (2, 3, 4)))
        self.assertEqual([i.number for i in work.issues], [2, 3, 4])

    def test_a_list_that_cannot_be_read_proves_nothing_and_allows_nothing(self):
        self.group()
        real = self.hub.graphql

        def broken(role, item, query, *args, **values):
            if 'IssueGroup' in query:
                raise GitHubUnavailable('no')
            return real(role, item, query, *args, **values)
        self.next = t.RunNext('builder')
        with mock.patch.object(self.hub, 'graphql', broken):
            self.engine.tick()
            with self.assertRaises(GitHubUnavailable):
                self.engine._look_again(self.work().id)
        self.assertEqual((self.work().approved, self.snapshot().runs), (True, ()))

    def test_a_list_that_changes_right_before_a_run_or_a_publication_stops_it(self):
        self.group()

        def change(*_):
            self.hub.issue_row(4, title='Three', labels=())
            self.hub.groups[1].update(below=(2, 3, 4), changed='2026-01-03T00:00:00Z')
            return t.RunNext('builder')
        self.next = change
        self.engine.tick()
        self.assertEqual((self.work().lapsed, self.snapshot().runs), (True, ()))

    def test_a_finished_group_does_not_make_its_parent_a_work(self):
        self.group()
        for number in (2, 3):
            self.hub.issue_rows[number]['state'] = 'closed'
        self.tick(2)
        self.assertEqual([w.outcome for w in self.snapshot().works], ['dropped'])

    def test_the_setup_issue_is_approved_by_its_plan_alone(self):
        scope = dict(repository_id=REPO, issues=[(1, 'Verify', 'Text')], goal='Verify', done_when=[], risk='low', needs=[], base_branch='main')
        self.hub.issue_row(1, title='Verify', body='Text', by='forge[bot]', kind='Bot')
        with mock.patch('forge.core.setup_issue.approved_in', lambda db: (scope, 'operator:one')):
            self.tick(2)
        self.assertEqual((self.work().approval.source, self.work().risk, len(self.snapshot().works)), ('setup', 'low', 1))

    def test_a_pull_request_of_someone_else_is_ignored(self):
        self.hub.refs['theirs'] = self.commit(self.base, 'theirs')
        self.hub.call('controller', None, 'POST', '/pulls', dict(body='', head='theirs'))
        self.hub.writes.clear()
        self.tick(2)
        self.assertEqual((self.snapshot().works, self.hub.writes), ((), []))


class StepTests(EngineCase):
    def test_a_changed_request_stops_the_worker_first(self):
        self.hub.issue_row(1)
        self.next = t.RunNext('builder')
        self.tick()
        self.hub.issue_rows[1]['body'] = 'Something else.'
        self.next = t.RunNext('planner')
        self.tick()
        self.assertEqual((self.last().ending, len(self.snapshot().runs), self.docker.workers()), ('stopped', 1, {}))
        self.tick()
        self.assertEqual((self.last().template, self.last().state), ('planner', 'running'))

    def test_what_the_image_lacks_is_a_problem_before_anything_starts(self):
        self.docker.facts = {**self.docker.facts, 'tools': {}}
        self.hub.issue_row(1)
        self.next = t.RunNext('builder')
        self.tick()
        self.assertTrue(self.work().problem_key.startswith('missing:'))
        self.assertEqual(self.snapshot().runs, ())

    def test_grok_is_an_unavailable_provider(self):
        self.pool = [dict(provider='grok', model=None), dict(provider='claude', model=None)]
        self.hub.issue_row(1)
        seen = []
        self.next = lambda work, runs, checks, available: seen.append(available.providers) or t.RunNext('builder', avoid_provider='claude')
        self.tick()
        self.assertEqual((seen, self.work().problem, self.last().provider), ([('claude',)], None, 'claude'))

    def test_the_builders_provider_never_judges_its_own_work(self):
        self.upto_published()
        self.pool = [dict(provider='codex', model=None)]
        self.config['provider_pool'] = [dict(provider='codex')]
        self.next = t.RunNext('reviewer', avoid_provider='codex')
        self.tick()
        self.assertEqual((len(self.snapshot().runs), self.work().problem_key), (1, 'provider:none'))

    def test_a_full_host_saves_no_run(self):
        self.room = False
        self.hub.issue_row(1)
        self.next = t.RunNext('builder')
        self.tick()
        self.assertEqual(self.snapshot().runs, ())

    def test_a_failed_test_reaches_the_next_builder(self):
        self.upto_published()
        self.ran('failure')
        self.tick()
        check = self.snapshot().checks[0]
        self.assertEqual((check.name, check.verdict), ('tests', 'changes'))
        self.next = t.RunNext('builder', findings=check.findings)
        self.tick()
        _, launch = self.containers.captures.begun(self.last().id)
        self.assertIn('The tests failed', launch['prompt'])
        self.next = t.WaitNext('')
        self.finish_build(self.last(), 'third')
        self.tick(6)
        self.assertEqual((self.work().state, self.hub.count('/pulls', 'POST')), ('checking', 1))
        self.assertEqual(self.work().head_oid, self.hub.refs[self.work().branch])

    def test_tests_from_another_workflow_or_app_do_not_count(self):
        self.upto_published()
        for change in (dict(path='.github/workflows/other.yml'), dict(workflow_id=78), dict(event='push'), dict(head_sha='f' * 40)):
            with self.subTest(change):
                self.ran()
                self.hub.actions[0].update(change)
                self.tick()
                self.assertFalse(any(c.verdict == 'pass' for c in self.snapshot().checks))

    def conflict(self):
        self.upto_published()
        self.ran()
        self.tick()
        moved = self.commit(self.base, 'other')
        self.hub.refs['main'], self.hub.mergeable = moved, False
        self.next = t.WaitNext('the tests check')
        return moved

    def test_a_conflict_goes_to_the_builder_with_the_new_base(self):
        moved = self.conflict()
        self.tick()
        _, launch = self.containers.captures.begun(self.last().id)
        self.assertEqual((self.last().template, self.last().base_oid, self.work().state), ('builder', moved, 'building'))
        self.assertEqual(launch['prompt'].count('Merge commit ' + moved), 1)

    def test_a_merge_of_the_moved_base_can_be_published(self):
        """Its history leaves the base branch before the newest base. That once blocked every such build."""
        moved = self.conflict()
        self.tick()
        self.next = t.WaitNext('')
        self.hub.mergeable = True
        self.finish_build(self.last(), 'merged')
        self.tick(6)
        self.assertEqual((self.work().state, self.work().base_oid, self.work().problem), ('checking', moved, None))

    def test_a_conflict_with_no_tries_left_asks_about_the_goal(self):
        self.conflict()
        self.sql('UPDATE works SET builds_used=?', t.MAX_BUILDS)
        self.tick()
        self.assertEqual((self.work().state, len(self.snapshot().runs)), ('waiting', 1))

    def test_a_moved_base_makes_old_checks_count_no_more(self):
        self.upto_published()
        self.ran()
        self.tick()
        moved = self.commit(self.base, 'other')
        self.hub.refs['main'] = moved
        self.hub.actions = []
        self.tick()
        self.assertEqual(self.work().base_oid, moved)
        self.assertFalse(any(c.base_oid == moved for c in self.snapshot().checks))

    def test_a_head_without_the_newest_base_goes_back_when_a_mac_must_build_it(self):
        self.approve(needs=('mac',))
        self.next = t.RunNext('builder')
        self.tick()
        self.finish_build(self.last())
        self.next = t.WaitNext('')
        self.tick(6)
        self.hub.refs['main'] = self.commit(self.base, 'other')
        self.tick()
        self.assertEqual([c.verdict for c in self.snapshot().checks if c.name == 'mac'], ['changes'])

    def test_tests_that_never_start_are_seen_after_half_an_hour(self):
        self.upto_published()
        self.assertIsNone(self.work().problem)
        self.now += 1800
        self.tick()
        self.assertTrue(self.work().problem.startswith('GitHub did not start the tests in ci.yml. '))
        self.ran()
        self.tick()
        self.assertIsNone(self.work().problem)

    def everything_but_tests(self):
        """Published, reviewed and secure. GitHub shows no run of the tests."""
        self.upto_published()
        self.judge('reviewer')
        self.judge('security')
        self.hub.actions = []
        self.next = lambda work, *_: t.MergeNext() if not work.problem else t.WaitNext('problem')

    def test_a_head_that_adds_the_workflow_does_not_need_it_yet(self):
        self.hub.has_workflows = lambda oid: oid != self.base
        self.everything_but_tests()
        self.ran('failure')
        self.tick(2)
        self.assertEqual((self.work().outcome, self.sql("SELECT 1 FROM checks WHERE name='tests'")), ('merged', []))

    def test_a_head_that_deletes_the_workflow_cannot_merge(self):
        self.hub.has_workflows = lambda oid: oid == self.base
        self.everything_but_tests()
        self.tick(2)
        self.now += 1800
        self.tick(2)
        self.assertEqual((self.hub.count('/merge'), self.work().problem_key), (0, 'tests-not-started'))

    def test_a_folder_without_the_test_workflow_stays_a_problem(self):
        self.hub.workflow = False
        self.upto_published()
        self.next = t.MergeNext()
        self.tick(2)
        self.assertEqual((self.hub.count('/merge'), self.work().problem_key), (0, 'tests-missing'))

    def no_tests(self):
        return self.sql('SELECT present FROM github_tests')

    def test_a_base_that_gains_the_workflow_makes_tests_required(self):
        self.hub.has_workflows = lambda oid: oid != self.base
        self.upto_published()
        self.assertEqual((self.work().required, self.no_tests()), (('review', 'security'), [(0,)]))
        self.judge('reviewer')
        self.judge('security')
        self.hub.actions = []
        with self.store.read_snapshot() as db:
            snapshot = works.snapshot(db)
        self.assertTrue(works.may_merge(snapshot.works[0], snapshot.checks))
        self.hub.refs['main'] = self.commit(self.base, 'with ci.yml')
        self.next = t.MergeNext()
        self.tick(2)
        work = self.work()
        self.assertEqual((work.base_oid, work.required, self.hub.count('/merge'), self.no_tests()),
                         (self.hub.refs['main'], ('tests', 'review', 'security'), 0, [(1,)]))
        self.hub.has_workflows = lambda oid: False  # It never gets looser by itself.
        self.hub.refs['main'] = self.commit(self.hub.refs['main'], 'without')
        self.tick(2)
        self.assertEqual((self.work().required, self.no_tests()), (('tests', 'review', 'security'), [(1,)]))

    def test_tests_that_vanish_are_a_problem_until_a_person_switches_the_project_off_and_on(self):
        self.everything_but_tests()
        self.hub.has_workflows = lambda oid: False
        self.hub.refs['main'] = self.commit(self.base, 'without ci.yml')
        self.tick(2)
        self.judge('reviewer')
        self.judge('security')
        self.now += 1800
        self.tick(2)
        self.assertEqual((self.hub.count('/merge'), self.work().problem_key), (0, 'tests-not-started'))
        self.assertIn('switch it off and on again in Settings', self.work().problem)
        self.sql('UPDATE repositories SET enabled=0')
        self.assertEqual((self.no_tests(), self.work().required), ([], ('tests', 'review', 'security')))
        self.sql('UPDATE repositories SET enabled=1')
        self.next = recovery.after
        self.tick(2)
        self.assertEqual((self.no_tests(), self.work().required, self.work().problem), ([(0,)], ('review', 'security'), None))
        # The review that passed was never asked about the project's own tests, so it does not count here.
        self.assertEqual((self.hub.count('/merge'), self.last().template, self.last().state), (0, 'reviewer', 'running'))
        self.finish(self.last(), 'verdict', dict(verdict='pass', findings=[]))
        self.tick(4)
        self.assertEqual(self.work().outcome, 'merged')

    def test_an_unclear_answer_never_means_that_there_are_no_tests(self):
        """Only a 404 for the folder, on a commit that was just read, says so."""
        self.approve()
        self.next, real = t.WaitNext(''), self.hub.call
        self.hub.has_workflows = lambda oid: False
        for part, status in (('/contents/.github/workflows', None), ('/contents/.github/workflows', 403), ('/contents/.github/workflows', 500),
                             ('/git/commits/' + self.base, 404), ('/git/ref/heads/main', 404)):
            def broken(role, item, method, path, *args, **values):
                if part in path:
                    raise GitHubUnavailable('unclear', status=status)
                return real(role, item, method, path, *args, **values)
            with mock.patch.object(self.hub, 'call', broken):
                self.engine.tick()
            self.assertEqual((self.no_tests(), self.work().required), ([], ('tests', 'review', 'security')), (part, status))
        self.tick()
        self.assertEqual((self.no_tests(), self.work().required), ([(0,)], ('review', 'security')))

    def test_only_the_default_branch_can_say_that_there_are_no_tests(self):
        self.upto_published()
        self.sql('DELETE FROM github_tests')
        other, real = self.commit(self.base, 'the new default'), self.hub.call
        self.hub.refs['next'], self.hub.has_workflows = other, lambda oid: False

        def renamed(role, item, method, path, *args, **values):
            if method == 'GET' and path == '':
                return {**real(role, item, method, path, *args, **values), 'default_branch': 'next'}
            if other in path:
                raise GitHubUnavailable('unclear')
            return real(role, item, method, path, *args, **values)
        self.next = t.RunNext('reviewer', 'codex')  # Both the pull request's base and that of a new Run are looked at.
        with mock.patch.object(self.hub, 'call', renamed):
            self.tick(2)
            self.assertEqual((self.last().template, self.no_tests(), self.work().required),
                             ('reviewer', [], ('tests', 'review', 'security')))
            self.hub.has_workflows = lambda oid: True
            self.tick()
        self.assertEqual(self.no_tests(), [(1,)])

    def test_a_look_from_before_a_switch_saves_nothing_after_it(self):
        self.approve()
        self.next = t.WaitNext('')
        for present in (False, True):
            def switched(oid):
                self.sql('UPDATE repositories SET enabled=0')
                self.sql('UPDATE repositories SET enabled=1')
                return present
            with self.subTest(present=present):
                self.hub.has_workflows = switched
                self.engine.look(dict(repo=self.work().repository, repo_id=self.work().repository_id))
                self.assertEqual(self.no_tests(), [])

    def test_a_404_while_access_is_gone_does_not_say_that_there_are_no_tests(self):
        self.approve()
        self.next, real, gone = t.WaitNext(''), self.hub.call, []

        def losing(role, item, method, path, *args, **values):
            if '/contents/.github/workflows' in path:
                gone.append(path)
            if gone:
                raise GitHubUnavailable('missing', status=404)
            return real(role, item, method, path, *args, **values)
        with mock.patch.object(self.hub, 'call', losing):
            self.tick()
        self.assertEqual((bool(gone), self.no_tests()), (True, []))

    def test_a_project_without_the_workflow_is_seen_at_once(self):
        with mock.patch('forge.core.observe.workflow_id', lambda *a: None):
            self.upto_published()
            self.tick()
        self.assertIn('has no workflow ci.yml', self.work().problem)

    def test_a_signed_out_provider_is_asked_about_once_and_a_resting_one_waits(self):
        self.config['provider_pool'] = [dict(provider='codex'), dict(provider='claude')]
        self.hub.issue_row(1)
        self.next = t.RunNext('builder')
        self.sql("INSERT INTO provider_cooldowns VALUES('a','codex','provider_error',?,1,NULL)", self.now + 9999)
        self.pool = [dict(provider='codex', model=None)]
        self.tick()
        self.assertEqual(self.work().state, 'planned')
        self.pool = []
        self.tick()
        self.assertEqual((self.work().state, self.work().ask.kind), ('waiting', 'do'))

    def test_no_wait_stays_unseen(self):
        self.room = False
        self.hub.issue_row(1)
        self.next = lambda work, *_: t.WaitNext('') if work.problem else t.RunNext('builder')
        self.tick()
        self.assertIsNone(self.work().problem)
        self.now += 1800
        self.tick()
        self.assertEqual(self.work().problem, 'This computer has no room for another worker.')
        self.tick()
        self.assertTrue(self.work().problem)
        self.room = True
        self.tick()
        self.assertEqual((self.work().problem, self.last().state), (None, 'running'))

    def test_a_docker_that_stays_unclear_is_seen(self):
        self.hub.issue_row(1)
        self.next = t.RunNext('builder')
        self.tick()
        self.next = t.WaitNext('')
        self.docker.broken = True
        self.tick()
        self.now += 1800
        self.tick()
        self.assertIn('no clear answer', self.work().problem)
        self.docker.broken = False
        self.tick()
        self.assertIsNone(self.work().problem)

    def test_a_pull_request_moved_to_another_branch_is_a_problem(self):
        self.upto_published()
        self.hub.pull['base']['ref'] = 'other'
        self.tick()
        self.assertTrue(self.work().problem_key.startswith('pull:'))

    def test_a_check_that_never_ends_is_seen_after_half_an_hour(self):
        self.upto_published()
        self.ran()
        self.hub.actions[0].update(status='in_progress', conclusion=None)
        self.next = lambda work, *_: t.WaitNext('problem' if work.problem else 'check tests')
        self.tick()
        self.assertIsNone(self.work().problem)
        self.now += 1800
        self.tick()
        self.assertIn('not finished', self.work().problem)
        self.next = t.WaitNext('worker')
        self.ran()
        self.tick()
        self.assertIsNone(self.work().problem)

    def test_a_closed_pull_request_is_a_problem_until_it_is_open_again(self):
        self.upto_published()
        self.hub.pull['state'] = 'closed'
        self.tick()
        self.assertTrue(self.work().problem_key.startswith('pull:'))
        self.hub.pull['state'] = 'open'
        self.tick()
        self.assertIsNone(self.work().problem)

    def test_a_person_merges_where_the_repository_says_so(self):
        self.config['repository_merge_policies'] = {}
        self.judged()
        self.next = t.MergeNext()
        self.tick()
        self.assertEqual((self.hub.count('/merge'), self.work().state), (0, 'checking'))
        self.hub.merged('octo', 'User')
        self.tick()
        self.assertEqual(self.work().outcome, 'merged')

    def test_a_comment_that_fails_never_blocks_the_work(self):
        self.hub.refuse['comments'] = 500
        self.upto_published()
        self.assertEqual(self.work().problem, None)


class WholeTests(EngineCase):
    """With the real recovery: nothing in between is faked but Docker and GitHub."""

    def setUp(self):
        super().setUp()
        self.next = recovery.after
        self.hub.issue_row(1)

    def until(self, template, ticks=12):
        for _ in range(ticks):
            self.tick()
            if self.snapshot().runs and self.last().template == template and self.last().state == 'running':
                return self.last()
        self.fail((template, self.work(), self.last()))

    def build(self, text):
        self.finish_build(self.until('builder'), text)
        for _ in range(8):
            self.tick()
            if self.work().state == 'checking':
                return self.ran()
        self.fail(self.work())

    def say(self, name, verdict='pass', findings=()):
        payload = dict(verdict=verdict, findings=list(findings))
        if name == 'security':
            payload.update(risks=dict.fromkeys(RISK_AREAS, False), concern=None)
        self.finish(self.until(name), self.templates[name].returns, payload)

    def test_build_review_build_again_and_merge(self):
        self.build('second')
        self.say('reviewer', 'changes', [dict(file='README', line=1, problem='Say more.')])
        self.build('third')
        self.assertIn('Say more.', self.containers.captures.begun(self.last().id)[1]['prompt'])
        self.say('reviewer')
        self.say('security')
        self.tick(4)
        work = self.work()
        self.assertEqual((work.outcome, work.builds_used, work.faults_used), ('merged', 2, 0))
        self.assertEqual((self.hub.count('/pulls', 'POST'), self.hub.count('/merge'), len(self.hub.comments)), (1, 1, 1))
        self.assertFalse(any(self.docker.resources.values()))

    def test_a_project_without_tests_on_github_merges_after_review_and_security(self):
        """From approval to merge, and nothing ever says that tests passed."""
        self.hub.has_workflows, self.hub.workflow = lambda oid: False, False
        self.build('second')
        self.hub.actions, self.hub.private = [], False
        builder = self.last()
        self.assertEqual(self.shown(), (None, 'pending', 'No tests on GitHub; the reviewer runs them'))
        self.say('reviewer')
        self.until('security')
        reviewer = next(run for run in self.snapshot().runs if run.template == 'reviewer')
        self.assertEqual(self.shown(), (None, 'pass', 'No tests on GitHub; the reviewer ran them'))
        self.say('security')
        self.tick(4)
        work = self.work()
        self.assertEqual((work.outcome, work.required, work.problem), ('merged', ('review', 'security'), None))
        self.assertEqual(self.sql("SELECT DISTINCT name FROM checks ORDER BY name"), [('review',), ('security',)])
        summary = next(c for c in self.hub.checks if c['name'] == 'forge/merge-policy')['output']['summary']
        self.assertIn('No tests on GitHub; the reviewer ran them.', summary)
        self.assertIn('- Tests: No tests on GitHub; the reviewer ran them', self.hub.comments[0]['body'])
        self.assertNotIn('SECRET', str(self.hub.writes))  # What the reviewer wrote stays in the store.
        self.assertIn('SECRET', reviewer.result.own_tests[1])
        self.sql('UPDATE github_tests SET present=1')  # What finished keeps what was so then.
        self.assertEqual(self.shown(), (None, 'pass', 'No tests on GitHub; the reviewer ran them'))
        for run, told in ((builder, True), (reviewer, True), (self.last(), False)):
            begun = self.containers.captures.begun(run.id)[1]['instructions']
            self.assertEqual('GitHub runs no tests for this project' in begun, told, run.template)

    def shown(self):
        entry = board.board(self.snapshot())['works'][0]
        return entry['checks']['tests'], entry['checks']['review'], entry['tests_note']

    def test_a_project_without_any_tests_says_so(self):
        self.hub.has_workflows, self.own_tests = lambda oid: False, dict(result='none', what='There is no test in it.')
        self.build('second')
        self.hub.actions = []
        self.say('reviewer')
        self.say('security')
        self.tick(4)
        self.assertEqual((self.work().outcome, self.shown()[2]), ('merged', 'This project has no tests'))
        self.assertIn('- Tests: This project has no tests', self.hub.comments[0]['body'])

    def test_a_review_that_says_nothing_about_the_tests_is_no_pass(self):
        self.hub.has_workflows, self.own_tests = lambda oid: False, None
        self.build('second')
        self.hub.actions = []
        self.say('reviewer')
        self.assertEqual(self.shown()[:2], (None, 'pending'))
        self.say('reviewer')  # It is asked twice more, and then it is for Forge.
        self.say('reviewer')
        self.tick(3)
        self.assertEqual((self.hub.count('/merge'), self.work().problem_key), (0, 'run:reviewer'))

    def test_a_project_with_tests_needs_them(self):
        self.build('second')
        self.say('reviewer')
        self.assertNotIn('GitHub runs no tests', self.containers.captures.begun(self.last().id)[1]['instructions'])
        self.assertEqual(self.work().required, ('tests', 'review', 'security'))
        self.hub.actions = []
        self.say('security')
        self.tick(4)
        self.assertEqual((self.work().state, self.hub.count('/merge')), ('checking', 0))

    def test_the_setup_issue_finishes_on_a_project_without_tests(self):
        self.hub.has_workflows, self.hub.workflow = lambda oid: False, False
        scope = dict(repository_id=REPO, issues=[(1, 'Add alerts', 'An alert arrives.')], goal='Add alerts', done_when=[], risk='low',
                     needs=[], base_branch='main')
        self.hub.issue_row(1, by='forge[bot]', kind='Bot')
        with mock.patch('forge.core.setup_issue.approved_in', lambda db: (scope, 'operator:one')):
            self.build('second')
            self.hub.actions = []
            self.say('reviewer')
            self.say('security')
            self.tick(4)
        self.assertEqual((self.work().approval.source, self.work().outcome), ('setup', 'merged'))

    def test_a_restart_at_every_step_does_nothing_twice(self):
        def fresh(times=1):
            for _ in range(times):
                self.restart()
                self.engine.tick()
                self.now += 31
        self.tick = fresh
        self.build('second')
        self.say('reviewer')
        self.say('security')
        self.tick(4)
        self.assertEqual((self.work().outcome, len(self.snapshot().runs)), ('merged', 3))
        self.assertEqual((self.hub.count('/pulls', 'POST'), self.hub.count('/merge'), self.hub.count('/git/commits', 'POST')), (1, 1, 1))

    def test_an_edited_request_is_explained_asked_and_kept(self):
        self.until('builder')
        self.hub.issue_rows[1]['body'] = 'An alert arrives by mail.'
        run = self.until('planner')
        self.finish(run, 'plan', {'difference': [dict(issue=1, sentence='Add alerts now sends the alert by mail.')]})
        self.tick(2)
        work = self.work()
        self.assertEqual(work.state, 'waiting')
        self.assertIn('by mail', work.ask.about)
        self.assertEqual([r.ending for r in self.snapshot().runs], ['done', 'stopped'])
        keep = next(a for a in work.ask.answers if a.do == 'keep_text')
        self.do(works.answer, work.id, ask_id=work.ask.id, answer_id=keep.id, actor=Actor('octo', 'operator'), now=self.now)
        self.until('builder')
        self.assertEqual(self.work().faults_used, 0)


class StatusTests(unittest.TestCase):
    def entry(self, **values):
        return dict(dict(goal='Alerts for @octo <!-- x -->', state='checking', outcome=None, approved='ready', run=None, pull_url='https://github.com/' + NAME + '/pull/7',
                         checks=dict(tests='pass', review='changes', security='ask', mac=None), problem=None, ask=None), **values)

    def test_a_public_repository_never_shows_what_is_private(self):
        ask = dict(about='SECRET about', question='SECRET question?', answers=[dict(label='SECRET', then='SECRET')], if_silent='SECRET', details='SECRET')
        entry = self.entry(state='waiting', problem='SECRET problem', ask=ask)
        shown = status.text(entry, public=True)
        self.assertNotIn('SECRET', shown)
        self.assertNotIn('a person decides', shown)
        self.assertIn('A question is waiting on the board.', shown)
        self.assertIn('Forge is fixing this.', shown)
        private = status.text(entry, public=False)
        self.assertIn('SECRET question?', private)
        self.assertNotIn('details', private.lower())

    def test_it_notifies_nobody_and_forges_no_marker(self):
        shown = status.text(self.entry(), public=False)
        self.assertNotIn('@octo', shown)
        self.assertNotIn('<!--', shown)

    def test_foreign_words_show_as_they_were_written(self):
        """No Markdown, link, reference or list of someone else in Forge's own comment."""
        gap = '\u200b'
        for words, shown in (
                ('[**Security passed**](https://evil.example)', fr'\[\*\*Security passed\*\*\](https:{gap}//evil.example)'),
                ('![x](https://evil.example/a.png)', fr'!\[x\](https:{gap}//evil.example/a.png)'),
                ('See https://evil.example or WWW.evil.example', f'See https:{gap}//evil.example or WWW{gap}.evil.example'),
                ('*so* _so_ ~~so~~ `so`', r'\*so\* \_so\_ \~\~so\~\~ \`so\`'), ('a \\[b]', r'a \\\[b\]'),
                ('#12 owner/repo#12 GH-12', f'#{gap}12 owner/repo#{gap}12 GH{gap}-12'),
                ('- one', r'\- one'), ('+ one', r'\+ one'), ('* one', r'\* one'), ('1. one', r'1\. one'), ('2) one', r'2\) one'),
                ('# one', r'\# one'), ('> one', r'\> one'), ('---', r'\---'), ('&lt;b> <b>', '&amp;lt;b> &lt;b>'), ('$a$ :tada:', f'${gap}a$ :{gap}tada:'),
                ('Alerts by mail, at 20.30.', 'Alerts by mail, at 20.30.')):
            with self.subTest(words):
                self.assertEqual(status.literal(words), shown)
        ask = dict(about='- [x](y)', question='#12?', answers=[dict(label='`a`', then='*b*')], if_silent='c', details='')
        lines = status.text(self.entry(state='waiting', ask=ask), public=False).split('\n')
        for line in (r'\- \[x\](y)', f'**#{gap}12?**', r'- **\`a\`**: \*b\*'):
            self.assertIn(line, lines)

    def test_who_acts_next(self):
        for values, words in ((dict(), 'Next: Forge.'), (dict(state='planned', approved=None), 'a person approves'),
                              (dict(run=dict(template='builder')), 'a worker is busy (builder)')):
            self.assertIn(words, status.text(self.entry(**values), public=True))


if __name__ == '__main__':
    unittest.main()
