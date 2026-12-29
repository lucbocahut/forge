"""The planner inside the engine: a real store, runner and GitHub client over the stand-in."""
from forge.core import planning, projects, types as t, work as works
from forge.factory.github import GitHubUnavailable
from tests.core_fixture import REPO, Hub
from tests.test_core_engine import EngineCase

TWO = dict(issues=[1, 2], goal='Alerts by mail', done_when=['An alert arrives.'], risk='normal', needs=[])


class PlanningTests(EngineCase):
    def setUp(self):
        super().setUp()
        self.engine.plan, self.next = planning.step, t.WaitNext('')
        self.hub.made_at = self.clock
        projects.set_plan(self.store, REPO, True)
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

    def test_nothing_is_planned_until_a_person_turns_it_on_for_the_project(self):
        projects.set_plan(self.store, REPO, False)
        asked, real = [], self.hub.graphql
        self.hub.graphql = lambda role, item, query, *args, **values: asked.append(query) or real(role, item, query, *args, **values)
        self.tick(3)
        self.assertEqual((asked, self.snapshot().runs, self.hub.writes), ([], (), []))

    def test_two_projects_never_see_or_touch_each_other(self):
        """One is public, the other is private. Each planner gets its own issues, and each parent lands beside its issues."""
        other = Hub(self.hub.git, self.base, self.config)
        other.made_at, self.hub.private = self.clock, False
        for number, title in ((1, 'SECRET plan one'), (2, 'SECRET plan two')):
            other.issue_row(number, title, 'SECRET text', labels=())
        hubs, writes = {REPO: self.hub, 2: other}, []
        real = {key: (hub.call, hub.graphql) for key, hub in hubs.items()}

        def call(role, item, method, path, payload=None, **values):
            self.assertEqual(item['repo'], {REPO: 'acme/project', 2: 'acme/secret'}[item['repo_id']])
            if method != 'GET':
                writes.append((item['repo_id'], path, str(payload)))
            found = real[item['repo_id']][0](role, item, method, path, payload, **values)
            return {**found, 'id': item['repo_id'], 'node_id': f"R_{item['repo_id']}"} if path == '' else found

        def graphql(role, item, query, variables, **values):
            found = real[item['repo_id']][1](role, item, query, variables, **values)
            if 'OpenIssues' in query:
                self.assertEqual(variables['id'], f"R_{item['repo_id']}")
                found['node']['databaseId'] = item['repo_id']
                for issue in found['node']['issues']['nodes']:
                    if issue['parent']:
                        issue['parent']['repository']['databaseId'] = item['repo_id']
            return found
        self.hub.call, self.hub.graphql = call, graphql
        self.sql("INSERT INTO repositories VALUES(2,'acme/secret',1)")
        projects.set_plan(self.store, 2, True)
        begin, given, step = self.containers.captures.begin, {}, self.containers.step
        self.containers.captures.begin = lambda run_id, template, launch: given.update({launch['repo_id']: launch}) or begin(run_id, template, launch)
        self.containers.step = lambda run_id, stop=None: 'running'  # What a worker does is not the point here.
        self.engine.tick()
        self.assertEqual({key: launch['repo'] for key, launch in given.items()}, {REPO: 'acme/project', 2: 'acme/secret'})
        self.assertNotIn('SECRET', str(given[REPO]))
        self.assertNotIn('Send alerts', str(given[2]))
        with self.store.write() as db:
            for run in works.snapshot(db).runs:
                plan = {**TWO, 'goal': 'SECRET goal' if run.repository_id == 2 else TWO['goal']}
                fence = db.execute('SELECT fence FROM runs WHERE id=?', (run.id,)).fetchone()[0]
                works.end_run(db, run.id, fence=fence, ending='done', now=self.now,
                              result=t.Result('done', 'Planned.', works=(plan,)), minutes=1)
        for _ in range(3):
            self.engine.tick()
        self.assertEqual((self.hub.groups[3]['below'], other.groups[3]['below']), ((1, 2), (1, 2)))
        self.assertEqual({key for key, *_ in writes}, {REPO, 2})
        self.assertFalse([entry for entry in writes if entry[0] == REPO and 'SECRET' in str(entry)])
        self.assertNotIn('SECRET', str((self.hub.issue_rows, self.hub.comments)))

    def test_a_planner_labels_nothing_and_leaves_what_is_on_hold(self):
        self.hub.issue_row(3, 'Later', labels=('hold',))
        self.plan(TWO)
        self.tick(4)
        self.assertEqual(self.titles(), [('Alerts by mail', [1, 2], False)])
        self.assertEqual({(method, path) for method, path, _ in self.hub.writes}, {('POST', '/issues'), ('POST', '/issues/4/sub_issues')})
        self.assertEqual([[label['name'] for label in self.hub.issue_rows[n]['labels']] for n in (1, 2, 3, 4)], [[], [], ['hold'], []])

    def test_nothing_is_planned_while_forge_is_off(self):
        self.engine.set_mode('draining')
        self.tick(2)
        self.assertEqual((self.snapshot().runs, self.hub.writes), ((), []))
