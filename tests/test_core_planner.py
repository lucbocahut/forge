"""When a planner runs, what its plan may change, and what GitHub shows of it."""
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from forge.core import planner, types as t, work
from forge.core.people import Actor
from forge.core.planner import Open
from forge.core.store import CoreStore
from forge.store.db import StoreError

REPO = 7
PLANNER = t.Template('planner', 'Plan.', ('issues',), 'read', 'none', ('git',), (), 'any', 20, 'plan', 'h')
WRITER = Actor('octo', 'github', 'User', 'write')
LATER = 10_000
RUN = t.Run('r', None, 1, 'planner', 'h', 'one', None, 'a', 'a', '', 'f', 'ended', 1, 20)


def issue(number, body=None, **values):
    return Open(number, f'Title {number}', f'Body {number}' if body is None else body, values.pop('changed_at', 0), **values)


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
            db.execute("INSERT INTO operator_identities VALUES('42',42,'octo',1,1)")

    def on_a_mac(self):
        self.sql("INSERT INTO configuration VALUES('mac_runner',?,1,1,'{\"id\":2}',NULL,1)", str(REPO))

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

    def due(self, now=None, **values):
        waiting = self.read(planner.plannable, REPO, list(self.open.values()))
        now = self.clock if now is None else now
        ready = planner.due(waiting, self.read(work.planner_runs, REPO, 0), **{**dict(now=now, minutes=20), **values})
        return tuple(i.number for i in waiting) if ready else ()

    def show(self, *issues):
        self.open.update({i.number: i for i in issues})

    def change(self, number, **values):
        self.open[number] = replace(self.open[number], **values)

    def run_planner(self, *plan, ending='done', minutes=5, public=False, **values):
        self.slots += 1
        given = self.read(planner.plannable, REPO, list(self.open.values()))
        run = self.do(work.start_run, None, version=None, template=PLANNER, provider='one', model=None, input_oid='a', base_oid='a',
                      container=f'c{self.slots}', slot=f's{self.slots}', repository_id=REPO, saw=planner.saw(given, public))
        self.do(work.end_run, run.id, fence=run.fence, ending=ending, minutes=minutes,
                result=t.Result('done', 'Planned.', works=plan) if ending == 'done' else None, **values)
        self.do(work.release, run.id)

    def refresh(self, **values):
        return tuple(i.number for i in self.do(planner.refresh, REPO, **{**dict(
            issues=list(self.open.values()), read_at=self.clock, base_branch='main', public=False), **values}))

    def plan(self, *plan):
        self.run_planner(*plan)
        return self.refresh()

    def only(self, *numbers):
        return next(w for w in self.works() if [i.number for i in w.issues] == list(numbers))

    def approve(self, *numbers):
        item = self.only(*numbers)
        self.do(work.approve, item.id, scope_hash=item.scope_hash, actor=WRITER, labeled_at=2, edited_at=1)
        return item.id

    def alone(self, number):
        return self.do(planner.alone, REPO, number, issues=list(self.open.values()), base_branch='main')

    def effects(self, status='intended'):
        return self.sql("SELECT id FROM effects WHERE kind='issue' AND status=? ORDER BY rowid", status)

    def sql(self, statement, *values):
        with self.store.write() as db:
            return [row[0] for row in db.execute(statement, values)]

    def deliver(self, parent=100, public=False):
        """What the engine does: send each one, and see the result in the next listing."""
        sent = []
        for effect in self.effects():
            wanted = self.do(planner.claim, effect, public=public)
            if wanted is None:
                continue
            sent.append(wanted['do'])
            if wanted['do'] == 'create':
                self.show(Open(parent, wanted['title'], wanted['body'], self.clock, has_below=True, by_forge=True, created_at=self.clock))
                self.do(planner.created, self.sql('SELECT work_id FROM effects WHERE id=?', effect)[0], parent)
                continue
            if wanted['do'] == 'link':
                self.change(wanted['issue'], parent=wanted['parent'])
            else:
                del self.open[wanted['parent']]
            self.sql("UPDATE effects SET status='confirmed',updated_at=? WHERE id=?", self.clock, effect)
        self.clock += 2 * planner.SETTLED_SECONDS
        return sent

    def group(self, *numbers, **values):
        self.show(*map(issue, numbers))
        self.plan(planned(*numbers, **values))
        self.assertEqual(self.deliver(), ['create', *['link'] * len(numbers)])
        self.refresh()

    # When

    def test_a_burst_of_issues_becomes_one_run(self):
        self.assertEqual(self.due(), ())
        self.show(issue(1, changed_at=LATER - 700), issue(2, changed_at=LATER - 100))
        self.assertEqual(self.due(), ())
        self.assertEqual(self.due(LATER + 500), (1, 2))
        self.plan(planned(1, 2))
        self.assertEqual(self.due(LATER + 5000), ())
        self.show(issue(3, changed_at=LATER))
        self.assertEqual(self.due(LATER + 5000), (3,))

    def test_a_planner_gets_only_what_is_in_no_work_and_no_group(self):
        copied = issue(5, body='Mine ' + planner.marker('x'))
        self.show(issue(1), issue(2, labels=('hold',)), issue(3, parent=50), issue(50, has_below=True), issue(4), copied)
        self.assertEqual(self.due(), (1, 4, 5))
        self.plan(planned(4))
        self.assertEqual(self.refresh(), (1, 5))

    def test_one_run_at_a_time_and_a_daily_limit(self):
        self.show(issue(1), issue(2))
        self.assertEqual(self.due(minutes_a_day=19), ())
        self.plan(planned(1))
        later = self.clock + 700
        self.assertEqual((self.due(later, minutes_a_day=24), self.due(later, minutes_a_day=25)), ((), (2,)))
        self.do(work.start_run, None, version=None, template=PLANNER, provider='one', model=None, input_oid='a', base_oid='a',
                container='x', slot='x', repository_id=REPO)
        self.assertEqual(self.due(later), ())

    def test_an_issue_that_is_left_out_gets_one_more_run_and_then_a_work_of_one(self):
        for ending, values in (('done', {}), ('failed', dict(fault='provider'))):
            with self.subTest(ending):
                self.open = {}
                number = 10 + self.slots
                self.show(issue(number))
                self.run_planner(ending=ending, **values)
                self.assertEqual(self.refresh(), (number,))
                self.assertEqual((self.due(), self.due(self.clock + 700)), ((), (number,)))
                self.run_planner(ending=ending, **values)
                self.assertEqual(self.refresh(), ())
                self.assertEqual(self.only(number).goal, f'Title {number}')

    # What a plan may change

    def test_a_plan_makes_planned_works(self):
        self.on_a_mac()
        self.show(issue(1), issue(2), issue(3))
        self.assertEqual(self.plan(planned(1, 2, needs=['mac', 'postgres'], risk='high')), (3,))
        [item] = self.works()
        self.assertEqual((item.goal, item.done_when, item.needs, item.risk, item.approved, item.state),
                         ('Goal (1, 2)', ('It works',), ('mac',), 'high', False, 'planned'))

    def test_a_bad_plan_makes_nothing(self):
        self.show(*map(issue, range(1, 12)), issue(12, labels=('hold',)))
        for plan in ([planned(1, 99)], [planned(3), planned(12)], [planned(1), planned(1, 2)], [planned(1, 1)],
                     [planned(*range(1, 10))], [planned()]):
            with self.store.write() as db:
                waiting = planner.plannable(db, REPO, list(self.open.values()))
                run = replace(RUN, saw=planner.saw(waiting, False), result=t.Result('done', '', works=tuple(plan)))
                self.assertEqual(planner.apply(db, REPO, run, waiting, public=False, base_branch='main', now=1), ())
            self.assertEqual(self.works(), [])

    def test_what_changed_while_the_planner_ran_waits_for_the_next_run(self):
        self.show(*map(issue, range(1, 9)))
        self.run_planner(planned(1, 2), planned(3, 4), planned(5, 6), planned(7), planned(8))
        self.show(issue(1, 'Edited'), issue(3, labels=('hold',)))
        del self.open[5]
        self.do(work.approve, self.alone(7), scope_hash=self.only(7).scope_hash, actor=WRITER, labeled_at=2, edited_at=1)
        self.assertEqual(self.refresh(), (1, 2, 4, 6))
        self.assertEqual(self.groups(), [[7], [8]])

    def test_what_a_person_dropped_is_not_planned_again_until_its_text_changes(self):
        self.show(issue(1), issue(2))
        self.plan(planned(1, 2))
        item = self.only(1, 2)
        self.do(work.drop, item.id, version=item.version, why='No')
        self.assertEqual((self.refresh(), self.works()), ((), []))
        self.show(issue(1, 'Other'))
        self.assertEqual(self.refresh(), (1,))

    # One issue

    def test_ready_needs_no_plan(self):
        self.show(issue(1), issue(2), issue(3))
        key = self.alone(1)
        self.assertEqual((self.only(1).goal, self.only(1).id, self.alone(1)), ('Title 1', key, key))

    def test_a_work_of_one_is_what_its_issue_says(self):
        self.show(issue(1), issue(2, ''), issue(3), issue(4))
        self.plan(planned(1, goal='Something else', done_when=['Other'], risk='high'), planned(2), planned(3, 4))
        self.assertEqual([(w.goal, w.done_when, w.risk) for w in (self.only(1), self.only(2))],
                         [('Title 1', ('Body 1',), 'high'), ('Title 2', (), 'normal')])
        self.show(replace(self.open[1], title='New title', body='New text'))
        with self.store.write() as db:  # The engine may read the issue first.
            work.observe_issue(db, REPO, 1, title='New title', body='New text', closed=False, now=self.clock)
        self.alone(1)
        self.assertEqual((self.only(1).goal, self.only(1).done_when), ('New title', ('New text',)))
        self.change(4, labels=('hold',))
        self.refresh()
        self.assertEqual((self.only(3).goal, self.only(3).done_when), ('Title 3', ('Body 3',)))

    def test_the_project_and_not_the_plan_decides_about_a_mac_build(self):
        self.show(*map(issue, range(1, 5)))
        self.plan(planned(1, needs=['mac', 'postgres', 'network']), planned(3, 4, needs=['redis', 'mac']))
        self.assertEqual([self.only(*numbers).needs for numbers in ((1,), (3, 4))], [(), ()])
        self.on_a_mac()
        self.assertEqual(self.alone(2), self.only(2).id)
        self.assertEqual((self.only(2).needs, 'mac' in self.only(2).required), (('mac',), True))

    def test_a_work_of_one_follows_its_issue_until_it_is_approved(self):
        self.on_a_mac()
        self.show(issue(1))
        self.plan(planned(1, needs=['mac', 'postgres']))
        old = self.only(1)
        self.show(issue(1, 'Second'))
        self.assertEqual(self.alone(1), old.id)
        self.assertEqual((self.only(1).issues[0].body, self.only(1).needs), ('Second', ('mac',)))
        self.show(issue(1, 'Third'))
        self.refresh()
        self.assertEqual(self.only(1).issues[0].body, 'Third')
        with self.assertRaises(StoreError):
            self.do(work.approve, old.id, scope_hash=old.scope_hash, actor=WRITER, labeled_at=2, edited_at=1)
        self.approve(1)
        self.show(issue(1, 'Fourth'))
        self.refresh()
        self.assertEqual(self.only(1).issues[0].body, 'Third')

    def test_ready_on_one_issue_of_a_group_starts_nothing(self):
        self.show(issue(1), issue(2))
        self.plan(planned(1, 2))
        self.change(1, labels=('ready',))
        text = 'Issue #1 is part of this group. Set ready on the group, or take the issue out of it.'
        for _ in range(2):  # Before and after GitHub has the group.
            self.assertIsNone(self.alone(1))
            item = self.only(1, 2)
            self.assertEqual((item.why, item.state, item.approval), (text, 'planned', None))
            self.refresh()
            self.assertIsNone(self.alone(1))
            self.assertEqual(self.only(1, 2), item)  # Said once.
            self.deliver()
        self.change(1, labels=())
        self.refresh()
        self.assertIsNone(self.only(1, 2).why)
        self.change(1, parent=None, labels=('ready',))
        self.refresh()
        self.assertEqual((self.alone(1), self.groups()), (self.only(1).id, [[1], [2]]))
        self.show(issue(8, has_below=True), issue(9, parent=8))
        self.assertIsNone(self.alone(9))  # In a group that a person made.

    def test_every_path_takes_only_what_is_allowed_now(self):
        self.show(issue(1), issue(2), issue(3), issue(4), issue(5))
        self.plan(planned(1, 2), planned(3), planned(4))
        self.approve(4)
        self.assertEqual([self.alone(number) for number in (4, 99)], [None, None])
        self.change(3, labels=('hold',))
        self.assertIsNone(self.alone(3))
        self.change(1, labels=('hold',))
        self.refresh()
        self.assertEqual(self.groups(), [[2], [4]])  # 5 still waits for a planner.
        self.change(1, labels=())
        self.change(3, labels=())
        self.assertEqual(self.refresh(), (1, 3, 5))

    def test_a_group_on_github_leaves_out_what_is_on_hold(self):
        self.group(1, 2)
        self.change(1, labels=('hold',))
        self.refresh()
        self.assertEqual(self.groups(), [[2]])
        kept = self.only(2)
        self.change(2, labels=('hold',))
        self.refresh()
        item = self.only(2)
        self.assertEqual((item.id, item.state, item.why, self.effects()), (kept.id, 'planned', 'All its issues are on hold.', []))
        self.refresh()
        self.assertEqual(self.only(2), item)  # Said once.
        self.change(1, labels=())
        self.refresh()
        self.assertEqual((self.only(1).id, self.only(1).why, self.only(1).goal), (kept.id, None, self.open[100].title))
        self.change(2, labels=())
        self.refresh()
        self.assertEqual((self.groups(), self.only(1, 2).id), ([[1, 2]], kept.id))

    def test_ready_starts_nothing_once_the_creation_of_a_group_was_sent(self):
        self.show(issue(1), issue(2))
        self.plan(planned(1, 2))
        self.do(planner.claim, self.effects()[0], public=False)
        del self.open[2]
        self.refresh()
        self.assertEqual(self.groups(), [[1]])
        self.assertIsNone(self.alone(1))
        self.assertIn('Issue #1 is part of this group.', self.only(1).why)
        self.do(planner.created, self.only(1).id, 100)  # Its links are not made yet.
        self.assertIsNone(self.alone(1))

    def test_two_issues_with_the_marker_are_not_adopted(self):
        self.show(issue(1), issue(2))
        self.plan(planned(1, 2))
        body = self.do(planner.claim, self.effects()[0], public=False)['body']
        self.show(*(Open(number, 'Either', body, 0, by_forge=True, created_at=self.clock) for number in (100, 101)))
        self.refresh()
        self.assertIsNone(self.only(1, 2).problem)
        self.clock += planner.UNSURE_SECONDS
        self.refresh()
        self.assertTrue(self.only(1, 2).problem)
        del self.open[101]
        self.refresh()
        self.assertIsNone(self.only(1, 2).problem)

    # Groups on GitHub

    def test_a_group_is_created_once_and_then_github_says_what_it_is(self):
        self.group(1, 2, 3)
        before = self.only(1, 2, 3)
        self.assertEqual((before.goal, before.done_when), ('Goal (1, 2, 3)', ('It works',)))
        self.refresh()
        self.assertEqual((self.effects(), self.only(1, 2, 3)), ([], before))
        self.show(issue(4, parent=100), replace(self.open[1], parent=None), replace(self.open[2], body='New'))
        parent = self.open[100]
        self.show(replace(parent, title='Better', body=parent.body.replace('- It works', '- It is fast\n- It is <small>')))
        self.refresh(read_at=0)  # A listing from before the links were made says nothing.
        self.assertEqual(self.groups(), [[1, 2, 3]])
        self.assertEqual(self.refresh(), ())
        self.assertEqual(self.groups(), [[1], [2, 3, 4]])
        item = self.only(2, 3, 4)
        self.assertEqual((item.id, item.goal, item.done_when, item.issues[0].body),
                         (before.id, 'Better', ('It is fast', 'It is <small>'), 'New'))
        self.assertEqual(self.effects(), [])

    def test_a_group_that_a_person_closed_becomes_works_of_one(self):
        self.group(1, 2)
        del self.open[100]
        self.refresh()
        self.assertEqual(self.groups(), [[1], [2]])

    def test_an_issue_that_moves_to_another_group_moves_to_its_work(self):
        self.group(1, 2)
        self.show(issue(3), issue(4))
        self.plan(planned(3, 4))
        self.deliver(parent=200)
        self.change(1, parent=200)
        self.refresh()
        self.assertEqual(self.groups(), [[1, 3, 4], [2]])

    def test_a_group_that_a_person_approved_is_not_the_planners(self):
        self.group(1, 2, 3)
        item = self.only(1, 2, 3)
        self.do(work.approve, item.id, scope_hash=item.scope_hash, actor=WRITER, labeled_at=2, edited_at=1, parent=100, members=(1, 2, 3))
        item = self.only(1, 2, 3)
        self.change(1, parent=None)
        self.change(2, body='Edited')
        self.show(issue(4, parent=100))
        self.assertEqual((self.refresh(), self.only(1, 2, 3)), ((), item))
        self.do(work.observe_group, item.id, members=(2, 3, 4))
        item = self.only(2, 3)
        self.plan(planned(1))
        self.assertEqual((self.groups(), self.only(2, 3)), ([[1], [2, 3]], item))
        self.assertEqual(self.effects(), [])

    def test_a_finished_group_closes_its_parent_and_keeps_its_links(self):
        self.group(1, 2)
        item = self.only(1, 2)
        self.do(work.drop, item.id, version=item.version, why='No')
        self.refresh()
        self.assertEqual(self.deliver(), ['close'])
        self.refresh()
        self.assertEqual((self.effects(), self.open[1].parent), ([], 100))

    def test_an_unclear_creation_is_only_looked_for(self):
        self.show(issue(1), issue(2))
        self.plan(planned(1, 2))
        create, *links = self.effects()
        self.assertIsNone(self.do(planner.claim, links[0], public=False))  # Not before its parent.
        body = self.do(planner.claim, create, public=False)['body']
        self.assertIsNone(self.do(planner.claim, create, public=False))
        now = self.clock
        self.show(Open(90, 'Copied', body, 0, created_at=now),  # Not written by Forge.
                  Open(91, 'Older', body, 0, by_forge=True, created_at=now - 100))  # Someone copied the marker into it.
        self.refresh()
        self.assertIsNone(self.only(1, 2).problem)
        self.clock += planner.UNSURE_SECONDS
        self.refresh()
        self.assertTrue(self.only(1, 2).problem)
        self.assertIsNone(self.do(planner.claim, create, public=False))
        self.show(Open(100, 'Late', body, 0, by_forge=True, created_at=now))
        self.refresh()
        self.assertIsNone(self.only(1, 2).problem)
        self.assertEqual(self.do(planner.claim, links[0], public=False)['parent'], 100)

    def test_an_unclear_link_is_never_sent_again(self):
        self.show(issue(1), issue(2), issue(3))
        self.plan(planned(1, 2, 3))
        create, *links = self.effects()
        wanted = self.do(planner.claim, create, public=False)
        self.show(Open(100, wanted['title'], wanted['body'], 0, has_below=True, by_forge=True, created_at=self.clock))
        self.do(planner.created, self.only(1, 2, 3).id, 100)
        for link in links:
            self.assertEqual(self.do(planner.claim, link, public=False)['do'], 'link')
        self.sql("UPDATE effects SET status='uncertain' WHERE id=?", links[0])
        for link in links:
            self.assertIsNone(self.do(planner.claim, link, public=False))
        self.change(2, parent=100)
        self.change(3, parent=100)
        self.refresh()
        self.assertEqual(self.groups(), [[1, 2, 3]])  # GitHub's lists may be behind.
        self.clock += 2 * planner.SETTLED_SECONDS
        self.refresh()
        self.assertEqual(self.groups(), [[1], [2, 3]])
        self.assertEqual((self.effects('refused'), self.effects('confirmed')), (links[:1], [create, *links[1:]]))

    def test_the_parent_says_what_a_person_approves_and_is_read_back(self):
        self.on_a_mac()
        self.show(replace(issue(1), title='Ask @octo <!-- forge-group x -->'), issue(2))
        done = ('Ask @octo', 'It is <small> # proof')
        self.plan(planned(1, 2, goal='The goal', done_when=['Ask @octo', 'It is <small>\n# proof'], needs=['mac', 'postgres'], risk='high'))
        self.deliver()
        parent = self.open[100]
        self.assertEqual((parent.title, parent.body.count('<'), '@octo' in parent.body), ('The goal', 1, False))
        for text in ('Risk: high. Needs: mac.', '- #2 Title 2'):
            self.assertIn(text, parent.body)

        def read(body):
            self.change(100, body=body, title='Seen')
            self.refresh()
            self.assertEqual(self.only(1, 2).goal, 'Seen')
            return self.only(1, 2).done_when
        body = parent.body
        self.assertEqual(read(body), done)
        self.assertEqual(read(body.replace('\n', '\r\n')), done)
        self.assertEqual(read(body.replace('# proof', 'now')), ('Ask @octo', 'It is <small> now'))
        for other in (body.replace('Risk: high', 'Risk: low'), 'Only on phones.\n' + body, body + '\nOnly on phones.',
                      body.replace('# proof', '# proof\nOnly on phones.'), body.replace(planner.DONE_WHEN, 'Ready if')):
            [whole] = read(other)
            self.assertEqual(('Only on phones.' in whole, self.only(1, 2).id in whole), ('Only on phones.' in other, False))
            self.assertIn('Ask @octo', whole)
        self.assertEqual((read('Just this.'), read('')), (('Just this.',), ()))

    def test_a_plan_is_thrown_away_when_the_visibility_changed(self):
        self.show(issue(1), issue(2))
        self.run_planner(planned(1, 2))
        self.assertEqual((self.refresh(public=True), self.works()), ((1, 2), []))  # Before the plan was used.
        self.run_planner(planned(1, 2), public=True)
        self.assertEqual(self.refresh(public=True), ())
        self.assertEqual(self.deliver(public=False), [])  # Right before it was sent.
        self.assertEqual((self.works(), self.effects(), self.refresh()), ([], [], (1, 2)))
        self.run_planner(planned(1, 2))
        self.refresh()
        self.assertEqual(self.deliver(), ['create', 'link', 'link'])

    def test_a_visibility_that_changed_and_came_back_still_throws_the_plan_away(self):
        self.show(issue(1), issue(2))
        self.run_planner(planned(1, 2), public=True)
        self.refresh(public=True)
        self.show(replace(self.open[1], title='Confidential'))
        self.assertEqual((self.refresh(public=False), self.works()), ((1, 2), []))
        self.show(issue(1))
        self.refresh(public=True)
        self.assertEqual((self.deliver(public=True), self.effects()), ([], []))
        self.run_planner(planned(1, 2), public=True)
        self.refresh(public=True)
        self.do(planner.observe_visibility, REPO, public=False)  # What the engine calls before it reads any text.
        self.assertEqual((self.works(), self.effects()), ([], []))


if __name__ == '__main__':
    unittest.main()
