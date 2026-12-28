"""The loop, with recovery faked at its seam: `self.next` says what comes next."""
import unittest
from unittest import mock

from forge.core import status, types as t, work as works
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
                from forge.core.forms import RISK_AREAS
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
        for name, stays in (('missing:x', False), ('foreign-merge:' + key, True)):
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
        self.hub.call(None, None, 'POST', '/pulls', dict(body='', head='theirs'))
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

    def test_grok_is_an_unavailable_provider_and_not_a_problem(self):
        self.pool = [dict(provider='grok', model=None)]
        self.hub.issue_row(1)
        seen = []
        self.next = lambda work, runs, checks, available: seen.append(available.providers) or t.RunNext('builder')
        self.tick()
        self.assertEqual((seen, self.work().problem, self.snapshot().runs), ([()], None, ()))

    def test_a_check_waits_when_only_the_builders_provider_is_free(self):
        self.upto_published()
        self.pool = [dict(provider='codex', model=None)]
        self.next = t.RunNext('reviewer', avoid_provider='codex')
        self.tick()
        self.assertEqual((len(self.snapshot().runs), self.work().problem), (1, None))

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

    def test_a_conflict_and_a_moved_base_reach_the_builder(self):
        self.upto_published()
        self.ran()
        self.tick()
        old, moved = self.work().base_oid, self.commit(self.base, 'other')
        self.hub.refs['main'], self.hub.mergeable = moved, False
        self.tick()
        self.assertEqual((self.work().base_oid, moved != old), (moved, True))
        newest = max(self.snapshot().checks, key=lambda c: c.at)
        self.assertEqual((newest.base_oid, newest.verdict), (moved, 'changes'))
        self.next = t.RunNext('builder', findings=newest.findings)
        self.tick()
        _, launch = self.containers.captures.begun(self.last().id)
        self.assertEqual((self.last().base_oid, launch['prompt'].count('Merge commit')), (moved, 1))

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

    def test_who_acts_next(self):
        for values, words in ((dict(), 'Next: Forge.'), (dict(state='planned', approved=None), 'a person approves'),
                              (dict(run=dict(template='builder')), 'a worker is busy (builder)')):
            self.assertIn(words, status.text(self.entry(**values), public=True))


if __name__ == '__main__':
    unittest.main()
