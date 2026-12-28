"""The rules of a Work: who approves, what counts, and what never happens twice."""
from dataclasses import asdict, replace
from pathlib import Path
import json
import sqlite3
import tempfile
import unittest

from forge.core import setup_issue, types as t, work
from forge.core.board import board
from forge.core.people import Actor
from forge.core.recovery import after
from forge.core.store import CoreStore
from forge.core.types import WaitNext
from forge.store.canonical import _json
from forge.store.db import StoreError

REPO = 7
BUILDER = t.Template('builder', 'Build it.', (), 'write', 'packages', (), (), 'any', 60, 'change', 'h1')
REVIEWER = t.Template('reviewer', 'Judge it.', (), 'read', 'packages', (), (), 'other', 20, 'verdict', 'h2')
SECURITY = replace(REVIEWER, name='security', returns='security')
PLANNER = replace(REVIEWER, name='planner', returns='plan', model='any')
OPERATOR = Actor('octo', 'operator')
WRITER = Actor('octo', 'github', 'User', 'write')
DONE = t.Result('done', 'Finished.')
SAID = {'pass': replace(DONE, verdict='pass'),
        'changes': replace(DONE, verdict='changes', findings=(t.Finding('a.py', 1, 'Wrong.'),)),
        'ask': replace(DONE, verdict='pass', concern=t.Concern('It touches sign-in.', areas=('access',)))}


def oid(letter):
    return letter * 40


def question(*actions, value=None):
    return t.Question('want', 'About', 'Which one?',
                      tuple(t.Answer(do, do, 'Then.', do, value) for do in (actions or ('resume', 'drop'))), 'It waits.')


class WorkTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = CoreStore.create(Path(temporary.name).resolve())
        self.clock, self.slots = 1000.0, 0
        with self.store.write() as db:
            db.execute("INSERT INTO repositories VALUES(?,'owner/project',1)", (REPO,))
            db.execute("INSERT INTO operator_identities VALUES('42',42,'octo',1,1)")

    # One call is one transaction, as the engine does it.
    def do(self, operation, *args, **values):
        self.clock += 1
        if operation not in (work.mark_running, work.set_problem, work.clear_problem):
            values.setdefault('now', self.clock)
        with self.store.write() as db:
            return operation(db, *args, **values)

    def refused(self, code, operation, *args, **values):
        before = self.snapshot()
        with self.assertRaises(StoreError) as caught:
            self.do(operation, *args, **values)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(self.snapshot(), before)

    def snapshot(self):
        with self.store.read_snapshot() as db:
            return work.snapshot(db)

    def get(self, key):
        with self.store.read_snapshot() as db:
            return work.get(db, key)

    def sql(self, statement, *values):
        with self.store.write() as db:
            return [tuple(row) for row in db.execute(statement, values)]

    def illegal(self, statement, *values):
        with self.assertRaises(sqlite3.IntegrityError):
            self.sql(statement, *values)

    def propose(self, *numbers, **values):
        return self.do(work.propose, issues=[(n, f'Title {n}', f'Body {n}') for n in numbers or (1,)],
                       **{**dict(repository_id=REPO, goal='Alerts work', done_when=['An alert arrives'], risk='normal', needs=[],
                                 base_branch='main'), **values})

    def label(self, key, **values):
        return dict(scope_hash=self.get(key).scope_hash, actor=WRITER, labeled_at=20, edited_at=10, **values)

    def approved(self, *numbers, **values):
        key = self.propose(*numbers, **values)
        self.do(work.approve, key, **self.label(key))
        return key

    def start(self, key, template=BUILDER, provider='one', **values):
        self.slots += 1
        item = self.get(key) if key else None
        head = item and item.head_oid
        return self.do(work.start_run, key, **{**dict(
            version=item and item.version, template=template, provider=provider, model=None, input_oid=head or oid('0'),
            base_oid=item and item.base_oid or oid('b'), container=f'c{self.slots}', slot=f's{self.slots}'), **values})

    def end(self, run, ending='done', free=True, **values):
        if ending == 'done':
            values.setdefault('result', DONE)
        ended = self.do(work.end_run, run.id, **{**dict(fence=run.fence, ending=ending, minutes=5), **values})
        if free:
            self.do(work.release, run.id)
        return ended

    def no_start(self, code, key, *template, **values):
        before = self.snapshot()
        with self.assertRaises(StoreError) as caught:
            self.start(key, *template, **values)
        self.assertEqual((caught.exception.code, self.snapshot()), (code, before))

    def receipt(self, run, head, **values):
        self.sql("INSERT INTO publication_intents VALUES(?,?,?,?,'{}',?,'{}','{}','{}','confirmed',NULL,1,1,1)",
                 'intent-' + run.id, run.id, run.work_id, run.fence, 'd' * 64)
        self.sql('INSERT INTO publication_receipts VALUES(?,?,1)', 'intent-' + run.id,
                 _json({**dict(repository_id=REPO, branch='forge/1', pull_number=5, head_oid=head), **values}))

    def publish(self, key, head, **values):
        return {**dict(version=self.get(key).version, branch='forge/1', pull_number=5, head_oid=head, base_oid=oid('b'),
                       base_ref='main'), **values}

    def built(self, key, head=oid('a')):
        """The worker's commit is never the one GitHub signs."""
        run = self.start(key)
        self.end(run, output_oid=oid('9'))
        self.receipt(run, head)
        self.do(work.published, key, **self.publish(key, head))
        return key

    def judge(self, key, name, verdict='pass'):
        run = self.start(key, REVIEWER if name == 'review' else SECURITY, 'two')
        self.end(run, result=SAID[verdict])
        self.assertTrue(self.record(run, name))
        return run

    def record(self, run, name, **values):
        return self.do(work.record_check, run.work_id, name, commit_oid=run.input_oid, base_oid=run.base_oid,
                       scope_hash=run.scope_hash, source=(run.ordinal,), run_id=run.id, **values)

    def github(self, key, verdict='pass', number=1, attempt=1, name='tests'):
        item = self.get(key)
        return self.do(work.record_check, key, name, commit_oid=item.head_oid, base_oid=item.base_oid,
                       scope_hash=item.scope_hash, verdict=verdict, source=(900 + number, number, attempt))

    def ready_to_merge(self, **values):
        key = self.built(self.approved(**values))
        self.github(key)
        self.judge(key, 'review')
        self.judge(key, 'security')
        return key

    def ready_to_merge_both(self):
        key = self.built(self.approved(1, 2))
        self.github(key)
        self.judge(key, 'review')
        self.judge(key, 'security')
        return key

    def may_merge(self, key):
        return work.may_merge(self.get(key), self.snapshot().checks)

    def edit(self, number, text, closed=False):
        return self.do(work.observe_issue, REPO, number, title=f'Title {number}', body=text, closed=closed)

    def ask(self, key, *actions, **values):
        return self.do(work.ask, key, self.about(key, question(*actions, **values)), version=self.get(key).version)

    def about(self, key, asked, *numbers):
        """The question, with the changed texts it shows: all of them, or only these."""
        if not {'use_new_text', 'keep_text'} & {item.do for item in asked.answers}:
            return asked
        return replace(asked, issue_texts=tuple(
            (issue.number, issue.latest_title, issue.latest_body, issue.latest_hash)
            for issue in self.get(key).issues if issue.changed and (not numbers or issue.number in numbers)))

    def merge(self, key, person_type='User', **values):
        return self.do(work.merged, key, **{**dict(pull_number=5, head_oid=oid('a'), merge_oid=oid('e'),
                                                   actor=Actor('octo', 'github', person_type)), **values})

    def status(self, *names):
        for name in names:
            self.sql('UPDATE effects SET status=?', name)

    def merge_intent(self, key, name='merge:1'):
        item = self.get(key)
        return self.do(work.intend, key, key=name, kind='merge', payload=dict(head_oid=item.head_oid, base_oid=item.base_oid))

    def answer(self, key, do, *others, value=None, about='work'):
        asked = replace(question(do, *(others or ('drop',)), value=value), subject=about if about == 'work' else 'run:' + about.id)
        shown = self.do(work.ask, key, self.about(key, asked), version=self.get(key).version)
        return self.do(work.answer, key, ask_id=shown, answer_id=do, actor=OPERATOR)

    def moves(self, key):
        return self.sql('SELECT from_state,to_state FROM moves WHERE work_id=? ORDER BY sequence', key)

    # From issue to merge

    def test_one_work_from_issue_to_merge(self):
        key = self.ready_to_merge()
        self.assertTrue(self.may_merge(key))
        self.merge_intent(key)
        self.assertFalse(self.merge(key, 'Bot'))  # Intended, but not sent by Forge.
        self.do(work.clear_problem, work.FOREIGN_MERGE + key)
        self.sql("UPDATE effects SET status='sent'")
        self.assertTrue(self.merge(key, 'Bot'))
        self.assertEqual((self.get(key).state, self.get(key).outcome, self.get(key).minutes_used), ('finished', 'merged', 15))
        self.assertEqual(self.moves(key), [(None, 'planned'), ('planned', 'building'), ('building', 'checking'),
                                           ('checking', 'finished')])
        self.assertEqual([run.template for run in self.snapshot().runs], ['security', 'reviewer', 'builder'])
        self.propose(1)  # The issue is free again.

    # Approval

    def test_only_a_person_with_write_access_approves(self):
        key = self.propose()
        label = self.label(key)
        for wrong in (dict(type='Bot'), dict(permission='read'), dict(login='')):
            self.refused('not_a_person', work.approve, key, **{**label, 'actor': replace(WRITER, **wrong)})
        self.refused('edited_after_ready', work.approve, key, **{**label, 'edited_at': 20})
        self.refused('stale', work.approve, key, **{**label, 'scope_hash': '0' * 64})
        self.refused('not_approved', work.start_run, key, version=1, template=BUILDER, provider='one', model=None,
                     input_oid=oid('0'), base_oid=oid('b'), container='c', slot='s')
        self.do(work.approve, key, **label)
        self.assertEqual(self.get(key).approval.source, 'ready')

    def setup_plan(self, **changes):
        binding = dict(intent_digest='a' * 64, repository={'id': REPO, 'name': 'owner/project'}, number=None,
                       started_at=1, setup_id='setup-1', generation='g1')
        issue = {'binding': binding, 'number': 1, 'base_branch': 'main'}
        plan = {'binding': dict(binding, number=1), 'phase': 'pending', **changes}
        self.sql('DELETE FROM configuration')
        self.sql("INSERT OR REPLACE INTO setup_instances VALUES('live','g1','active','','','{}',1)")
        for domain, value in (('installation_smoke_issue', issue), ('installation_smoke', plan)):
            self.sql('INSERT INTO configuration VALUES(?,?,1,1,?,NULL,1)', domain, 'g1', _json(value))
        return (1, setup_issue.TITLE, setup_issue.body(binding))

    def test_setup_approves_only_its_own_exact_issue(self):
        issue = self.setup_plan()
        plain = dict(goal=setup_issue.TITLE, done_when=[], risk='low')
        for changed in (dict(issues=[(1, issue[1], issue[2] + '!')]), dict(issues=[(2, *issue[1:])]),
                        dict(issues=[issue, (3, 'More', '')]), dict(goal='Something else'), dict(done_when=['More']),
                        dict(needs=['postgres']), dict(risk='normal'), dict(base_branch='release')):
            key = self.do(work.propose, **{**dict(repository_id=REPO, issues=[issue], needs=[], base_branch='main'),
                                           **plain, **changed})
            self.refused('not_setup_issue', work.approve_setup, key)
            self.do(work.drop, key, version=self.get(key).version, why='Next')
        key = self.do(work.propose, repository_id=REPO, issues=[issue], needs=[], base_branch='main', **plain)
        self.setup_plan(phase='complete')
        self.refused('not_setup_issue', work.approve_setup, key)
        self.setup_plan()
        self.do(work.approve_setup, key)
        self.assertEqual(self.get(key).approval.source, 'setup')
        self.start(key)

    # Planning

    def test_two_works_never_hold_one_issue(self):
        key = self.approved(1, 2)
        self.refused('issue_taken', work.propose, repository_id=REPO, issues=[(2, 'T', 'B')], goal='G', done_when=[],
                     risk='low', needs=[], base_branch='main')
        other = self.propose(3)
        self.illegal("UPDATE work_issues SET number=2 WHERE work_id=?", other)
        self.assertEqual([issue.number for issue in self.get(key).issues], [1, 2])

    def test_a_new_plan_regroups_only_what_nobody_approved(self):
        first, second = self.propose(1), self.propose(2, 3)
        self.assertEqual(self.propose(1, 2), first)
        self.assertEqual([issue.number for issue in self.get(second).issues], [3])
        self.assertEqual(self.propose(1, 2, 3), first)
        self.assertEqual(self.get(second).outcome, 'dropped')

    # Runs

    def test_one_live_run_until_its_container_is_gone(self):
        key = self.approved()
        run = self.start(key)
        with self.assertRaises(StoreError) as caught:
            self.start(key)
        self.assertEqual(caught.exception.code, 'run_live')
        self.illegal("INSERT INTO runs SELECT 'x',repository_id,work_id,2,returns,template,template_hash,provider,model,"
                     "input_oid,output_oid,base_oid,scope_hash,access_json,saw_json,'f2',0,minutes_reserved,log_ref,state,"
                     'ending,result_json,fault,minutes,tokens_json,started_at,ended_at FROM runs')
        self.illegal('UPDATE leases SET released_at=1')
        self.end(run, 'failed', free=False, fault='provider')
        with self.assertRaises(StoreError):
            self.start(key)
        self.do(work.release, run.id)
        self.assertEqual(self.start(key).ordinal, 2)

    def test_a_late_result_with_an_old_fence_changes_nothing(self):
        key = self.approved()
        run = self.start(key)
        self.assertTrue(self.do(work.mark_running, run.id, fence=run.fence, container_id='real'))
        self.end(run, 'stopped', output_oid=oid('8'))
        second = self.start(key)
        before = self.snapshot()
        self.assertFalse(self.do(work.end_run, run.id, fence=run.fence, ending='done', minutes=9, result=DONE, output_oid=oid('7')))
        self.assertFalse(self.do(work.end_run, second.id, fence=run.fence, ending='done', minutes=9, result=DONE, output_oid=oid('7')))
        self.assertFalse(self.do(work.mark_running, run.id, fence=run.fence, container_id='late'))
        self.assertEqual(self.snapshot(), before)
        self.illegal("UPDATE runs SET output_oid='x' WHERE id=?", run.id)
        self.illegal("UPDATE runs SET fence='x' WHERE id=?", second.id)

    def test_limits_are_kept(self):
        key = self.approved()
        self.end(self.start(key), 'failed', minutes=210)
        last = self.start(key)
        self.assertEqual(last.minutes_reserved, 30)
        self.end(last, 'failed', minutes=30)
        self.no_start('minutes_used_up', key)
        self.ask(key, 'more_minutes', 'drop', value=300)
        self.do(work.answer, key, ask_id=self.get(key).ask.id, answer_id='more_minutes', actor=OPERATOR)
        self.assertEqual(self.start(key).minutes_reserved, 60)
        self.illegal('UPDATE works SET minutes_used=0')

    def test_a_reviewer_judges_the_published_commit_and_never_its_own_provider(self):
        key = self.built(self.approved())
        for code, values in (('same_provider', dict(provider='one')), ('not_checking', dict(provider='two', input_oid=oid('9')))):
            with self.assertRaises(StoreError) as caught:
                self.start(key, REVIEWER, **values)
            self.assertEqual(caught.exception.code, code)

    def test_a_planner_runs_before_any_work_once_per_repository(self):
        run = self.start(None, PLANNER, repository_id=REPO)
        self.assertEqual((run.work_id, run.repository_id), (None, REPO))
        with self.assertRaises(StoreError):
            self.start(None, PLANNER, repository_id=REPO)
        with self.assertRaises(StoreError):
            self.start(None, BUILDER, repository_id=REPO)
        self.illegal("UPDATE runs SET work_id=NULL,returns='change'")
        self.illegal("INSERT INTO runs(id,repository_id,ordinal,returns,template,template_hash,provider,input_oid,base_oid,"
                     "scope_hash,access_json,fence,minutes_reserved,state,started_at) "
                     "VALUES('x',7,9,'change','b','h','p','i','b','','[]','f',1,'starting',1)")
        self.end(run, result=replace(DONE, works=({'issues': [1]},)))
        self.assertEqual(self.snapshot().runs[0].result.works, ({'issues': [1]},))
        self.assertEqual(self.snapshot().works, ())
        self.assertEqual(self.start(None, PLANNER, repository_id=REPO).ordinal, 2)

    # Publishing

    def test_publishing_needs_the_receipt_of_the_last_build(self):
        key = self.approved()
        run = self.start(key)
        self.end(run, output_oid=oid('9'))
        self.refused('not_published', work.published, key, **self.publish(key, oid('9')))
        self.receipt(run, oid('a'))
        self.refused('not_published', work.published, key, **self.publish(key, oid('c')))
        self.refused('not_published', work.published, key, **self.publish(key, oid('9')))
        for wrong in (dict(pull_number=6), dict(branch='forge/2')):
            self.refused('not_published', work.published, key, **self.publish(key, oid('a'), **wrong))
        self.do(work.published, key, **self.publish(key, oid('a')))
        seen = self.snapshot().runs[0]
        self.assertEqual((seen.output_oid, seen.published_oid), (oid('9'), oid('a')))

    def test_a_receipt_for_another_target_publishes_nothing(self):
        for wrong in (dict(repository_id=8), dict(pull_number=6, branch='forge/1')):
            key = self.approved()
            run = self.start(key)
            self.end(run, output_oid=oid('9'))
            self.receipt(run, oid('a'), **wrong)
            self.refused('not_published', work.published, key, **self.publish(key, oid('a')))
            self.do(work.drop, key, version=self.get(key).version, why='No')
        key = self.built(self.approved())
        self.github(key, 'changes')
        run = self.start(key)
        self.end(run, output_oid=oid('9'))
        self.receipt(run, oid('c'), pull_number=6)  # The Work already has another pull request.
        self.refused('not_published', work.published, key, **self.publish(key, oid('c'), pull_number=6))

    # Checks

    def test_a_rerun_turns_a_pass_into_a_failure(self):
        key = self.ready_to_merge()
        self.assertTrue(self.github(key, 'pending', attempt=2))
        self.assertFalse(self.may_merge(key))
        self.assertTrue(self.github(key, 'changes', attempt=2))
        self.assertFalse(self.may_merge(key))

    def test_an_older_check_never_replaces_a_newer_one(self):
        key = self.ready_to_merge()
        self.assertTrue(self.github(key, 'changes', number=10))
        for number, attempt, verdict in ((9, 5, 'pass'), (10, 1, 'pending'), (10, 1, 'pass')):
            self.assertFalse(self.github(key, verdict, number=number, attempt=attempt))
        self.assertFalse(self.may_merge(key))

    def test_a_verdict_needs_the_run_that_gave_it(self):
        key = self.built(self.approved())
        item, builder = self.get(key), self.snapshot().runs[0]
        exact = dict(commit_oid=item.head_oid, base_oid=item.base_oid, scope_hash=item.scope_hash)
        self.refused('invalid_check', work.record_check, key, 'review', **exact, source=(1,), run_id=builder.id)
        self.refused('invalid_check', work.record_check, key, 'review', **exact, source=(1, 1, 1))
        security = self.judge(key, 'security')
        self.refused('invalid_check', work.record_check, key, 'review', **exact, source=(2,), run_id=security.id)

    def test_merge_rule(self):
        key = self.ready_to_merge()
        item, checks = self.get(key), self.snapshot().checks
        self.assertTrue(work.may_merge(item, checks))
        for change in (dict(head_oid=oid('c')), dict(base_oid=oid('c')), dict(scope_hash='0' * 64), dict(approval=None),
                       dict(problem='Broken'), dict(ask=question()), dict(state='building'), dict(required=('tests', 'review', 'security', 'mac')), dict(github_tests=0),
                       dict(issues=(replace(item.issues[0], latest_hash='new'),))):
            self.assertFalse(work.may_merge(replace(item, **change), checks), change)
        for index, check in enumerate(checks):
            others = checks[:index] + checks[index + 1:]
            self.assertFalse(work.may_merge(item, others))
            for verdict in ('pending', 'changes', 'ask'):
                self.assertFalse(work.may_merge(item, (*others, replace(check, verdict=verdict))))

    def test_only_a_person_can_say_that_a_project_has_no_tests_any_more(self):
        key, version = self.approved(), self.snapshot().version
        for present, required in ((False, ('review', 'security')), (True, ('tests', 'review', 'security')), (False, ('tests', 'review', 'security'))):
            with self.store.write() as db:
                work.know_github_tests(db, REPO, present=present, commit_oid=oid('a'))
            self.assertEqual(self.get(key).required, required)
        self.assertGreater(self.snapshot().version, version)
        self.illegal('UPDATE github_tests SET present=0')
        self.sql('UPDATE repositories SET enabled=1')  # Nothing changed.
        self.assertEqual(self.get(key).github_tests, 1)
        self.sql('UPDATE repositories SET enabled=0')
        self.assertEqual((self.get(key).github_tests, self.get(key).required), (None, ('tests', 'review', 'security')))

    def test_a_new_base_needs_new_checks(self):
        key = self.ready_to_merge()
        self.do(work.published, key, **{**self.publish(key, oid('a')), 'base_oid': oid('d')})
        self.assertEqual(self.get(key).state, 'checking')
        self.assertFalse(self.may_merge(key))

    # Questions

    def test_a_stale_answer_is_refused(self):
        key = self.approved()
        first = self.ask(key)
        second = self.ask(key)
        self.refused('question_stale', work.answer, key, ask_id=first, answer_id='resume', actor=OPERATOR)
        self.refused('answer_unknown', work.answer, key, ask_id=second, answer_id='other', actor=OPERATOR)
        self.refused('not_a_person', work.answer, key, ask_id=second, answer_id='resume', actor=Actor('app', 'github', 'Bot', 'admin'))
        self.do(work.answer, key, ask_id=second, answer_id='resume', actor=OPERATOR)
        self.assertEqual(self.get(key).state, 'planned')
        self.refused('question_stale', work.answer, key, ask_id=second, answer_id='resume', actor=OPERATOR)

    def test_a_yes_to_a_risk_counts_for_that_commit_only(self):
        key = self.built(self.approved())
        self.github(key)
        self.judge(key, 'review')
        with self.assertRaises(StoreError):
            self.ask(key, 'accept_risk', 'drop')
        self.judge(key, 'security', 'ask')
        self.assertFalse(self.may_merge(key))
        self.ask(key, 'accept_risk', 'drop')
        self.do(work.answer, key, ask_id=self.get(key).ask.id, answer_id='accept_risk', actor=OPERATOR)
        self.assertTrue(self.may_merge(key))
        self.no_start('already_judged', key, SECURITY, 'two')  # Nobody asks again for a kinder verdict.

    def test_try_again_and_more_access(self):
        key = self.approved()
        self.end(self.start(key), 'failed')
        self.ask(key, 'retry', 'drop')
        self.do(work.answer, key, ask_id=self.get(key).ask.id, answer_id='retry', actor=OPERATOR)
        self.assertEqual((self.get(key).builds_used, self.get(key).minutes_used), (0, 5))
        old = self.get(key).scope_hash
        self.ask(key, 'allow_access', 'drop', value=['mac'])
        self.do(work.answer, key, ask_id=self.get(key).ask.id, answer_id='allow_access', actor=OPERATOR)
        item = self.get(key)
        self.assertTrue(item.approved and item.scope_hash != old and 'mac' in item.required)

    def test_every_answer_is_kept_once_as_a_decision(self):
        key, other = self.approved(1), self.approved(2)
        self.ask(key)
        about = replace(question(), question='Which colour?', subject='run:r1')
        shown = self.do(work.ask, key, about, version=self.get(key).version)  # Replaces the first: that one was never answered.
        self.assertEqual((self.get(key).ask.subject, self.get(key).decisions), ('run:r1', ()))
        self.do(work.answer, key, ask_id=shown, answer_id='resume', actor=OPERATOR)
        first = t.Decision('run:r1', 'want', 'Which colour?', 'resume', 'resume', 'octo', self.clock)
        self.refused('question_stale', work.answer, key, ask_id=shown, answer_id='drop', actor=OPERATOR)
        self.do(work.answer, key, ask_id=self.ask(key, 'retry', 'drop'), answer_id='drop', actor=OPERATOR)
        last = t.Decision('work', 'want', 'Which one?', 'drop', 'drop', 'octo', self.clock)
        self.assertEqual({item.id: item.decisions for item in self.snapshot().works}, {key: (first, last), other: ()})
        self.illegal('DELETE FROM decisions')
        self.illegal("UPDATE decisions SET answer='other'")
        self.illegal("INSERT INTO decisions(question_id,work_id,subject,kind,question,answer,action,actor,at) "
                     "SELECT question_id,work_id,subject,kind,question,answer,action,actor,at FROM decisions LIMIT 1")

    def test_a_question_closed_without_an_answer_is_no_decision(self):
        key = self.approved()
        self.edit(1, 'Second')
        self.ask(key, 'use_new_text', 'keep_text')
        self.edit(1, 'Body 1')
        self.assertEqual((self.get(key).state, self.get(key).decisions), ('planned', ()))
        self.ask(key)
        self.do(work.drop, key, version=self.get(key).version, why='No')
        self.assertEqual(self.get(key).decisions, ())

    def test_an_answer_and_its_decision_are_saved_together(self):
        key = self.approved()
        shown = self.ask(key)
        with self.assertRaises(RuntimeError), self.store.write() as db:
            work.answer(db, key, ask_id=shown, answer_id='resume', actor=OPERATOR, now=1)
            raise RuntimeError
        self.assertEqual((self.get(key).state, self.get(key).decisions), ('waiting', ()))

    def test_a_run_says_what_it_returns(self):
        key = self.built(self.approved())
        self.start(key, SECURITY, 'two')
        self.assertEqual([run.returns for run in self.snapshot().runs], ['security', 'change'])

    def test_a_new_scope_is_a_fresh_start(self):
        for do, value in (('use_new_text', None), ('allow_access', ['mac'])):
            with self.subTest(do):
                key = self.built(self.approved())
                self.sql('UPDATE works SET builds_used=3,mac_rounds=8 WHERE id=?', key)
                if do == 'use_new_text':
                    self.edit(1, 'Second')
                self.answer(key, do, value=value)
                item = self.get(key)
                self.assertEqual((item.builds_used, item.mac_rounds, item.minutes_used), (0, 0, 5))
                self.do(work.drop, key, version=item.version, why='No')

    def test_an_accepted_risk_stays_accepted_on_a_new_base(self):
        def judged(key, base, *areas):
            self.do(work.published, key, **self.publish(key, oid('a'), base_oid=oid(base)))
            run = self.start(key, SECURITY, 'two')
            self.end(run, result=replace(SAID['ask'], concern=t.Concern('It touches this.', areas=areas)))
            self.record(run, 'security')
            return next(c.verdict for c in self.snapshot().checks if c.name == 'security' and c.base_oid == oid(base))
        key = self.built(self.approved())
        self.assertEqual(judged(key, 'c', 'access', 'money'), 'ask')
        self.assertEqual(judged(key, 'd', 'access'), 'ask')  # Asked, but nobody said yes yet.
        self.answer(key, 'accept_risk')
        self.assertEqual(judged(key, 'e', 'access'), 'pass')
        self.assertEqual(judged(key, 'f', 'access', 'money'), 'pass')  # Both were still open, and shown.
        self.assertEqual(judged(key, '0', 'access', 'network'), 'ask')
        self.assertEqual(judged(key, '1'), 'ask')  # Nothing named is nothing accepted.
        self.github(key, 'changes')
        run = self.start(key)
        self.end(run, output_oid=oid('9'))
        self.receipt(run, oid('2'))
        self.do(work.published, key, **self.publish(key, oid('2')))
        run = self.judge(key, 'security', 'ask')
        self.assertEqual([c.verdict for c in self.snapshot().checks if c.run_id == run.id], ['ask'])

    def judged(self, key, base, result, template=SECURITY):
        """The same head, judged on this base -> the check."""
        self.do(work.published, key, **self.publish(key, oid('a'), base_oid=oid(base)))
        run, name = self.start(key, template, 'two'), 'security' if template is SECURITY else 'review'
        self.end(run, result=result)
        self.record(run, name)
        areas = next(r.result.concern and r.result.concern.areas for r in self.snapshot().runs if r.id == run.id)
        return next((c.verdict, areas) for c in self.snapshot().checks if c.run_id == run.id)

    def test_a_flagged_risk_stays_until_a_person_accepts_it(self):
        def flags(*areas, about='It touches this.'):
            return replace(SAID['ask'], concern=t.Concern(about, areas=areas))
        key = self.built(self.approved())
        vague = flags('access', about='')
        self.assertEqual(self.judged(key, 'c', vague), ('ask', ('access',)))
        self.assertEqual(self.judged(key, 'c', SAID['pass']), ('ask', ('access',)))  # The one repeat flags nothing.
        self.no_start('already_judged', key, SECURITY, 'two')
        self.assertEqual(self.judged(key, 'd', SAID['pass']), ('ask', ('access',)))  # The base moved.
        self.assertEqual(self.judged(key, 'e', flags('network')), ('ask', ('access', 'network')))
        self.answer(key, 'accept_risk')
        self.assertEqual(self.judged(key, 'f', SAID['pass']), ('pass', None))
        self.assertEqual(self.judged(key, '1', flags('access'))[0], 'pass')
        self.assertEqual(self.judged(key, '2', flags('access', 'deletion')), ('ask', ('deletion',)))  # Only what is new.
        # A risk without a name stays too, and a yes to one is no yes to the next.
        self.answer(key, 'accept_risk')
        self.assertEqual(self.judged(key, '3', flags()), ('ask', ('other',)))
        self.assertEqual(self.judged(key, '4', SAID['pass']), ('ask', ('other',)))
        self.assertEqual(self.judged(key, '5', flags('network')), ('ask', ('other',)))
        self.answer(key, 'accept_risk')
        self.assertEqual(self.judged(key, '6', SAID['pass']), ('pass', None))
        self.assertEqual(self.judged(key, '7', flags()), ('ask', ('other',)))

    def test_what_was_found_on_another_base_still_blocks_the_merge(self):
        risk = replace(SAID['ask'], concern=t.Concern('It touches this.', areas=('access',)))
        for template, found in ((SECURITY, risk), (SECURITY, SAID['changes']), (REVIEWER, SAID['changes'])):
            with self.subTest(template.name, verdict=found.verdict):
                key = self.built(self.approved())
                self.judged(key, 'c', SAID['pass'], REVIEWER)
                self.judged(key, 'c', SAID['pass'])
                self.github(key)
                self.assertTrue(self.may_merge(key))
                self.judged(key, 'd', found, template)
                self.do(work.published, key, **self.publish(key, oid('a'), base_oid=oid('c')))
                self.assertFalse(self.may_merge(key))
                self.refused('may_not_merge', work.intend, key, key='m', kind='merge',
                             payload=dict(head_oid=oid('a'), base_oid=oid('c')))
                if found is risk:
                    self.answer(key, 'accept_risk')
                    self.assertTrue(self.may_merge(key))  # An accepted risk holds nobody up, on any base.
                    self.judged(key, 'e', risk)
                    self.do(work.published, key, **self.publish(key, oid('a'), base_oid=oid('c')))
                    self.assertTrue(self.may_merge(key))
                else:
                    self.assertEqual(self.start(key).returns, 'change')  # It can be built again.
                    self.end(self.snapshot().runs[0], 'failed')
                self.do(work.drop, key, version=self.get(key).version, why='No')

    def test_a_vague_risk_on_another_base_is_judged_once_more(self):
        vague = replace(SAID['ask'], concern=t.Concern('', areas=('access',)))
        key = self.built(self.approved())
        self.judged(key, 'c', SAID['pass'])
        self.judged(key, 'd', vague)
        self.assertEqual(self.judged(key, 'c', vague)[0], 'ask')
        self.no_start('already_judged', key, SECURITY, 'two')

    def test_a_repeat_that_fails_takes_nothing_back(self):
        """A finished verdict stays while the same version is judged again."""
        vague = replace(SAID['ask'], concern=t.Concern('', areas=('access',)))
        key = self.built(self.approved())
        self.judged(key, 'c', SAID['pass'], REVIEWER)
        self.judged(key, 'c', SAID['pass'])
        self.github(key)
        self.judged(key, 'd', SAID['pass'], REVIEWER)
        self.github(key)
        self.judged(key, 'd', vague)
        repeat = self.start(key, SECURITY, 'two')
        self.assertFalse(self.record(repeat, 'security', verdict='pending'))
        seen = self.snapshot()
        self.assertEqual(work.standing(self.get(key), seen.checks)['security'].verdict, 'ask')
        self.assertEqual(board(seen)['works'][0]['checks']['security'], 'ask')
        available = t.Available((BUILDER, REVIEWER, SECURITY), ('one', 'two'))
        self.assertEqual(after(self.get(key), seen.runs, seen.checks, available), WaitNext('worker'))
        self.end(repeat, 'failed', fault='forge')
        seen = self.snapshot()
        self.assertEqual(after(self.get(key), seen.runs, seen.checks, available).template, SECURITY.name)
        self.do(work.published, key, **self.publish(key, oid('a'), base_oid=oid('c')))
        self.assertFalse(self.may_merge(key))
        self.assertEqual(self.judged(key, 'd', SAID['pass'])[0], 'ask')  # A finished repeat does count.

    def test_a_label_from_before_a_reset_does_not_count(self):
        self.sql("INSERT INTO repositories VALUES(8,'owner/other',1)")
        labeled = self.clock
        self.do(work.reset)
        for repository in (REPO, 8):
            key = self.propose(repository, repository_id=repository)
            known = dict(scope_hash=self.get(key).scope_hash, actor=WRITER, edited_at=None)
            self.refused('edited_after_ready', work.approve, key, labeled_at=labeled, **known)
            self.do(work.approve, key, labeled_at=self.clock + 1, **known)

    def test_changes_stay_for_that_commit(self):
        for template in (SECURITY, REVIEWER):
            with self.subTest(template.name):
                key = self.built(self.approved())
                self.assertEqual(self.judged(key, 'c', SAID['changes'], template)[0], 'changes')
                self.assertEqual(self.judged(key, 'd', SAID['pass'], template)[0], 'changes')
                self.assertEqual(self.judged(key, 'e', SAID['pass'], template)[0], 'changes')
                last = max(self.snapshot().checks, key=lambda check: check.at)
                self.assertEqual(last.findings, SAID['changes'].findings)
                self.do(work.drop, key, version=self.get(key).version, why='No')

    def test_an_answer_never_makes_an_approval(self):
        key = self.propose()
        for do, value in (('allow_access', ['mac']), ('more_minutes', 300)):
            self.refused('not_approved', work.ask, key, question(do, 'drop', value=value), version=self.get(key).version)
        self.do(work.answer, key, ask_id=self.ask(key), answer_id='resume', actor=OPERATOR)
        self.assertIsNone(self.get(key).approval)

    def test_only_the_signed_in_operator_answers(self):
        key = self.approved()
        first = self.ask(key)
        for actor in ('octo', 'some-app[bot]', None, WRITER, Actor('octo', 'github', 'Bot', 'admin')):
            self.refused('not_a_person', work.answer, key, ask_id=first, answer_id='resume', actor=actor)
        for login in ('some-bot[bot]', 'someone', ''):
            self.refused('not_a_person', work.answer, key, ask_id=first, answer_id='resume', actor=Actor(login, 'operator'))
        self.sql('UPDATE operator_identities SET enabled=0')
        self.refused('not_a_person', work.answer, key, ask_id=first, answer_id='resume', actor=OPERATOR)

    def test_a_yes_to_a_risk_is_for_the_check_that_was_shown(self):
        key = self.built(self.approved())
        shown = self.judge(key, 'security', 'ask')
        first = self.ask(key, 'accept_risk', 'drop')
        columns = [row[1] for row in self.sql('PRAGMA table_info(runs)')]
        for ordinal, areas in ((90, ('access',)), (91, ('access', 'money'))):
            result = replace(SAID['ask'], concern=t.Concern('More', areas=areas))
            new = {'id': f'"r{ordinal}"', 'ordinal': str(ordinal), 'fence': f'"f{ordinal}"', 'result_json': '?'}
            self.sql(f"INSERT INTO runs SELECT {','.join(new.get(name, name) for name in columns)} FROM runs WHERE id=?".replace('"', "'"),
                     _json(asdict(result)), shown.id)
            self.sql('UPDATE checks SET run_id=?,source_json=?', f'r{ordinal}', _json([ordinal]))
            self.refused('question_stale', work.answer, key, ask_id=first, answer_id='accept_risk', actor=OPERATOR)

    # Why a Run may start

    def test_a_verdict_is_what_the_run_said(self):
        key = self.built(self.approved())
        run = self.start(key, SECURITY, 'two')
        self.end(run, result=SAID['ask'])
        for claimed in ('pass', 'changes', 'pending'):
            with self.assertRaises(StoreError):
                self.record(run, 'security', verdict=claimed)
        self.assertTrue(self.record(run, 'security', findings=()))
        self.assertEqual(self.snapshot().checks[0].verdict, 'ask')
        review = self.start(key, REVIEWER, 'two')
        self.assertTrue(self.record(review, 'review'))
        with self.assertRaises(StoreError):
            self.end(review)  # Done without a verdict.
        self.end(review, result=SAID['changes'])
        self.assertTrue(self.record(review, 'review', findings=()))
        check = next(check for check in self.snapshot().checks if check.name == 'review')
        self.assertEqual((check.verdict, check.findings), ('changes', SAID['changes'].findings))

    def test_a_builder_needs_a_reason_and_every_try_is_counted(self):
        key = self.ready_to_merge()
        self.no_start('nothing_to_build', key)
        self.assertEqual(self.get(key).builds_used, 1)
        self.end(self.start(key, conflict=True), 'failed')
        self.assertEqual(self.get(key).builds_used, 2)
        self.end(self.start(key), 'failed', fault='provider')
        self.end(self.start(key), 'stopped')
        self.end(self.start(key), 'blocked', result=t.Result('blocked', 'No tool.'))
        item = self.get(key)
        self.assertEqual((item.builds_used, item.faults_used, item.swaps_used), (3, 2, 0))
        self.no_start('limit_reached', key)
        other = replace(BUILDER, name='builder-more')
        self.end(self.start(key, other), 'failed')
        self.assertEqual(self.get(key).swaps_used, 1)
        self.no_start('limit_reached', key)
        self.do(work.answer, key, ask_id=self.ask(key, 'retry', 'drop'), answer_id='retry', actor=OPERATOR)
        self.start(key)
        self.assertEqual(self.get(key).builds_used, 1)

    def test_only_some_answers_ask_for_another_build_and_each_once(self):
        for do, value, allowed in (('resume', None, False), ('more_minutes', 300, False), ('retry', None, True)):
            with self.subTest(do):
                key = self.ready_to_merge()
                self.answer(key, do, value=value)
                if not allowed:
                    self.no_start('nothing_to_build', key)
                else:
                    self.end(self.start(key), output_oid=oid('9'))
                    self.no_start('nothing_to_build', key)
                self.do(work.drop, key, version=self.get(key).version, why='No')
        key = self.ready_to_merge()
        self.edit(1, 'Second')
        self.answer(key, 'keep_text')
        self.end(self.start(key), output_oid=oid('9'))
        self.no_start('nothing_to_build', key)

    def test_a_blocked_run_needs_its_recovery_step(self):
        def blocked(kind, name):
            return t.Result('blocked', 'Stuck.', missing=(t.Missing(kind, name, 'Needed.'),))
        key = self.approved()
        other = replace(BUILDER, name='builder-more', services=('postgres',), tools=('sqlite>=3.51',))
        first = self.start(key)
        self.end(first, 'blocked', result=blocked('access', 'Postgres 16'))
        self.no_start('needs_answer', key)
        self.no_start('needs_answer', key, other)  # Wider access, and nobody said yes.
        self.answer(key, 'more_minutes', value=300)
        self.answer(key, 'resume')  # About something else.
        self.no_start('needs_answer', key)
        self.answer(key, 'resume', about=first)
        second = self.start(key)
        self.end(second, 'blocked', result=blocked('answer', 'Which colour'))
        self.no_start('needs_answer', key)  # That yes was used.
        self.no_start('needs_answer', key, other)
        self.answer(key, 'resume', about=second)
        self.end(self.start(key), 'blocked', result=blocked('tool', 'sqlite'))
        self.no_start('needs_answer', key)
        self.start(key, other)
        item = self.get(key)
        self.assertEqual((item.builds_used, item.faults_used, item.swaps_used), (1, 0, 1))

    def test_an_answer_lets_only_the_run_it_was_about_go_on(self):
        key, runs = self.built(self.approved()), {}
        lacking = t.Result('blocked', 'Stuck.', missing=(t.Missing('answer', 'Which colour', 'Needed.'),))
        for template in (REVIEWER, SECURITY):
            runs[template.name] = self.start(key, template, 'two')
            self.end(runs[template.name], 'blocked', result=lacking)
        self.answer(key, 'resume', about=runs['security'])
        self.no_start('needs_answer', key, REVIEWER, 'two')
        self.answer(key, 'resume', about=runs['reviewer'])
        for template in (REVIEWER, SECURITY):  # Both were answered, and each goes on once.
            self.end(self.start(key, template, 'two'), 'blocked', result=lacking)
            self.no_start('needs_answer', key, template, 'two')
        self.assertEqual((self.get(key).faults_used, self.get(key).swaps_used), (0, 0))

    def test_a_reviewer_that_fails_is_tried_again_and_never_sent_to_a_builder(self):
        for name, template in (('review', REVIEWER), ('security', SECURITY)):
            with self.subTest(name):
                key = self.built(self.approved())
                for faults in (0, 1, 2):
                    self.end(self.start(key, template, 'two'), 'failed')
                    self.no_start('nothing_to_build', key)
                    self.assertEqual((self.get(key).faults_used, self.get(key).builds_used), (faults, 1))
                self.no_start('limit_reached', key, template, 'two')
                self.do(work.drop, key, version=self.get(key).version, why='No')

    def test_a_failing_mac_check_counts_its_own_rounds(self):
        key = self.built(self.approved(needs=['mac']))
        self.github(key, 'changes', name='mac')
        self.start(key)
        self.assertEqual((self.get(key).builds_used, self.get(key).mac_rounds), (1, 1))

    # Issues that change

    def test_an_edit_fences_the_live_run_and_keeps_its_commit(self):
        key = self.approved()
        run = self.start(key)
        self.edit(1, 'Second')
        self.edit(1, 'Body 1')  # Undone, but the worker may have been told to stop.
        stopping = self.snapshot().runs[0]
        self.assertNotEqual(stopping.fence, run.fence)
        for fence in (run.fence, stopping.fence):
            self.assertFalse(self.do(work.mark_running, run.id, fence=fence, container_id='late'))
        self.assertFalse(self.end(run, output_oid=oid('8'), free=False))
        self.illegal("UPDATE runs SET fence='x'")
        self.end(stopping, output_oid=oid('9'))
        ended = self.snapshot().runs[0]
        self.assertEqual((ended.ending, ended.result, ended.output_oid), ('stopped', None, oid('9')))
        self.start(key)
        self.assertEqual(self.get(key).faults_used, 0)

    def test_nothing_is_published_while_a_change_is_open(self):
        key = self.approved()
        run = self.start(key)
        self.end(run, output_oid=oid('9'))
        self.receipt(run, oid('a'))
        self.edit(1, 'Second')
        self.refused('issue_changed', work.published, key, **self.publish(key, oid('a')))
        self.do(work.answer, key, ask_id=self.ask(key, 'keep_text', 'drop'), answer_id='keep_text', actor=OPERATOR)
        self.do(work.published, key, **self.publish(key, oid('a')))

    def test_an_issue_changed_twice_is_asked_about_anew(self):
        key = self.built(self.approved(1, 2))
        self.edit(2, 'Second')
        self.assertEqual(self.get(key).state, 'checking')
        with self.assertRaises(StoreError) as caught:
            self.start(key, REVIEWER, 'two')
        self.assertEqual(caught.exception.code, 'issue_changed')
        with self.assertRaises(StoreError):
            self.ask(key)
        first = self.ask(key, 'use_new_text', 'keep_text')
        self.edit(2, 'Third')
        self.assertFalse(work.question_current(self.get(key)))
        for choice in ('use_new_text', 'keep_text'):
            self.refused('question_stale', work.answer, key, ask_id=first, answer_id=choice, actor=OPERATOR)
        again = self.ask(key, 'use_new_text', 'keep_text')
        self.do(work.answer, key, ask_id=again, answer_id='use_new_text', actor=OPERATOR)
        item = self.get(key)
        self.assertEqual((item.state, item.issues[1].body, item.approval.source, item.approved),
                         ('building', 'Third', 'board', True))
        self.refused('not_published', work.published, key, **self.publish(key, oid('a')))

    def test_an_answer_covers_only_the_texts_that_were_shown(self):
        for do, body in (('use_new_text', 'New 1'), ('keep_text', 'Body 1')):
            with self.subTest(do):
                key = self.ready_to_merge_both()
                for number in (1, 2):
                    self.edit(number, f'New {number}')
                asked = question('use_new_text', 'keep_text')
                number, title, _, digest = self.about(key, asked, 1).issue_texts[0]
                for texts in ((), ((number, title, 'Other', digest),), ((3, title, 'New 1', digest),), ((number, title, 'New 1', '0' * 64),),
                              self.about(key, asked, 1).issue_texts * 2):
                    self.refused('issue_changed', work.ask, key, replace(asked, issue_texts=texts), version=self.get(key).version)
                shown = self.do(work.ask, key, self.about(key, asked, 1), version=self.get(key).version)
                self.assertEqual([text[0] for text in self.get(key).ask.issue_texts], [1])
                self.edit(2, 'Newer 2')  # Not what is asked about here.
                self.do(work.answer, key, ask_id=shown, answer_id=do, actor=OPERATOR)
                item = self.get(key)
                self.assertEqual(([issue.body for issue in item.issues], [issue.changed for issue in item.issues], item.approved),
                                 ([body, 'Body 2'], [False, True], True))
                self.no_start('issue_changed', key)
                self.assertFalse(self.may_merge(key))
                self.answer(key, 'keep_text')
                self.start(key)
                self.do(work.drop, key, version=self.get(key).version, why='No')

    def test_a_build_from_before_an_undone_edit_does_not_count(self):
        key = self.built(self.approved())
        first = self.get(key).scope_hash
        self.edit(1, 'Second')
        self.answer(key, 'use_new_text')
        self.end(self.start(key), output_oid=oid('8'))
        self.edit(1, 'Body 1')
        self.answer(key, 'use_new_text')
        self.assertEqual(self.get(key).scope_hash, first)
        self.answer(key, 'more_minutes', value=300)
        self.end(self.start(key), output_oid=oid('7'))
        self.assertEqual(self.get(key).builds_used, 1)
        self.no_start('nothing_to_build', key)

    def test_keeping_the_approved_text_ignores_that_text_only(self):
        key = self.ready_to_merge()
        self.edit(1, 'Second')
        self.assertFalse(self.may_merge(key))
        self.do(work.answer, key, ask_id=self.ask(key, 'use_new_text', 'keep_text'), answer_id='keep_text', actor=OPERATOR)
        self.assertTrue(self.may_merge(key))
        self.edit(1, 'Third')
        self.assertFalse(self.may_merge(key))

    # A group that changes

    def ready(self, key, *members, **values):
        """A person labels the parent issue 50 while it lists these issues."""
        self.do(work.approve, key, **{**self.label(key), 'parent': 50, 'members': members, **values})

    def group(self, key, *members):
        return self.do(work.observe_group, key, members=members)

    def test_an_approval_is_for_the_group_that_was_seen(self):
        key = self.propose(1, 2)
        for wrong in (dict(parent=None), dict(members=()), dict(members=(1, 3)), dict(members=(1, 2, 50)), dict(members=(1, 2, 2))):
            self.refused('invalid_group', work.approve, key, **{**self.label(key), 'parent': 50, 'members': (1, 2), **wrong})
        self.ready(key, 3, 2, 1)  # The third is closed already.
        item = self.get(key)
        self.assertEqual((item.parent_number, item.members, item.approved, item.lapsed), (50, (1, 2, 3), True, False))
        self.assertFalse(self.group(key, 2, 1, 3))
        self.assertEqual(self.get(key), item)
        single = self.approved(9)
        self.assertFalse(self.group(single, 9))
        self.assertEqual((self.get(single).parent_number, self.get(single).members), (None, ()))

    def test_a_group_that_changes_loses_its_approval(self):
        for state in ('planned', 'building', 'checking', 'waiting'):
            for members in ((1, 2, 3), (1,)):
                with self.subTest(state=state, members=members):
                    key = self.propose(1, 2)
                    self.ready(key, 1, 2)
                    if state != 'planned':
                        run = self.start(key)
                        self.end(run, output_oid=oid('9'))
                    if state in ('checking', 'waiting'):
                        self.receipt(run, oid('a'))
                        self.do(work.published, key, **self.publish(key, oid('a')))
                    if state == 'waiting':
                        shown = self.ask(key)
                    before = self.get(key)
                    self.assertEqual(before.state, state)
                    self.assertTrue(self.group(key, *members))
                    item = self.get(key)
                    self.assertEqual((item.state, item.approval, item.lapsed, item.ask, item.problem), ('planned', None, True, None, None))
                    self.assertEqual((item.branch, item.head_oid, item.pull_number), (before.branch, before.head_oid, before.pull_number))
                    self.assertEqual(self.sql('SELECT moved_why FROM works WHERE id=?', key), [(work.LAPSED,)])
                    self.assertEqual([issue.number for issue in item.issues], [n for n in (1, 2) if n in members])
                    self.no_start('not_approved', key)
                    if state == 'waiting':
                        self.refused('question_stale', work.answer, key, ask_id=shown, answer_id='resume', actor=OPERATOR)
                    if state == 'building':
                        self.receipt(run, oid('a'))
                        self.refused('not_building', work.published, key, **self.publish(key, oid('a')))
                    self.assertFalse(self.group(key, 1, 2))  # The old list again: only a person approves.
                    self.assertFalse(self.get(key).approved)
                    self.refused('issue_taken', work.propose, repository_id=REPO, issues=[(1, 'T', 'B')], goal='Other', done_when=[],
                                 risk='low', needs=[], base_branch='main')
                    self.do(work.drop, key, version=self.get(key).version, why='No')

    def test_a_group_that_changes_stops_its_run(self):
        key = self.propose(1, 2)
        self.ready(key, 1, 2)
        run = self.start(key)
        self.group(key, 1, 2, 3)
        now = self.snapshot().runs[0]
        self.assertNotEqual(now.fence, run.fence)
        self.assertFalse(self.end(run, output_oid=oid('8'), free=False))
        self.end(now, output_oid=oid('9'))
        self.assertEqual((self.snapshot().runs[0].ending, self.get(key).state), ('stopped', 'planned'))

    def test_a_group_that_changes_never_merges_and_a_sent_merge_is_settled_first(self):
        key = self.propose(1, 2)
        self.ready(key, 1, 2)
        self.built(key)
        self.github(key)
        self.judge(key, 'review')
        self.judge(key, 'security')
        effect = self.merge_intent(key)
        self.do(work.claim_merge, effect, base_ref='main')
        before = self.get(key)
        self.assertFalse(self.group(key, 1))
        self.assertEqual(self.get(key), before)
        self.do(work.retire_merge, effect, pull_number=5, head_oid=oid('a'), state='closed', merged=False)
        second = self.merge_intent(key, 'merge:2')
        self.assertTrue(self.group(key, 1))
        self.refused('may_not_merge', work.claim_merge, second, base_ref='main')
        self.assertTrue(self.merge(key))  # A person still may.

    def test_a_changed_group_is_approved_again_with_its_new_list(self):
        for members in ((1, 2, 3), (1, 2)):
            with self.subTest(members=members):
                key = self.propose(1, 2)
                self.ready(key, 1, 2)
                self.built(key)
                self.github(key)
                before = self.get(key)
                self.group(key, 1, 2, 3)
                self.do(work.propose, repository_id=REPO, issues=[(n, f'Title {n}', f'Body {n}') for n in members], goal='Alerts work',
                        done_when=['An alert arrives'], risk='normal', needs=[], base_branch='main', work_id=key)
                self.refused('edited_after_ready', work.approve, key, **self.label(key), parent=50, members=members)  # The old label.
                self.ready(key, *members, labeled_at=30)
                item = self.get(key)
                self.assertEqual((item.approved, item.lapsed, item.members, item.builds_used, item.branch, item.head_oid, item.pull_number),
                                 (True, False, members, 0, 'forge/1', oid('a'), 5))
                self.assertNotEqual(item.scope_hash, before.scope_hash)
                self.assertEqual(self.start(key).ordinal, 2)
                self.do(work.drop, key, version=self.get(key).version, why='No')

    def test_a_question_about_a_change_that_was_undone_goes_away(self):
        key = self.approved()
        self.edit(1, 'Second')
        self.ask(key, 'use_new_text', 'keep_text')
        self.edit(1, 'Body 1')
        self.assertEqual((self.get(key).state, self.get(key).ask), ('planned', None))

    def test_the_sentence_about_a_change_is_only_for_that_change(self):
        key = self.approved()
        self.end(self.start(key), 'stopped')
        with self.assertRaises(StoreError):
            self.start(key, PLANNER)
        self.edit(1, 'Second')
        run = self.start(key, PLANNER)
        self.assertEqual((self.get(key).state, run.saw), ('building', work.changed_issues(self.get(key))))
        self.end(run, result=replace(DONE, difference='It now asks for two.'))
        self.assertEqual(work.difference(self.get(key), self.snapshot().runs), 'It now asks for two.')
        self.ask(key, 'use_new_text', 'keep_text')
        self.edit(1, 'Third')
        self.assertEqual(work.difference(self.get(key), self.snapshot().runs), '')
        self.start(key, PLANNER)  # Also while the old question waits.

    def test_before_approval_the_new_text_is_the_text(self):
        key = self.propose()
        label = self.label(key)
        self.edit(1, 'Second')
        self.assertEqual((self.get(key).issues[0].body, self.get(key).issues[0].changed), ('Second', False))
        self.refused('stale', work.approve, key, **label)

    def test_closing_every_issue_drops_the_work_but_never_a_sent_merge(self):
        key = self.approved(1, 2)
        run = self.start(key)
        self.edit(1, 'Body 1', closed=True)
        self.assertEqual(self.get(key).state, 'building')
        self.edit(2, 'Body 2', closed=True)
        self.assertEqual((self.get(key).outcome, self.snapshot().runs[0].ending), ('dropped', 'stopped'))
        self.assertFalse(self.end(run, output_oid=oid('9')))
        key = self.ready_to_merge()
        self.merge_intent(key)
        self.status('sent', 'uncertain')
        self.edit(1, 'Body 1', closed=True)
        self.assertEqual(self.get(key).state, 'checking')
        self.refused('merge_sent', work.drop, key, version=self.get(key).version, why='No')
        self.assertTrue(self.merge(key, 'Bot'))
        self.assertEqual(self.get(key).outcome, 'merged')

    def in_state(self, state):
        key = self.built(self.approved())
        if state == 'building':
            self.github(key, 'changes')
            self.start(key)
        elif state == 'waiting':
            self.ask(key)
        self.assertEqual(self.get(key).state, state)
        return key

    def test_a_person_may_merge_in_any_open_state(self):
        for state in ('building', 'checking', 'waiting'):
            with self.subTest(state):
                key = self.in_state(state)
                for wrong in (dict(pull_number=6), dict(pull_number=None), dict(merge_oid=None), dict(actor=replace(WRITER, login=''))):
                    self.refused('not_merged', work.merged, key, **{**dict(
                        pull_number=5, head_oid=oid('a'), merge_oid=oid('e'), actor=WRITER), **wrong})
                self.assertTrue(self.merge(key, head_oid=oid('f')))
                item = self.get(key)
                self.assertEqual((item.outcome, item.ask), ('merged', None))
                self.assertEqual(self.sql('SELECT from_state,why FROM moves ORDER BY sequence DESC LIMIT 1'),
                                 [(state, 'merged by octo on GitHub')])
                self.assertEqual(self.sql("SELECT merge_oid FROM works WHERE id=?", key), [(oid('e'),)])
                self.assertEqual(self.sql("SELECT COUNT(*) FROM runs WHERE state!='ended'"), [(0,)])
                self.assertEqual(self.sql('SELECT COUNT(*) FROM effects'), [(0,)])
        self.refused('finished', work.merged, key, pull_number=5, head_oid=oid('a'), merge_oid=oid('e'), actor=WRITER)

    def test_a_bot_merge_without_our_intent_is_a_problem(self):
        for state in ('building', 'checking', 'waiting'):
            with self.subTest(state):
                key = self.in_state(state)
                self.assertFalse(self.merge(key, 'Bot'))
                self.edit(1, 'Body 1', closed=True)  # The merge closed the issue: still not dropped.
                self.assertEqual((self.get(key).state, bool(self.get(key).problem)), (state, True))
                self.assertTrue(self.merge(key))

    # Problems, effects and the schema's own rules

    def test_a_problem_is_not_a_move(self):
        keys = [self.approved(1), self.approved(2)]
        for _ in range(2):
            self.end(self.start(keys[0]), 'failed', fault='forge')
        self.assertEqual(self.get(keys[0]).faults_used, 1)
        before = self.moves(keys[0])
        for key in keys:
            self.do(work.set_problem, key, version=self.get(key).version, key='tool:x', text='A tool is missing.')
            with self.assertRaises(StoreError):
                self.start(key)
        self.assertEqual(self.moves(keys[0]), before)
        self.assertEqual(self.do(work.clear_problem, 'tool:x'), keys)
        self.assertEqual((self.get(keys[0]).problem, self.get(keys[0]).faults_used), (None, 0))

    def test_a_long_wait_that_is_over_gives_no_new_tries(self):
        key = self.approved(1)
        for _ in range(2):
            self.end(self.start(key), 'failed', fault='forge')
        self.do(work.set_problem, key, version=self.get(key).version, key='wait:' + key, text='It cannot start yet.')
        self.assertEqual(self.do(work.clear_problem, 'wait:' + key), [key])
        self.assertEqual((self.get(key).problem, self.get(key).faults_used), (None, 1))

    def test_clearing_what_a_worker_asked_lets_that_run_go_on_once(self):
        def stuck(name, *kinds):
            run = self.start(key)
            self.end(run, 'blocked', result=t.Result('blocked', 'Stuck.', missing=tuple(
                t.Missing(kind, 'Which colour', 'Needed.') for kind in kinds)))
            self.do(work.set_problem, key, version=self.get(key).version, key=f'{name}:builder', text='A worker keeps asking.')
            return run
        key = self.approved()
        before = self.get(key)
        for name, note, words in (('asks', None, 'Go on with your own judgment'), ('repeats', 'Use blue.', 'Use blue.')):
            run = stuck(name, 'answer')
            self.assertEqual(self.do(work.clear_problem, f'{name}:builder', note=note, now=50), [key])
            item = self.get(key)
            self.assertEqual((item.problem, item.decisions[-1]), (None, t.Decision(
                'run:' + run.id, 'do', 'A worker keeps asking.', words, 'resume', 'forge', 50)))
        run = stuck('asks', 'answer', 'access')
        self.do(work.clear_problem, 'asks:builder', now=60)
        self.no_start('needs_answer', key)  # Only a person allows more, or going on without it.
        self.answer(key, 'resume', about=run)
        self.start(key)
        item = self.get(key)
        self.assertEqual((item.needs, item.scope_hash, item.approval, len(item.decisions)),
                         (before.needs, before.scope_hash, before.approval, 4))

    def test_forge_goes_on_without_access_only_after_a_person_refused_it(self):
        def lacks(*names, kind='access'):
            run = self.start(key)
            self.end(run, 'blocked', result=t.Result('blocked', 'Stuck.', missing=tuple(
                t.Missing(kind, name, 'Needed.') for name in names)))
            return run

        def cleared(note=None):
            self.do(work.set_problem, key, version=self.get(key).version, key='repeats:builder', text='It asks again.')
            self.do(work.clear_problem, 'repeats:builder', note=note)
        key = self.approved()
        before = self.get(key)
        first = lacks('postgres')
        cleared()
        self.no_start('needs_answer', key)  # Nobody was asked about it.
        asked = replace(question(), kind='more', subject='run:' + first.id)
        shown = self.do(work.ask, key, asked, version=self.get(key).version)
        self.do(work.answer, key, ask_id=shown, answer_id='resume', actor=OPERATOR)
        lacks('postgres 16')
        self.no_start('needs_answer', key)  # Only a cleared problem lets it try again,
        cleared('Use a file.')
        self.assertEqual(self.get(key).decisions[-1].answer,
                         'This access was refused: postgres. The work must be done without it. Use a file.')
        lacks('postgres')
        self.no_start('needs_answer', key)  # and only once.
        cleared()
        lacks('postgres', 'redis')
        cleared()
        self.no_start('needs_answer', key)  # Nobody was asked about the second one.
        item = self.get(key)
        self.assertEqual((item.needs, item.scope_hash, item.approval), (before.needs, before.scope_hash, before.approval))

    def test_a_refused_risk_asks_for_a_build_on_any_base(self):
        key = self.built(self.approved())
        self.judged(key, 'c', SAID['ask'])
        asked = replace(question('retry', 'accept_risk'), kind='risk', subject='check:security:' + oid('a'))
        shown = self.do(work.ask, key, asked, version=self.get(key).version)
        self.do(work.answer, key, ask_id=shown, answer_id='retry', actor=OPERATOR)
        self.assertEqual(self.judged(key, 'd', SAID['pass'])[0], 'ask')  # The base moved before the build.
        self.start(key)
        self.assertEqual(self.get(key).builds_used, 1)

    def test_clearing_a_question_is_about_the_run_of_this_scope(self):
        key = self.approved()
        stuck = self.start(key)
        self.end(stuck, 'blocked', result=t.Result('blocked', 'Stuck.', missing=(t.Missing('answer', 'Which?', ''),)))
        self.edit(1, 'Second')
        self.answer(key, 'use_new_text')
        self.end(self.start(key), output_oid=oid('9'))
        self.edit(1, 'Body 1')  # Back to the first text, and so to the first scope.
        self.answer(key, 'use_new_text')
        self.assertEqual(self.get(key).scope_hash, stuck.scope_hash)
        self.do(work.set_problem, key, version=self.get(key).version, key='asks:builder', text='It asks.')
        self.do(work.clear_problem, 'asks:builder')
        self.assertEqual(self.get(key).decisions[-1].subject, 'run:' + stuck.id)
        self.start(key)

    def test_clearing_any_other_problem_decides_nothing(self):
        key = self.approved()
        self.end(self.start(key), 'failed', fault='forge')
        for name in ('tool:x', 'asks:builder'):
            self.do(work.set_problem, key, version=self.get(key).version, key=name, text='A tool is missing.')
            self.do(work.clear_problem, name, note='Fixed.')
            self.assertEqual((self.get(key).problem, self.get(key).decisions), (None, ()))

    def test_effects_are_intended_once_and_with_the_change(self):
        key = self.built(self.approved())
        payload = dict(head_oid=oid('a'), base_oid=oid('b'))
        self.refused('may_not_merge', work.intend, key, key='merge:1', kind='merge', payload=payload)
        first = self.do(work.intend, key, key='label:1', kind='label', payload={'body': 'Hi'})
        self.assertEqual(self.do(work.intend, key, key='label:1', kind='label', payload={'body': 'Hi'}), first)
        self.refused('effect_changed', work.intend, key, key='label:1', kind='label', payload={'body': 'Ho'})
        self.refused('invalid_effect', work.intend, key, key='comment:1', kind='comment', payload={'body': 'Hi'})
        with self.assertRaises(RuntimeError), self.store.write() as db:
            work.intend(db, key, key='label:2', kind='label', payload={}, now=1)
            work.drop(db, key, version=self.get(key).version, why='No', now=1)
            raise RuntimeError
        self.assertEqual((self.get(key).state, self.sql('SELECT COUNT(*) FROM effects')), ('checking', [(1,)]))
        self.do(work.intend, key, key='commit:1', kind='commit', payload={})

    def test_a_stale_merge_is_never_sent(self):
        key = self.ready_to_merge()
        effect = self.merge_intent(key)
        self.github(key, 'changes', attempt=2)
        payload = dict(head_oid=oid('a'), base_oid=oid('b'))
        self.refused('may_not_merge', work.intend, key, key='merge:1', kind='merge', payload=payload)
        self.refused('may_not_merge', work.claim_merge, effect, base_ref='main')
        self.github(key, 'pass', attempt=3)
        second = self.merge_intent(key, 'merge:2')
        self.assertEqual(self.sql('SELECT key,status FROM effects ORDER BY key'), [('merge:1', 'refused'), ('merge:2', 'intended')])
        self.illegal("INSERT INTO effects(id,work_id,key,kind,payload_json,created_at,updated_at) VALUES('x',?,'k','merge','{}',1,1)", key)
        self.do(work.claim_merge, second, base_ref='main')
        self.assertEqual(self.sql("SELECT status,attempts FROM effects WHERE id=?", second), [('sent', 1)])
        self.refused('merge_sent', work.claim_merge, second, base_ref='main')
        self.assertEqual(self.merge_intent(key, 'merge:2'), second)
        self.refused('may_not_merge', work.intend, key, key='merge:3', kind='merge', payload=payload)

    def test_what_may_have_happened_is_never_sent_again(self):
        key = self.approved()
        def effect(kind, *names):
            self.sql('DROP TRIGGER effect_no_delete')
            self.sql('DELETE FROM effects')
            self.sql("CREATE TRIGGER effect_no_delete BEFORE DELETE ON effects BEGIN SELECT RAISE(ABORT,'kept'); END")
            self.sql("INSERT INTO effects(id,work_id,key,kind,payload_json,created_at,updated_at) VALUES('e',?,'k',?,'{}',1,1)", key, kind)
            self.status(*names)
        for kind in ('commit', 'merge'):
            effect(kind, 'sent', 'uncertain')
            self.illegal("UPDATE effects SET status='sent'")
            self.illegal("UPDATE effects SET status='intended'")
            self.illegal('UPDATE effects SET uncertain_at=NULL')
            self.illegal("UPDATE effects SET status='refused'")
            self.illegal("UPDATE effects SET status='refused',proof_json='{}'")
            effect(kind, 'sent', 'uncertain', 'confirmed')
            self.illegal("UPDATE effects SET status='refused'")
            effect(kind, 'sent')
            self.illegal('UPDATE effects SET attempts=attempts+1')
            self.status('refused', 'sent')  # GitHub said no: that is not uncertain.
        effect('comment', 'sent', 'uncertain', 'sent', 'uncertain', 'confirmed')
        self.illegal("INSERT INTO effects(id,key,kind,payload_json,status,created_at,updated_at) VALUES('f','f','merge','{}','sent',1,1)")

    def uncertain_merge(self):
        key = self.ready_to_merge()
        effect = self.merge_intent(key)
        self.do(work.claim_merge, effect, base_ref='main')
        self.status('uncertain')
        return key, effect

    def test_an_uncertain_merge_is_replaced_only_after_proof_that_it_cannot_happen(self):
        key, effect = self.uncertain_merge()
        seen = dict(pull_number=5, head_oid=oid('a'), state='open', merged=False)
        for now_shown in ({}, dict(state='closed', merged=True), dict(head_oid=None)):
            self.assertFalse(self.do(work.retire_merge, effect, **{**seen, **now_shown}))
        self.refused('not_this_merge', work.retire_merge, effect, **{**seen, 'pull_number': 6, 'state': 'closed'})
        for proof in ({**seen}, {**seen, 'pull_number': 6, 'state': 'closed'}, {**seen, 'state': 'closed', 'merged': True}):
            self.illegal("UPDATE effects SET status='refused',proof_json=?", _json(proof))
        self.refused('merge_sent', work.drop, key, version=self.get(key).version, why='No')
        sent_at = self.sql('SELECT updated_at FROM effects')[0][0]
        for early in ({}, dict(read_at=sent_at + 599)):
            self.assertFalse(self.do(work.retire_merge, effect, **seen, **early))
        for proof in ({**seen, 'sent_at': sent_at, 'read_at': sent_at + 599}, {**seen, 'sent_at': sent_at - 600, 'read_at': sent_at},
                      {**seen, 'merged': True, 'sent_at': sent_at, 'read_at': sent_at + 600}):
            self.illegal("UPDATE effects SET status='refused',proof_json=?", _json(proof))
        self.assertTrue(self.do(work.retire_merge, effect, **{**seen, 'state': 'closed'}))
        self.assertEqual(self.sql("SELECT status,json_extract(proof_json,'$.state') FROM effects"), [('refused', 'closed')])
        self.illegal("UPDATE effects SET proof_json=NULL")
        self.illegal("UPDATE effects SET status='sent'")
        self.refused('merge_sent', work.claim_merge, effect, base_ref='main')
        self.merge_intent(key, 'merge:2')

    def test_a_merge_that_never_came_is_retired_after_ten_minutes_and_still_known(self):
        key = self.ready_to_merge()
        effect = self.merge_intent(key, 'merge:1')
        self.do(work.claim_merge, effect, base_ref='main')
        sent_at = self.sql('SELECT updated_at FROM effects')[0][0]
        seen = dict(pull_number=5, head_oid=oid('a'), state='open', merged=False)
        self.assertTrue(self.do(work.retire_merge, effect, **seen, read_at=sent_at + 600))
        proof = json.loads(self.sql('SELECT proof_json FROM effects')[0][0])
        self.assertEqual(proof, {**seen, 'sent_at': sent_at, 'read_at': sent_at + 600})
        self.refused('merge_sent', work.claim_merge, effect, base_ref='main')
        self.assertTrue(self.do(work.claim_merge, self.merge_intent(key, 'merge:2'), base_ref='main'))
        self.do(work.retire_merge, self.sql("SELECT id FROM effects WHERE key='merge:2'")[0][0], **seen,
                read_at=self.sql("SELECT updated_at FROM effects WHERE key='merge:2'")[0][0] + 600)
        self.assertTrue(self.merge(key, 'Bot'))  # It came after all.

    def test_a_merge_of_another_head_ends_the_wait_for_ours(self):
        for state in ('sent', 'uncertain'):
            for way_out in ('drop', 'merge'):
                with self.subTest(state=state, way_out=way_out):
                    key = self.ready_to_merge()
                    self.do(work.claim_merge, self.merge_intent(key, f'{state}:{way_out}'), base_ref='main')
                    if state == 'uncertain':
                        self.sql("UPDATE effects SET status='uncertain' WHERE status='sent'")
                    self.assertFalse(self.merge(key, 'Bot', head_oid=oid('f')))
                    self.assertFalse(self.merge(key, 'Bot', head_oid=oid('f')))
                    self.assertEqual(self.sql('SELECT status FROM effects WHERE work_id=?', key), [('refused',)])
                    self.assertTrue(self.get(key).problem)
                    self.illegal("UPDATE effects SET status='sent' WHERE work_id=?", key)
                    self.do(work.clear_problem, work.FOREIGN_MERGE + key)
                    payload = dict(head_oid=oid('a'), base_oid=oid('b'))
                    self.refused('may_not_merge', work.intend, key, key='again', kind='merge', payload=payload)
                    self.edit(1, 'Body 1', closed=True)
                    self.assertEqual(self.get(key).state, 'checking')
                    self.assertEqual(self.sql("SELECT json_extract(foreign_merge_json,'$.head_oid','$.merge_oid') FROM works WHERE id=?",
                                              key), [(_json([oid('f'), oid('e')]),)])
                    if way_out == 'drop':
                        self.do(work.drop, key, version=self.get(key).version, why='No')
                    else:
                        self.assertTrue(self.merge(key, head_oid=oid('f')))
                    self.assertEqual(self.get(key).state, 'finished')

    def test_a_seen_merge_settles_its_intent(self):
        for person, head, status in (('Bot', 'a', 'confirmed'), ('User', 'a', 'confirmed'), ('User', 'f', 'refused')):
            with self.subTest(person=person, head=head):
                key = self.ready_to_merge()
                self.do(work.claim_merge, self.merge_intent(key, person + head), base_ref='main')
                self.assertTrue(self.merge(key, person, head_oid=oid(head)))
                self.assertEqual(self.sql('SELECT status FROM effects WHERE work_id=?', key), [(status,)])

    def test_the_merge_target_is_what_is_stored(self):
        key = self.ready_to_merge()
        payload = dict(head_oid=oid('a'), base_oid=oid('b'))
        for wrong in (dict(pull_number=6), dict(branch='forge/2'), dict(repository_id=8), dict(pull=5), dict(head_oid=oid('c'))):
            self.refused('may_not_merge', work.intend, key, key='merge:1', kind='merge', payload={**payload, **wrong})
        effect = self.merge_intent(key)
        self.assertEqual(self.do(work.claim_merge, effect, base_ref='main'),
                         dict(repository_id=REPO, base_branch='main', branch='forge/1', pull_number=5, **payload))

    def test_a_retargeted_pull_request_is_never_published_or_merged(self):
        key = self.approved()
        run = self.start(key)
        self.end(run, output_oid=oid('9'))
        self.receipt(run, oid('a'))
        self.refused('wrong_base', work.published, key, **self.publish(key, oid('a'), base_ref='release'))
        self.do(work.published, key, **self.publish(key, oid('a')))
        self.refused('wrong_base', work.published, key, **self.publish(key, oid('a'), base_ref='release'))
        self.github(key)
        self.judge(key, 'review')
        self.judge(key, 'security')
        effect = self.merge_intent(key)
        for base_ref in ('release', '', None):
            self.refused('wrong_base', work.claim_merge, effect, base_ref=base_ref)
        self.assertEqual(self.sql('SELECT status,attempts FROM effects'), [('intended', 0)])
        self.do(work.claim_merge, effect, base_ref='main')

    def test_the_status_comment_shows_the_newest_text(self):
        key = self.approved()
        rows = lambda: self.sql("SELECT json_extract(payload_json,'$.revision'),status FROM effects ORDER BY created_at")
        say = lambda text: self.do(work.show_status, key, body=text)
        claim = lambda found=None: self.do(work.claim_status, key, found=found)
        self.assertIsNone(claim())
        self.assertEqual((say('Planned'), say('Planned'), say('Building')), (1, 1, 2))
        self.assertEqual(rows(), [(1, 'refused'), (2, 'intended')])  # The first was never sent.
        self.assertEqual(claim(), (2, 'Building', None))  # No comment yet: create it.
        self.assertEqual((say('Checking'), say('Merging')), (3, 4))  # The answer to the second is lost.
        self.assertEqual(rows()[1:], [(2, 'sent'), (3, 'refused'), (4, 'intended')])
        self.assertEqual(claim(77), (4, 'Merging', '77'))  # Found by its marker: edit it.
        self.assertEqual(rows()[1:], [(2, 'refused'), (3, 'refused'), (4, 'sent')])
        self.assertEqual(claim(), (4, 'Merging', '77'))  # Known from now on, whatever a listing shows.
        for operation, values in ((work.claim_status, dict(found=78)), (work.status_shown, dict(revision=4, remote_id=78))):
            self.refused('other_comment', operation, key, **values)
        self.illegal('UPDATE comments SET remote_id=78')
        self.do(work.status_shown, key, revision=4, remote_id=77)
        self.assertEqual(self.sql('SELECT body,revision,shown,remote_id FROM comments'), [('Merging', 4, 4, '77')])
        self.assertIsNone(claim(77))  # Shown: nothing to send.
        self.do(work.drop, key, version=self.get(key).version, why='No')
        self.assertEqual((say('Merging'), say('Dropped')), (4, 5))
        self.assertEqual(claim(77), (5, 'Dropped', '77'))

    def test_replacing_a_row_does_not_pass_its_guard(self):
        key = self.approved()
        run = self.start(key)
        self.illegal('DELETE FROM leases')
        for table in ('works', 'runs', 'moves', 'leases'):
            self.illegal(f'INSERT OR REPLACE INTO {table} SELECT * FROM {table}')
        self.end(run, 'stopped')
        self.illegal('INSERT OR REPLACE INTO runs SELECT * FROM runs')

    def test_an_issue_is_active_exactly_as_long_as_its_work(self):
        key, other = self.approved(1), self.propose(2)
        self.sql("INSERT INTO repositories VALUES(8,'owner/other',1)")
        self.illegal('UPDATE work_issues SET active=0')
        self.illegal('UPDATE work_issues SET repository_id=8 WHERE work_id=?', key)
        self.illegal('UPDATE work_issues SET work_id=? WHERE work_id=?', other, key)
        insert = "INSERT INTO work_issues VALUES(?,?,?,'T','B','h','T','B','h',NULL,0,?)"
        self.illegal(insert, key, 8, 5, 1)
        self.illegal(insert, key, REPO, 5, 0)
        self.do(work.drop, key, version=self.get(key).version, why='No')
        self.assertEqual(self.sql('SELECT active FROM work_issues WHERE work_id=?', key), [(0,)])
        self.illegal('UPDATE work_issues SET active=1 WHERE work_id=?', key)
        self.illegal(insert, key, REPO, 5, 1)

    def test_publication_evidence_never_changes_to_nothing(self):
        run = self.start(self.approved())
        self.receipt(run, oid('a'))
        intent = 'intent-' + run.id
        self.sql("INSERT INTO publication_steps VALUES(?,'commit',?,'confirmed',1,NULL,NULL,NULL,'{}',1,1)", intent, 'd' * 64)
        for value in (None, '{"other":1}'):
            self.illegal('UPDATE publication_steps SET receipt_json=?', value)

    def test_the_schema_refuses_what_the_contract_forbids(self):
        key = self.propose()
        self.illegal("UPDATE works SET state='building'")  # Nobody approved it.
        self.sql("INSERT INTO repositories VALUES(8,'owner/other',1)")
        self.illegal('UPDATE works SET repository_id=8')
        self.do(work.approve, key, **self.label(key))
        self.illegal("UPDATE works SET state='checking'")
        self.illegal("UPDATE works SET state='waiting',back_to='planned'")
        self.illegal("UPDATE works SET ask_json='{}'")
        self.illegal("UPDATE works SET state='finished'")
        self.illegal("UPDATE works SET state='finished',outcome='merged'")
        self.illegal('DELETE FROM moves')
        self.illegal("UPDATE moves SET why='other'")
        self.do(work.drop, key, version=self.get(key).version, why='No')
        self.illegal("UPDATE works SET state='planned',outcome=NULL")
        self.refused('finished', work.drop, key, version=self.get(key).version, why='No')

    def test_a_stale_version_is_refused(self):
        key = self.approved()
        version = self.get(key).version
        self.edit(1, 'Second')
        self.refused('stale', work.drop, key, version=version, why='No')

    def test_a_work_can_start_as_the_review_of_a_foreign_pull_request(self):
        self.sql("INSERT INTO works(id,repository_id,goal,risk,state,scope_hash,base_branch,pull_number,head_oid,base_oid,"
                 "position,created_at,moved_at,moved_why) VALUES('w',7,'Review it','normal','checking',?,'main',9,?,?,1,1,1,"
                 "'Opened')", 'e' * 64, oid('a'), oid('b'))
        self.github('w')
        self.judge('w', 'review')
        self.judge('w', 'security')
        self.assertFalse(self.may_merge('w'))
        self.ask('w')
        self.do(work.answer, 'w', ask_id=self.get('w').ask.id, answer_id='resume', actor=OPERATOR)
        self.assertEqual(self.get('w').state, 'checking')


if __name__ == '__main__':
    unittest.main()
