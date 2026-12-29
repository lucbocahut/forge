"""When a planner runs, what its plan may change, and what GitHub shows of it."""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest

from forge.core import planner, types as t, work
from forge.core.people import Actor
from forge.core.planner import Open
from forge.core.store import CoreStore

REPO = 7
PLANNER = t.Template('planner', 'Plan.', ('issues',), 'read', 'none', ('git',), (), 'any', 20, 'plan', 'h')
WRITER = Actor('octo', 'github', 'User', 'write')
LATER = 10_000


def issue(number, body=None, **values):
    return Open(number, f'Title {number}', body or f'Body {number}', values.pop('changed_at', 0), **values)


def planned(*numbers, **values):
    return {**dict(issues=list(numbers), goal=f'Goal {numbers}', done_when=['It works'], risk='normal', needs=[]), **values}


class PlannerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store, self.clock, self.slots = CoreStore.create(Path(temporary.name).resolve()), LATER, 0
        self.open = {}
        with self.store.write() as db:
            db.execute("INSERT INTO repositories VALUES(?,'owner/project',1)", (REPO,))

    def do(self, operation, *args, **values):
        self.clock += 1
        with self.store.write() as db:
            return operation(db, *args, now=self.clock, **values)

    def read(self, operation, *args):
        with self.store.read_snapshot() as db:
            return operation(db, *args)

    def works(self):
        return [w for w in self.read(work.snapshot).works if w.state != 'finished']

    def groups(self):
        return sorted([i.number for i in w.issues] for w in self.works())

    def due(self, **values):
        return tuple(i.number for i in planner.due(
            self.open.values(), self.read(work.snapshot).works, self.read(work.planner_runs, REPO, 0),
            self.read(planner.parents, REPO), **{**dict(now=self.clock, minutes=20), **values}))

    def show(self, *issues):
        self.open.update({i.number: i for i in issues})

    def run_planner(self, *plan, numbers=None, ending='done', minutes=5, **values):
        self.slots += 1
        given = [self.open[n] for n in numbers or sorted(self.open)]
        run = self.do(work.start_run, None, version=None, template=PLANNER, provider='one', model=None, input_oid='a', base_oid='a',
                      container=f'c{self.slots}', slot=f's{self.slots}', repository_id=REPO, saw=planner.saw(given))
        self.do(work.end_run, run.id, fence=run.fence, ending=ending, minutes=minutes,
                result=t.Result('done', 'Planned.', works=plan) if ending == 'done' else None, **values)
        self.do(work.release, run.id)
        return run

    def refresh(self, public=False, **values):
        self.do(planner.refresh, REPO, **{**dict(issues=list(self.open.values()), read_at=self.clock, base_branch='main',
                                                 public=public), **values})

    def plan(self, *plan, **values):
        self.run_planner(*plan)
        self.refresh(**values)

    def approve(self, *numbers):
        item = next(w for w in self.works() if [i.number for i in w.issues] == list(numbers))
        self.do(work.approve, item.id, scope_hash=item.scope_hash, actor=WRITER, labeled_at=2, edited_at=1)
        return item.id

    def rows(self, status='intended'):
        with self.store.read_snapshot() as db:
            return [(row['id'], json.loads(row['payload_json'])) for row in
                    db.execute("SELECT * FROM effects WHERE kind='issue' AND status=? ORDER BY rowid", (status,))]

    def deliver(self, parent=100):
        """What the engine does: send each, and show the result in the next listing."""
        for effect_id, _ in self.rows():
            wanted = self.do(planner.claim, effect_id)
            if wanted is None:
                continue
            number, remote = wanted['number'] or parent, wanted['subject']
            if wanted['subject'] == 'parent':
                remote = number
                self.open.pop(number, None)
                if wanted['state'] == 'open':
                    self.show(Open(number, wanted['title'], wanted['body'], self.clock, has_below=True))
            else:
                self.show(replace(self.open[remote], parent=number if wanted['state'] == 'below' else None))
            with self.store.write() as db:
                db.execute("UPDATE effects SET status='confirmed',remote_id=?,updated_at=? WHERE id=?", (str(remote), self.clock, effect_id))
        self.clock += 2 * planner.SETTLED_SECONDS

    # When

    def test_a_burst_of_issues_becomes_one_run(self):
        self.assertEqual(self.due(), ())
        self.show(issue(1, changed_at=LATER - 700), issue(2, changed_at=LATER - 100))
        self.assertEqual(self.due(), ())
        self.assertEqual(self.due(now=LATER + 500), (1, 2))
        self.run_planner()
        self.assertEqual(self.due(now=LATER + 5000), ())  # It saw these texts and left them out.
        self.show(issue(2, 'Other', changed_at=LATER))
        self.assertEqual(self.due(now=LATER + 5000), (1, 2))

    def test_what_a_planner_is_given(self):
        self.show(issue(1), issue(2, labels=('hold',)), issue(3, parent=50), issue(50, has_below=True), issue(4), issue(5))
        self.plan(planned(4), planned(5))
        self.approve(5)
        self.show(issue(6))
        self.assertEqual(self.due(), (1, 4, 6))

    def test_one_run_at_a_time_and_a_daily_limit(self):
        self.show(issue(1))
        self.assertEqual(self.due(minutes_a_day=19), ())
        self.run_planner(minutes=30)
        self.show(issue(2))
        self.assertEqual((self.due(minutes_a_day=49), self.due(minutes_a_day=50)), ((), (1, 2)))
        self.do(work.start_run, None, version=None, template=PLANNER, provider='one', model=None, input_oid='a', base_oid='a',
                container='x', slot='x', repository_id=REPO)
        self.assertEqual(self.due(), ())

    def test_a_run_that_broke_is_repeated_twice_at_most(self):
        self.show(issue(1))
        for again in ((1,), (1,), ()):
            self.run_planner(ending='failed', fault='provider', minutes=1)
            self.assertEqual(self.due(), ())
            self.assertEqual(self.due(now=self.clock + 700), again)

    # What a plan may change

    def test_a_plan_makes_planned_works_and_leaves_the_rest_outside(self):
        self.show(issue(1), issue(2), issue(3))
        self.plan(planned(1, 2, needs=['postgres'], risk='high'))
        [item] = self.works()
        self.assertEqual((item.goal, item.done_when, item.needs, item.risk, item.approved, item.state),
                         ('Goal (1, 2)', ('It works',), ('postgres',), 'high', False, 'planned'))
        self.assertEqual(self.groups(), [[1, 2]])

    def test_a_bad_plan_changes_nothing(self):
        planner.LOG.disabled = True
        self.addCleanup(setattr, planner.LOG, 'disabled', False)
        self.show(*map(issue, range(1, 12)), issue(12, labels=('hold',)))
        self.plan(planned(1, 2))
        saw = planner.saw([self.open[n] for n in range(1, 12)])
        for plan in ([planned(1, 99)], [planned(3), planned(12)], [planned(1), planned(1, 2)], [planned(1, 1)],
                     [planned(*range(1, 10))], [planned()]):
            self.assertIsNone(self.do(planner.apply, REPO, t.Result('done', '', works=tuple(plan)), saw=saw,
                                      issues=list(self.open.values()), base_branch='main'))
            self.assertEqual(self.groups(), [[1, 2]])

    def test_what_changed_while_the_planner_ran_is_left_as_it_is(self):
        self.show(*map(issue, range(1, 9)))
        self.plan(planned(1, 2))
        self.run_planner(planned(1, 3), planned(4, 5), planned(6, 7), planned(8))
        self.approve(1, 2)
        self.show(issue(4, 'Edited'), issue(6, labels=('hold',)))
        self.refresh()
        self.assertEqual(self.groups(), [[1, 2], [8]])

    def test_an_unapproved_work_is_regrouped_and_no_issue_is_lost(self):
        self.show(*map(issue, range(1, 6)))
        self.plan(planned(1, 2, 3), planned(4, 5))
        self.plan(planned(1, 4))
        self.assertEqual(self.groups(), [[1, 4], [2, 3], [5]])
        self.plan(planned(1, 2, 3, 4, 5))
        self.assertEqual(self.groups(), [[1, 2, 3, 4, 5]])

    def test_a_plan_is_used_once(self):
        self.show(issue(1), issue(2))
        self.plan(planned(1, 2))
        [item] = self.works()
        self.do(work.drop, item.id, version=item.version, why='No')
        self.refresh()
        self.assertEqual(self.works(), [])

    def test_ready_needs_no_plan(self):
        self.show(issue(1), issue(2), issue(3))
        key = self.do(planner.alone, REPO, (1, 'Title 1', 'Body 1'), base_branch='main')
        self.assertEqual((self.works()[0].goal, self.works()[0].id), ('Title 1', key))
        self.assertEqual(self.do(planner.alone, REPO, (1, 'Title 1', 'Body 1'), base_branch='main'), key)
        self.approve(1)
        self.plan(planned(2, 3))
        self.do(planner.alone, REPO, (2, 'Title 2', 'Body 2'), base_branch='main')
        self.assertEqual(self.groups(), [[1], [2], [3]])

    # Groups on GitHub

    def test_a_group_is_created_once_and_follows_the_plan_until_it_is_approved(self):
        self.show(*map(issue, range(1, 5)))
        self.plan(planned(1, 2, 3), planned(4))
        self.refresh()
        wanted = [(p['subject'], p['state']) for _, p in self.rows()]
        self.assertEqual(wanted, [('parent', 'open'), (1, 'below'), (2, 'below'), (3, 'below')])
        self.assertIsNone(self.do(planner.claim, self.rows()[1][0]))  # Not before its parent.
        self.assertIsNone(self.do(planner.claim, self.rows()[0][0])['number'])
        with self.store.write() as db:
            db.execute("UPDATE effects SET status='uncertain' WHERE status='sent'")
        self.plan(planned(1, 2, goal='Better'))  # Before the first answer arrived.
        lost = self.rows('uncertain')[0][0]
        self.assertIsNone(self.do(planner.claim, lost))
        self.deliver()
        self.deliver()  # Those that waited for their parent.
        self.assertEqual((self.open[100].title, [self.open[n].parent for n in (1, 2, 3)]), ('Better', [100, 100, None]))
        self.refresh()
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.due(now=self.clock + 5000), ())  # The parent is not a request.
        self.plan(planned(1, 2, goal='Best'))
        [(effect, payload)] = self.rows()
        self.assertEqual(payload['title'], 'Best')
        self.approve(1, 2)
        self.assertIsNone(self.do(planner.claim, effect))
        self.refresh()
        self.assertEqual(self.rows(), [])

    def test_a_group_that_is_over_closes_its_parent(self):
        self.show(issue(1), issue(2))
        self.plan(planned(1, 2))
        self.deliver()
        self.plan(planned(1), planned(2))
        self.assertEqual([(p['subject'], p['state']) for _, p in self.rows()], [('parent', 'closed'), (1, 'out'), (2, 'out')])
        self.deliver()
        self.assertEqual(sorted(self.open), [1, 2])

    def test_a_person_who_takes_a_group_apart_wins(self):
        self.show(issue(1), issue(2), issue(3))
        self.plan(planned(1, 2, 3))
        self.deliver()
        self.show(replace(self.open[3], parent=None))
        self.refresh(read_at=0)  # A listing from before the group was made says nothing.
        self.assertEqual(self.groups(), [[1, 2, 3]])
        self.refresh()
        self.assertEqual(self.groups(), [[1, 2], [3]])
        for plan in ((1, 2, 3), (2, 3)):
            self.plan(planned(*plan))
            self.assertEqual(self.groups(), [[1, 2], [3]])
        self.deliver()
        del self.open[100]  # Closing the parent takes out all of them.
        self.refresh()
        self.assertEqual(self.groups(), [[1], [2], [3]])
        self.plan(planned(1, 2))
        self.assertEqual(self.groups(), [[1], [2], [3]])

    def test_the_parent_issue_says_what_is_approved_and_in_public_only_what_the_issues_say(self):
        self.show(replace(issue(1), title='Ask @octo <!-- forge-group x -->'), issue(2))
        self.plan(planned(1, 2, goal='Hidden goal', done_when=['Hidden\n# proof'], needs=['postgres'], risk='high'))
        payload = self.rows()[0][1]
        self.assertEqual(payload['title'], 'Hidden goal')
        for text in ('- Hidden # proof', 'Risk: high', 'postgres', '- #2 Title 2'):
            self.assertIn(text, payload['body'])
        self.assertEqual((payload['body'].count('<'), '@octo' in payload['body']), (1, False))
        self.refresh(public=True)
        payload = self.rows()[0][1] if self.rows()[0][1]['subject'] == 'parent' else self.rows()[-1][1]
        text = payload['title'] + payload['body']
        for hidden in ('Hidden', 'postgres', 'high'):
            self.assertNotIn(hidden, text)
        self.assertIn('Title 2', payload['title'])


if __name__ == '__main__':
    unittest.main()
