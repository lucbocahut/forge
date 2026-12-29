"""The planner inside the engine: a real store, runner and GitHub client over the stand-in."""
from forge.core import planning, types as t
from forge.factory.github import GitHubUnavailable
from tests.test_core_engine import EngineCase

TWO = dict(issues=[1, 2], goal='Alerts by mail', done_when=['An alert arrives.'], risk='normal', needs=[])


class PlanningTests(EngineCase):
    def setUp(self):
        super().setUp()
        self.engine.plan, self.next = planning.step, t.WaitNext('')
        self.hub.made_at = self.clock
        for number, title in ((1, 'Send alerts'), (2, 'Choose who gets them')):
            self.hub.issue_row(number, title, labels=())

    def plan(self, *works):
        """A planner starts, and ends with this plan."""
        self.tick()
        run = self.last()
        self.assertEqual((run.template, run.work_id, run.state), ('planner', None, 'running'))
        self.finish(run, 'plan', dict(works=list(works)))
        self.tick()
        self.assertEqual(self.last().ending, 'done', self.last())

    def titles(self):
        return sorted((w.goal, [i.number for i in w.issues], w.approved) for w in self.snapshot().works if w.state != 'finished')

    def test_open_issues_are_planned_and_a_group_is_made_on_github(self):
        self.hub.issue_row(3, 'Fix a typo', labels=())
        self.plan(TWO, dict(issues=[3], goal='x', done_when=['y'], risk='low', needs=[]))
        self.assertEqual(self.titles(), [('Alerts by mail', [1, 2], False), ('Fix a typo', [3], False)])
        self.assertEqual((self.hub.issue_rows[4]['title'], self.hub.groups[4]['below']), ('Alerts by mail', (1, 2)))
        self.tick(8)
        self.assertEqual((len(self.hub.issue_rows), self.hub.groups[4]['below'], len(self.snapshot().runs)), (4, (1, 2), 1))
        self.assertEqual({row[0] for row in self.sql("SELECT status FROM effects WHERE kind='issue'")}, {'confirmed'})
        self.assertEqual(self.docker.workers(), {})

    def ready(self, number):
        self.hub.issue_rows[number]['labels'] = [{'name': 'ready'}]
        self.hub.labels[number].update(at='2026-01-04T00:00:00Z', by='octo')

    def test_ready_on_the_group_approves_the_plan(self):
        self.plan(TWO)
        self.tick(4)
        self.ready(3)
        self.tick()
        work = self.work()
        self.assertEqual((work.approved, work.parent_number, work.goal, work.done_when), (True, 3, 'Alerts by mail', ('An alert arrives.',)))

    def test_a_parent_that_was_just_edited_is_read_again_before_it_is_approved(self):
        self.plan(TWO)
        self.tick(4)
        self.hub.issue_rows[3]['title'] = 'Alerts by post'
        self.ready(3)
        self.tick()
        self.assertEqual(self.titles(), [('Alerts by post', [1, 2], False)])
        self.tick()
        self.assertEqual(self.titles(), [('Alerts by post', [1, 2], True)])

    def test_ready_on_one_issue_of_a_group_says_why_nothing_starts(self):
        self.plan(TWO)
        self.tick(4)
        self.ready(1)
        self.tick(2)
        self.assertEqual(self.titles(), [('Alerts by mail', [1, 2], False)])
        self.assertIn('#1 is part of this group', self.work().why)

    def test_ready_does_not_wait_for_a_planner(self):
        self.ready(1)
        self.tick()
        self.assertEqual(self.titles(), [('Send alerts', [1], True)])

    def test_approved_work_comes_before_a_planner(self):
        self.config = {**self.config, 'slots': {**self.config['slots'], 'build': 1}}
        self.ready(1)
        self.tick(2)
        self.assertEqual(self.snapshot().runs, ())
        self.config = {**self.config, 'slots': {**self.config['slots'], 'build': 2}}
        self.tick()
        self.assertEqual(self.last().template, 'planner')

    def test_an_answer_that_was_lost_makes_no_second_parent_and_holds_up_no_update(self):
        self.hub.lose.add('issue')
        self.tick()
        self.finish(self.last(), 'plan', dict(works=[TWO]))
        self.engine.tick()  # GitHub made it, and Forge did not hear.
        self.assertEqual(self.sql("SELECT status FROM effects WHERE key LIKE 'group:%' AND remote_id IS NULL AND attempts=1"), [('uncertain',)])
        self.engine.set_mode('draining')
        self.assertTrue(self.engine.drained())
        self.engine.set_mode('running')
        self.now += 31
        self.engine.tick()
        self.engine.tick()
        self.assertEqual((len(self.hub.issue_rows), self.hub.groups[3]['below']), (3, (1, 2)))

    def test_a_group_is_not_sent_once_everyone_can_read_the_repository(self):
        real, reads = self.hub.call, []

        def call(role, item, method, path, *args, **values):
            found = real(role, item, method, path, *args, **values)
            if path == '' and self.snapshot().works:  # The last look, right before it is sent.
                reads.append(path)
                return {**found, 'private': False}
            return found
        self.hub.call = call
        self.plan(TWO)
        self.assertTrue(reads)
        self.assertEqual((len(self.hub.issue_rows), self.titles()), (2, []))

    def test_an_incomplete_list_changes_nothing(self):
        self.plan(TWO)
        real = self.hub.graphql

        def broken(role, item, query, variables, **values):
            if 'OpenIssues' in query and variables['after']:
                raise GitHubUnavailable('lost')
            return real(role, item, query, variables, **values)
        self.hub.graphql = broken
        before = self.titles()
        self.engine.tick()
        self.assertEqual(self.titles(), before)

    def test_nothing_is_planned_while_forge_is_off(self):
        self.engine.set_mode('draining')
        self.tick(2)
        self.assertEqual((self.snapshot().runs, self.hub.writes), ((), []))
