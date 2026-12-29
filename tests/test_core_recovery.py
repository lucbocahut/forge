"""Recovery as a table, the contract's paper cases, and a long random walk through both."""
import random
import sqlite3
import tempfile
import unittest
from collections import Counter, defaultdict
from dataclasses import replace
from pathlib import Path

from forge.core import questions, work as store
from forge.core.forms import RISK_QUESTIONS, RISK_WORDS
from forge.core.people import Actor
from forge.core.recovery import after
from forge.core.store import CoreStore
from forge.core.types import (
    MAX_BUILDS, MAX_FAULT_RETRIES, MAX_MAC_ROUNDS, MAX_SWAPS, Approval, AskNext, Available, Check, Concern,
    Decision, Finding, Issue, MergeNext, Missing, ProblemNext, Result, Run, RunNext, Template, WaitNext, Work)


def template(name, returns, tools=('git', 'python'), services=(), code=None, network='packages'):
    return Template(name, 'job', (), code or ('write' if returns == 'change' else 'read'), network, tuple(tools),
                    tuple(services), 'any' if returns in ('change', 'plan') else 'other', 20, returns, 'h-' + name)


BUILDER = template('builder', 'change')
DATABASE = template('database', 'change', ('git', 'python', 'sqlite>=3.51.3'), ('postgres',))
OTHER = template('other', 'change', ('git', 'sqlite>=3.52'))
REVIEWER = template('reviewer', 'verdict')
SECURITY = template('security', 'security')
WIDE = template('wide', 'verdict', ('git', 'python', 'rust'), ('redis',))
PLANNER = template('planner', 'plan', ('git',), network='none')
BASIC = (BUILDER, REVIEWER, SECURITY)
RETURNS = dict(reviewer='verdict', security='security', planner='plan', wide='verdict')
CONCERN = Concern('Agents stay signed in for 30 days.', '', ('access',))
CONCERNS = (None, None, CONCERN, Concern('It opens a door.', '', ('network',)), Concern('It is odd.'),
            Concern('It opens two doors.', '', ('access', 'network')))
UNDESCRIBED = Concern('', 'The security check wrote: see `x`', ('access',))


def able(*templates, providers=('claude', 'codex')):
    return Available(templates or BASIC, providers)


def work(**changes):
    values = dict(id='w', repository_id=1, repository='o/r', goal='Let people sign in', done_when=(), risk='normal',
                  needs=(), state='checking', scope_hash='s', base_branch='main', issues=(Issue(1, 'T', '', 'a', 'a'),),
                  approval=Approval('op', 'ready', 's', 0), head_oid='c1', base_oid='b1', builds_used=1, moved_at=15)
    values.update(changes)
    return Work(**{'required': store.required_checks(values['needs'], values.get('github_tests')), **values})


def run(n, name, ending='done', provider='claude', head='c1', out=None, **changes):
    """`out` is the published commit. The worker's own commit always has another id."""
    values = dict(id=f'r{n}', work_id='w', ordinal=n, template=name, template_hash='h-' + name, provider=provider,
                  model=None, input_oid=head, base_oid='b1', scope_hash='s', fence='f', state='ended',
                  started_at=n * 10, minutes_reserved=20, output_oid=out and f'own-{out}', published_oid=out,
                  ending=ending, ended_at=n * 10 + 1, returns=RETURNS.get(name, 'change'),
                  access=('read' if name in RETURNS else 'write', 'packages', ()))
    return Run(**{**values, **changes})


def blocked(n, name, *missing, **changes):
    return run(n, name, 'blocked', result=Result('blocked', '', missing=missing), **changes)


def check(name, verdict='pass', commit='c1', at=30, **changes):
    values = dict(work_id='w', name=name, commit_oid=commit, base_oid='b1', scope_hash='s', verdict=verdict, at=at)
    return Check(**{**values, **changes})


BUILT = run(1, 'builder', out='c1')
TESTED, REVIEWED, SECURE = check('tests'), check('review'), check('security')
PASSED = (TESTED, REVIEWED, SECURE)
BAD = Finding('x.py', 3, 'wrong')
EMPTY = dict(state='building', head_oid=None, builds_used=0, moved_at=1)
FIRST = dict(EMPTY, builds_used=1)
TOOL, ACCESS = Missing('tool', 'sqlite 3.51.3', 'no'), Missing('access', 'postgres', 'no')
UNCLEAR = Missing('answer', 'Which colour?', 'not said')


def note(text):
    return (Finding('', None, text),)


def decided(do, subject='run:r1', kind='want', question='A worker asks: "Which colour?"'):
    return Decision(subject, kind, question, 'label', do, 'op', 0)


RESUMED = dict(FIRST, decisions=(decided('resume'),))
LACKS, AGAIN_LACKS = blocked(1, 'builder', ACCESS), blocked(2, 'builder', ACCESS)
REFUSED = dict(FIRST, decisions=(decided('resume', kind='more'),))
CLEARED = dict(FIRST, decisions=(decided('resume', kind='more'), replace(decided('resume', 'run:r2', 'do'), actor='forge')))
RISKY = run(2, 'security', result=Result('done', '', verdict='pass', concern=CONCERN))
VAGUE = run(2, 'security', result=Result('done', '', verdict='pass', concern=UNDESCRIBED))
ASKS = check('security', 'ask', run_id='r2')
VAGUER, ASKS_AGAIN = replace(VAGUE, id='r3', ordinal=3), replace(ASKS, run_id='r3')
AGAIN = dict(decisions=(decided('resume', 'run:r3', 'do'),))  # As the store writes it down.

BEFORE = run(2, 'reviewer'), run(3, 'security')
JUDGED = TESTED, check('review', run_id='r2', source=(2,)), check('security', run_id='r3', source=(3,))


# name, work changes, runs, checks, available, and what the step must be:
# a step, a kind of step, the kind of a question, or the key of a problem.
TABLE = (
    # The ordinary life of a Work.
    ('first build', EMPTY, (), (), able(), RunNext('builder', None, (), 'builds')),
    ('not approved', dict(EMPTY, approval=None), (), (), able(), WaitNext),
    ('approved for another scope', dict(scope_hash='s2'), (BUILT,), PASSED, able(), WaitNext),
    ('a worker is busy', {}, (BUILT, run(2, 'reviewer', None, state='running')), (TESTED,), able(), WaitNext),
    ('finished', dict(state='finished'), (BUILT,), (), able(), WaitNext),
    ('a problem is open', dict(problem='x'), (BUILT,), (TESTED,), able(), WaitNext),
    ('not published yet', {}, (replace(BUILT, published_oid=None),), PASSED, able(), WaitNext),
    ('published, but still building', dict(state='building'), (BUILT,), PASSED, able(), WaitNext),
    ('the worker\'s own commit is not the head', dict(head_oid='own-c1'), (BUILT,), (), able(), WaitNext),
    ('tests still going', {}, (BUILT,), (check('tests', 'pending'),), able(), WaitNext),
    ('tests of an older base do not count', {}, (BUILT,), (check('tests', base_oid='b0'),), able(), WaitNext),
    ('review by the other provider', {}, (BUILT,), (TESTED,), able(), RunNext('reviewer', 'claude')),
    ('nobody else can review', {}, (BUILT,), (TESTED,), able(providers=('claude',)), WaitNext),
    ('review ended, verdict on its way', {}, (BUILT, run(2, 'reviewer')), (TESTED,), able(), WaitNext),
    ('then security', {}, (BUILT,), (TESTED, REVIEWED), able(), RunNext('security', 'claude')),
    ('all passed', {}, (BUILT,), PASSED, able(), MergeNext()),
    ('review of another scope', {}, (BUILT,), (TESTED, check('review', scope_hash='s0'), SECURE), able(),
     RunNext('reviewer', 'claude')),
    ('no tests on GitHub', dict(github_tests=0), (BUILT,), (check('review', own_tests='none'), SECURE), able(), MergeNext),
    ('no tests on GitHub, and a review that says nothing about it', dict(github_tests=0), (BUILT,), (REVIEWED, SECURE), able(),
     RunNext('reviewer', 'claude')),
    ('no tests on GitHub, and one that failed does not matter', dict(github_tests=0), (BUILT,),
     (check('tests', 'changes'), check('review', own_tests='passed')), able(), RunNext('security', 'claude')),
    ('the Mac check is required', dict(needs=('mac',)), (BUILT,), PASSED, able(), WaitNext),
    ('a need picks the template', dict(EMPTY, needs=('postgres',)), (), (), able(BUILDER, DATABASE),
     RunNext('database', None, (), 'builds')),
    ('no template for a need', dict(EMPTY, needs=('postgres',)), (), (), able(), 'missing:postgres'),
    ('a new scope builds again', dict(scope_hash='s2', approval=Approval('op', 'board', 's2', 1)), (BUILT,),
     PASSED, able(), RunNext('builder', 'claude', (), 'builds')),
    ('an undone edit does not bring an old build back', dict(head_oid='c2'),
     (BUILT, run(2, 'builder', out='c2', scope_hash='s2')), PASSED, able(), RunNext('builder', 'claude', (), 'builds')),
    # Forge or the provider broke.
    ('fault once', FIRST, (run(1, 'builder', None, fault='forge'),), (), able(),
     RunNext('builder', None, (), 'faults')),
    ('fault too often', dict(FIRST, faults_used=2), (run(1, 'builder', None, fault='provider'),), (), able(),
     'provider:claude'),
    ('a review fault keeps off the builder', {}, (BUILT, run(2, 'reviewer', None, 'codex', fault='provider')),
     (TESTED,), able(), RunNext('reviewer', 'claude', (), 'faults')),
    ('a failed review is not a verdict', dict(faults_used=2), (BUILT, run(2, 'reviewer', 'failed', 'codex')),
     (TESTED,), able(), 'run:reviewer'),
    ('a failed security run is run again, never built', {}, (BUILT, run(2, 'security', 'failed', 'codex')),
     (TESTED, REVIEWED), able(), RunNext('security', 'claude', (), 'faults')),
    # The worker lacks something.
    ('swap for a tool', FIRST, (blocked(1, 'builder', TOOL),), (), able(BUILDER, OTHER),
     RunNext('other', None, (), 'swaps')),
    ('an older version is not enough', FIRST, (blocked(1, 'builder', TOOL),), (),
     able(BUILDER, template('old', 'change', ('sqlite>=3.40',))), 'missing:sqlite>=3.51.3'),
    ('only one swap', dict(FIRST, swaps_used=1), (blocked(1, 'builder', TOOL),), (), able(BUILDER, OTHER),
     'missing:sqlite>=3.51.3'),
    ('no swap to wider access', FIRST, (blocked(1, 'builder', TOOL),), (), able(BUILDER, DATABASE),
     'missing:sqlite>=3.51.3'),
    ('a review never moves to wider access', {}, (BUILT, blocked(2, 'reviewer', Missing('tool', 'rust', ''))),
     (TESTED,), able(*BASIC, WIDE), 'missing:rust'),
    ('the swapped template stays in use', {}, (run(1, 'other', out='c1'),),
     (check('tests', 'changes', findings=(BAD,)),), able(BUILDER, OTHER), RunNext('other', 'claude', (BAD,), 'builds')),
    ('a tool called an answer', FIRST, (blocked(1, 'builder', Missing('answer', 'Can you add SQLite?', 'x')),), (),
     able(BUILDER, OTHER), 'asks:builder'),
    ('the tool has been added since', FIRST, (blocked(1, 'builder', TOOL),), (),
     able(replace(BUILDER, tools=('sqlite>=3.51.3',))), RunNext('builder', None, (), 'faults')),
    ('access is asked for', FIRST, (blocked(1, 'builder', ACCESS),), (), able(BUILDER, DATABASE), 'more'),
    ('access nobody can give', FIRST, (blocked(1, 'builder', ACCESS),), (), able(), 'missing:postgres'),
    ('access allowed', dict(FIRST, needs=('postgres',)), (blocked(1, 'builder', ACCESS),), (),
     able(BUILDER, DATABASE), RunNext('database', None, (), 'swaps')),
    ('access refused', RESUMED, (blocked(1, 'builder', ACCESS),), (), able(BUILDER, DATABASE), RunNext('builder')),
    ('access before the tools', FIRST, (blocked(1, 'builder', TOOL, ACCESS),), (), able(BUILDER, OTHER, DATABASE), 'more'),
    ('no question when a tool is missing anyway', FIRST, (blocked(1, 'builder', TOOL, UNCLEAR),), (), able(),
     'missing:sqlite>=3.51.3'),
    ('a review allowed access no reviewer has', dict(needs=('postgres',)), (BUILT, blocked(2, 'reviewer', ACCESS)),
     (TESTED,), able(), 'missing:postgres'),
    # The request is unclear.
    ('ask at once', FIRST, (blocked(1, 'builder', UNCLEAR),), (), able(), 'want'),
    ('answered: goes on', RESUMED, (blocked(1, 'builder', UNCLEAR),), (), able(), RunNext('builder')),
    ('an answer to another run does not count', dict(FIRST, decisions=(decided('resume', 'run:r9', 'more', 'Other?'),)),
     (blocked(1, 'builder', UNCLEAR),), (), able(), 'want'),
    ('time passing is not an answer', dict(FIRST, moved_at=99), (blocked(1, 'builder', UNCLEAR),), (), able(), 'want'),
    ('the same question after an answer', RESUMED,
     (blocked(1, 'builder', UNCLEAR), blocked(2, 'builder', Missing('answer', 'which  COLOUR ?', ''))), (), able(),
     'repeats:builder'),
    ('another question after an answer', RESUMED,
     (blocked(1, 'builder', UNCLEAR), blocked(2, 'builder', Missing('answer', 'Which size?', ''))), (), able(), 'want'),
    ('installing is not for a person', FIRST, (blocked(1, 'builder', Missing('answer', 'Can you install it?', '')),), (),
     able(), 'asks:builder'),
    ('a login is not for a person', FIRST, (blocked(1, 'builder', Missing('answer', 'Which login do I use?', '')),), (),
     able(), 'asks:builder'),
    ('unless the request is about it', dict(FIRST, goal='A new login page'),
     (blocked(1, 'builder', Missing('answer', 'Should the login page be blue?', '')),), (), able(), 'want'),
    ('time before a question', dict(FIRST, minutes_used=240), (blocked(1, 'builder', UNCLEAR),), (), able(), 'more'),
    # The code is wrong.
    ('failed build', FIRST, (run(1, 'builder', 'failed', result=Result('failed', '', why='stuck')),), (), able(),
     RunNext('builder', 'claude', note('stuck'), 'builds')),
    ('failed build, one provider', FIRST, (run(1, 'builder', 'failed'),), (), able(providers=('claude',)),
     RunNext('builder', None, (), 'builds')),
    ('tests fail before a review is spent', {}, (BUILT,), (check('tests', 'changes', findings=(BAD,)),), able(),
     RunNext('builder', 'claude', (BAD,), 'builds')),
    ('review says no', {}, (BUILT,), (TESTED, check('review', 'changes', findings=(BAD,))), able(),
     RunNext('builder', 'claude', (BAD,), 'builds')),
    ('three builds', dict(builds_used=3), (BUILT,), (check('tests', 'changes'),), able(), 'want'),
    ('the Mac check has its own count', dict(needs=('mac',), builds_used=3), (BUILT,),
     (TESTED, check('mac', 'changes', findings=(BAD,))), able(), RunNext('builder', 'claude', (BAD,), 'mac')),
    ('eight Mac rounds', dict(needs=('mac',), mac_rounds=8), (BUILT,), (TESTED, check('mac', 'changes')),
     able(), 'want'),
    ('a repaired template is used again, not one from another scope', FIRST,
     (blocked(1, 'builder', Missing('tool', 'python', '')), run(2, 'other', out='c2', scope_hash='s2')), (), able(BUILDER, OTHER),
     RunNext('builder', 'claude', (), 'faults')),
    # Access that a person refused.
    ('asked again', REFUSED, (LACKS, AGAIN_LACKS), (), able(BUILDER, DATABASE), 'repeats:builder'),
    ('asked again as a service', REFUSED, (LACKS, blocked(2, 'builder', Missing('service', 'postgres', ''))), (),
     able(BUILDER, DATABASE), 'repeats:builder'),
    ('it goes on without', CLEARED, (LACKS, AGAIN_LACKS), (), able(BUILDER, DATABASE), RunNext('builder')),
    ('and asks once more', CLEARED, (LACKS, AGAIN_LACKS, blocked(3, 'builder', ACCESS)), (), able(BUILDER, DATABASE),
     'repeats:builder'),
    ('other access is a new question', REFUSED, (LACKS, blocked(2, 'builder', ACCESS, Missing('access', 'network', ''))), (),
     able(replace(BUILDER, network='none'), BUILDER), 'more'),
    ('another scope may ask', dict(REFUSED, scope_hash='s2', approval=Approval('op', 'board', 's2', 1)),
     (LACKS, replace(AGAIN_LACKS, scope_hash='s2')), (), able(BUILDER, DATABASE), 'more'),
    ('what only Forge can set up was cleared', dict(FIRST, decisions=(decided('resume', kind='do'),)),
     (blocked(1, 'builder', Missing('answer', 'Can you install it?', '')),), (), able(), RunNext('builder')),
    # The base went back to one that was judged before.
    ('a risk on another base is asked about', {}, (BUILT, *BEFORE, replace(RISKY, id='r4', ordinal=4, base_oid='b0')),
     (*JUDGED, check('security', 'ask', base_oid='b0', run_id='r4', source=(4,))), able(), 'risk'),
    ('an accepted one is not', {}, (BUILT, *BEFORE, replace(RISKY, id='r4', ordinal=4, base_oid='b0')),
     (*JUDGED, check('security', base_oid='b0', run_id='r4', source=(4, 1))), able(), MergeNext()),
    ('a vague one is judged again', {}, (BUILT, *BEFORE, replace(VAGUE, id='r4', ordinal=4, base_oid='b0')),
     (*JUDGED, check('security', 'ask', base_oid='b0', run_id='r4', source=(4,))), able(), RunNext('security', 'claude')),
    ('changes on another base are built', {}, (BUILT, *BEFORE, run(4, 'reviewer', base_oid='b0')),
     (*JUDGED, check('review', 'changes', base_oid='b0', run_id='r4', source=(4,), findings=(BAD,))), able(),
     RunNext('builder', 'claude', (BAD,), 'builds')),
    # Limits and risk.
    ('no minutes left', dict(minutes_used=240), (BUILT,), (TESTED,), able(), 'more'),
    ('less than a minute left', dict(minutes_used=239.5), (BUILT,), (TESTED,), able(), 'more'),
    ('no minutes needed to merge', dict(minutes_used=240), (BUILT,), PASSED, able(), MergeNext()),
    ('a risk is asked about', {}, (BUILT, RISKY), (TESTED, REVIEWED, ASKS), able(), 'risk'),
    ('a risk nobody described', {}, (BUILT, VAGUE), (TESTED, REVIEWED, ASKS), able(), RunNext('security', 'claude')),
    ('nobody described it twice', {}, (BUILT, VAGUE, VAGUER), (TESTED, REVIEWED, ASKS_AGAIN), able(), 'undescribed-risk:r3'),
    ('that problem was cleared', AGAIN, (BUILT, VAGUE, VAGUER), (TESTED, REVIEWED, ASKS_AGAIN), able(),
     RunNext('security', 'claude')),
    ('the new check had a fault', {}, (BUILT, VAGUE, run(3, 'security', 'failed', fault='forge')), (TESTED, REVIEWED, ASKS),
     able(), RunNext('security', 'claude', (), 'faults')),
    ('a vague risk on another base', {}, (BUILT, replace(VAGUE, base_oid='b0'), VAGUER), (TESTED, REVIEWED, ASKS_AGAIN), able(),
     RunNext('security', 'claude')),
    ('a risk was refused', dict(decisions=(decided('retry', 'check:security:c1', 'risk'),)), (BUILT, run(2, 'security', result=Result('done', '', concern=CONCERN))),
     (TESTED, REVIEWED, check('security', 'ask', run_id='r2')), able(),
     RunNext('builder', 'claude', note('Do it without this risk: Agents stay signed in for 30 days.'), 'builds')),
    ('a refusal for another commit', dict(decisions=(decided('retry', 'check:security:c0', 'risk'),)), (BUILT, RISKY),
     (TESTED, REVIEWED, ASKS), able(), 'risk'),
    ('a stop is not a fault', dict(FIRST, faults_used=2), (run(1, 'builder', 'stopped'),), (), able(),
     RunNext('builder')),
    ('a renamed template keeps its runs', {}, (run(1, 'gone', out='c1'),), (TESTED,), able(), RunNext('reviewer', 'claude')),
)


class Table(unittest.TestCase):
    def test_every_row(self):
        for name, changes, runs, checks, available, expected in TABLE:
            with self.subTest(name):
                step = after(work(**changes), runs, checks, available)
                if isinstance(expected, str):
                    got = step.question.kind if isinstance(step, AskNext) else getattr(step, 'key', step)
                    self.assertEqual(got, expected)
                elif isinstance(expected, type):
                    self.assertIsInstance(step, expected)
                else:
                    self.assertEqual(step, expected)

    def test_a_refused_risk_is_remembered_through_a_fault(self):
        runs = (BUILT, run(2, 'security', result=Result('done', '', concern=CONCERN)),
                run(3, 'builder', None, fault='forge'))
        refused = work(decisions=(decided('retry', 'check:security:c1', 'risk'),))
        step = after(refused, runs, (TESTED, REVIEWED, check('security', 'ask', run_id='r2')), able())
        self.assertIn('Agents stay signed in', step.findings[0].problem)

    def test_every_wait_starts_with_a_word_the_engine_knows(self):
        known = {'finished', 'approval', 'answer', 'problem', 'worker', 'publish', 'check', 'verdict', 'provider', 'merge'}
        steps = [after(work(**row[1]), *row[2:5]) for row in TABLE]
        found = {step.why.split()[0] for step in steps if isinstance(step, WaitNext)}
        self.assertLessEqual(found, known)
        self.assertGreater(len(found), 6)

    def test_access_grows_by_exactly_what_was_approved(self):
        offline = replace(blocked(1, 'builder', ACCESS), access=('write', 'none', ()))
        home = replace(BUILDER, network='none')
        exact = replace(DATABASE, network='none')
        more = replace(exact, name='more', services=('postgres', 'redis'))
        approved = work(**dict(FIRST, needs=('postgres',)))
        for wider in (DATABASE, more):
            for item in (work(**FIRST), approved):
                self.assertEqual(after(item, (offline,), (), able(home, wider)).key, 'missing:postgres')
        self.assertIsInstance(after(work(**FIRST), (offline,), (), able(home, exact, DATABASE, more)), AskNext)
        self.assertEqual(after(approved, (offline,), (), able(home, exact, DATABASE, more)).template, 'database')
        # The approval makes a new scope: the first run there is held to the same rule.
        fresh = replace(approved, scope_hash='s2', approval=Approval('op', 'board', 's2', 1))
        self.assertEqual(after(fresh, (offline,), (), able(home, DATABASE)).key, 'missing:postgres')
        self.assertEqual(after(fresh, (offline,), (), able(home, exact)).template, 'database')
        # A missing tool never brings the network with it.
        tool = replace(offline, result=Result('blocked', '', missing=(Missing('tool', 'network', ''),)))
        self.assertEqual(after(work(**FIRST), (tool,), (), able(home, OTHER)).key, 'missing:network')

    def test_an_edit_is_explained_before_it_is_asked_about(self):
        everyone, said = able(*BASIC, PLANNER), 'Sign-in now also covers guests.'
        edited = work(issues=(Issue(1, 'Sign-in', 'Old.', 'a', 'b', None, 'Sign-in', 'New.'),))
        told = run(2, 'planner', saw=((1, 'b'),), result=Result('done', '', difference=said))
        silent = replace(told, result=None, ending='failed')
        busy = run(2, 'builder', None, state='running')
        for name, runs, expected in (
                ('nobody said it yet', (BUILT,), None), ('a worker must stop first', (BUILT, busy), None),
                ('it is being said', (BUILT, replace(told, state='running', ending=None)), WaitNext),
                ('said', (BUILT, told), said),
                ('said about another change to the same text', (BUILT, replace(told, scope_hash='s0')), None),
                ('said about an older text', (BUILT, replace(told, saw=((1, 'x'),))), None),
                ('refused once', (BUILT, silent), None),
                ('refused twice', (BUILT, silent, replace(silent, id='r3', ordinal=3)), 'Build the new version?')):
            with self.subTest(name):
                step = after(edited, runs, PASSED, everyone)
                if expected is None:
                    self.assertEqual(step, RunNext('planner'))
                elif expected is WaitNext:
                    self.assertIsInstance(step, WaitNext)
                else:
                    self.assertIn(expected, step.question.about + step.question.question)
        for changes, available in ((dict(minutes_used=240), everyone), ({}, able()), ({}, able(PLANNER, providers=()))):
            self.assertIsInstance(after(replace(edited, **changes), (BUILT,), (), available), AskNext)

    def test_an_open_question_about_an_older_edit_is_replaced(self):
        edited = work(issues=(Issue(1, 'Sign-in', '', 'a', 'b'),))
        shown = replace(questions.issue_changed(edited, {}), scope_hash='s', commit_oid='c1')
        waiting = replace(edited, state='waiting', ask=shown)
        self.assertIsInstance(after(waiting, (BUILT,), (), able()), WaitNext)
        again = replace(waiting, issues=(Issue(1, 'Sign-in', '', 'a', 'c'),))
        self.assertIsInstance(after(again, (BUILT,), (), able()), AskNext)
        other = replace(again, ask=replace(questions.more_minutes(edited), scope_hash='s', commit_oid='c1'))
        self.assertEqual(after(other, (BUILT,), (), able()).question.answers[0].do, 'use_new_text')


class Paper(unittest.TestCase):
    """The four real cases of the contract."""
    def follow(self, *checks, runs=(BUILT,), **changes):
        return after(work(**changes), runs, checks, able())

    def test_the_installations_test_issue(self):
        setup = Approval('op', 'setup', 's', 0)
        self.assertEqual(after(work(**EMPTY, approval=setup), (), (), able()).template, 'builder')
        self.assertEqual('publish', self.follow(approval=setup, runs=(replace(BUILT, published_oid=None),)).why)
        self.assertEqual(self.follow(TESTED, approval=setup).template, 'reviewer')
        self.assertEqual(self.follow(TESTED, REVIEWED, approval=setup).template, 'security')
        self.assertEqual(self.follow(*PASSED, approval=setup), MergeNext())

    def test_reviewed_then_fixed_then_reviewed_again(self):
        old = (TESTED, check('review', 'changes', findings=(BAD,)))
        self.assertEqual(self.follow(*old), RunNext('builder', 'claude', (BAD,), 'builds'))
        runs = (BUILT, run(2, 'reviewer', provider='codex'), run(3, 'builder', provider='codex', out='c2'))
        self.assertEqual(self.follow(*old, check('tests', commit='c2'), runs=runs, head_oid='c2'),
                         RunNext('reviewer', 'codex'))
        new = [check(name, commit='c2') for name in ('tests', 'review', 'security')]
        self.assertEqual(self.follow(*old, *new, runs=runs, head_oid='c2'), MergeNext())

    def test_a_missing_tool_is_a_problem_and_never_a_question(self):
        step = self.follow(TESTED, runs=(BUILT, blocked(2, 'reviewer', TOOL)))
        self.assertEqual(step, ProblemNext('missing:sqlite>=3.51.3', 'No worker has everything this work needs.'))
        self.assertIsInstance(self.follow(TESTED, problem=step.text), WaitNext)

    def test_one_of_three_issues_changes_after_ready(self):
        issues = tuple(Issue(n, f'Part {n}', '', 'a', 'b' if n == 2 else 'a') for n in (1, 2, 3))
        busy = (BUILT, run(2, 'reviewer', None, state='running'))
        question = self.follow(TESTED, runs=busy, issues=issues).question
        self.assertEqual([a.do for a in question.answers], ['use_new_text', 'keep_text', 'drop'])
        self.assertEqual([text[0] for text in question.issue_texts], [2])
        kept = tuple(replace(i, seen_hash=i.latest_hash) for i in issues)
        self.assertEqual(self.follow(TESTED, issues=kept).template, 'reviewer')


SEEDS = 190


class World:
    """The engine, GitHub and the operator around the real rules of the store, with every event chosen by `pick`.

    `truth` is kept apart from the store, so that a merge is judged by what really happened.
    """
    MISSING = (TOOL, ACCESS, UNCLEAR, Missing('service', 'redis', ''), Missing('tool', 'git', ''),
               Missing('access', 'the moon', ''), Missing('answer', 'Can you add sqlite?', ''),
               Missing('answer', 'Which login?', ''), *(Missing('answer', f'Which size, {n}?', '') for n in range(3)))
    OPERATOR = Actor('op', 'operator')
    clock = 1

    def __init__(self, db, pick, number):
        self.db, self.pick, self.number = db, pick, number
        self.steps, self.outside_events, self.explained = 0, 0, Counter()
        self.available = able(*BASIC, PLANNER, OTHER, DATABASE, WIDE)
        self.author, self.truth, self.bases = {}, {}, ['b0']
        # Against a head and scope, on any base: open risks, what a person accepted, and who wanted changes.
        self.flagged, self.accepted, self.rejected = defaultdict(set), defaultdict(set), set()
        self.refused = defaultdict(set)  # Access, by scope.
        self.quiet = []      # Runs since a person, a repair or GitHub last changed anything.
        self.answered = None
        self.issues = {n: f'Quiet nights {n}' for n in range(pick([1, 1, 2]))}
        self.id = self.do(store.propose, repository_id=1, issues=[(n + 1, t, 'Text 0.') for n, t in self.issues.items()],
                          goal='Let people sleep', done_when=['It is quiet'], risk='normal',
                          needs=pick([(), (), ('mac',), ('postgres',)]), base_branch='main')
        self.do(store.approve, self.id, scope_hash=self.work.scope_hash, actor=self.OPERATOR, labeled_at=2, edited_at=1)

    def do(self, operation, *args, **values):
        World.clock += 1
        return operation(self.db, *args, now=World.clock, **values)

    @property
    def work(self):
        return store.get(self.db, self.id)

    def exact(self):
        return self.work.head_oid, self.work.base_oid, self.work.scope_hash

    def step(self):
        self.steps += 1
        if self.outside_events < 12:
            self.outside(self.pick([None] * 60 + ['base'] * 6 + ['provider'] + ['edit'] * 3))
        seen = store.snapshot(self.db)
        work = next(w for w in seen.works if w.id == self.id)
        if work.state == 'finished':
            return
        step = after(work, seen.runs, seen.checks, self.available)
        assert step == after(work, seen.runs[::-1], seen.checks[::-1], self.available), 'depends on order'
        live = next((r for r in seen.runs if r.work_id == self.id and r.state != 'ended'), None)
        if live and not isinstance(step, WaitNext):
            assert store.changed_issues(work), 'stopped a worker for nothing'
            return self.end(live, 'stopped')
        if self.answered and isinstance(step, AskNext):
            assert step.question.question != self.answered, 'asked twice'
        self.answered = None
        {RunNext: self.start, AskNext: self.ask, ProblemNext: self.problem,
         WaitNext: self.wait, MergeNext: self.merge}[type(step)](step, live)

    def outside(self, event):
        work = self.work
        self.outside_events += event is not None
        if event == 'base' and work.state == 'checking' and not store.changed_issues(work):
            self.quiet = []
            self.do(store.published, self.id, version=work.version, branch=work.branch, pull_number=work.pull_number,
                    head_oid=work.head_oid, base_oid=self.pick([f'b{World.clock}', *self.bases]), base_ref='main')
            self.bases = sorted({*self.bases, self.work.base_oid})
        elif event == 'edit':
            self.quiet, self.answered = [], None
            self.edit(self.pick([0, 0, 1, 2, 3]))
        elif event == 'provider':
            self.available = replace(self.available, providers=(self.pick(['claude', 'codex']),))

    def edit(self, text):
        """Text 0 is what was approved first, so an edit is often undone."""
        number = self.pick(list(self.issues))
        self.do(store.observe_issue, 1, number + 1, title=self.issues[number], body=f'Text {text}.', closed=False)

    def start(self, step, _):
        work, changed = self.work, store.changed_issues(self.work)
        kind = next(t for t in self.available.templates if t.name == step.template)
        provider = self.pick([p for p in self.available.providers if p != step.avoid_provider])
        if kind.returns == 'plan':
            self.explained[work.scope_hash, changed] += 1
            assert self.explained[work.scope_hash, changed] <= 2, 'the same text explained again and again'
        elif kind.returns != 'change':
            assert provider != self.author[work.head_oid], 'the builder judged its own work'
            assert self.truth.get(('tests', *self.exact())) == 'pass', 'a verdict before the tests passed'
        self.quiet.append((step.template, step.findings, *self.exact(), changed))
        builds = MAX_BUILDS + ('mac' in work.needs) * MAX_MAC_ROUNDS
        same = MAX_FAULT_RETRIES + (builds if kind.returns == 'change' else 2 if kind.returns == 'security' else 1)
        assert self.quiet.count(self.quiet[-1]) <= same, 'the same run again and again'
        assert len(self.quiet) <= 3 * (MAX_BUILDS + MAX_MAC_ROUNDS) + MAX_FAULT_RETRIES + MAX_SWAPS, 'too many runs'
        name = f'{self.number}-{World.clock}'
        # The store refuses a run over any limit, by the wrong provider, or on another commit.
        self.do(store.start_run, self.id, version=work.version, template=kind, provider=provider, model=None,
                input_oid=work.head_oid or 'start', base_oid=work.base_oid or 'b0', container=name, slot=name,
                counts=step.counts)
        raised = [name for name, (column, _) in store.COUNTERS.items() if getattr(self.work, column) > getattr(work, column)]
        # The store works the count out by itself, and is milder just after an edit or an answer. Never stricter.
        assert raised == [step.counts] or not raised and step.counts in (None, 'faults', 'swaps'), (raised, step.counts)

    def finish(self, run):
        """A worker ends in any way it can."""
        kind = next(t for t in self.available.templates if t.name == run.template).returns
        ending = self.pick(['done'] * 8 + ['failed', 'blocked', 'blocked', 'forge', 'provider'])
        if ending in ('forge', 'provider'):
            return self.end(run, 'failed', fault=ending)
        if ending == 'blocked':
            return self.end(run, ending, result=Result('blocked', '', missing=(self.pick(self.MISSING),)))
        if ending != 'done':
            return self.end(run, ending, result=Result('failed', '', why='stuck') if ending == 'failed' else None)
        if kind == 'change':
            return self.end(run, ending, result=Result('done', ''), output_oid=f'own-{World.clock}')
        if kind == 'plan':
            said = [self.pick(['Now covers `x`.', 'Now covers weekends.']) for _ in run.saw]
            return self.end(run, ending, result=Result('done', '', difference='\n'.join(said)))
        concern = self.pick([*CONCERNS, UNDESCRIBED]) if kind == 'security' else None
        result = Result('done', '', verdict=self.pick(['pass', 'pass', 'changes']), concern=concern)
        self.end(run, ending, result=result)
        seen = store.snapshot(self.db)
        if next(r for r in seen.runs if r.id == run.id).ending == 'done':  # Not when an edit came in meanwhile.
            this = run.input_oid, run.scope_hash
            if concern:
                self.flagged[this] |= {*concern.areas} - self.accepted[this] if concern.areas else {'other'}
            if result.verdict == 'changes':
                self.rejected.add((kind, *this))
            risky = kind == 'security' and self.flagged[this]
            self.record('review' if kind == 'verdict' else 'security', None, (run.ordinal,),
                        (run.input_oid, run.base_oid, run.scope_hash), run.id,
                        truth='changes' if (kind, *this) in self.rejected else 'ask' if risky else 'pass')

    def end(self, run, ending, **values):
        self.do(store.end_run, run.id, fence=run.fence, ending=ending, minutes=self.pick([0.5, 5, 20]), **values)
        self.do(store.release, run.id)

    def record(self, name, verdict, source, exact, run_id=None, truth=None):
        head, base, scope = exact
        assert self.do(store.record_check, self.id, name, commit_oid=head, base_oid=base, scope_hash=scope,
                       verdict=verdict, source=source, run_id=run_id)
        self.truth[(name, head, base, scope)] = truth or verdict

    def ask(self, step, _):
        question = questions.validate(step.question)
        asked = {name for item in question.answers if item.do == 'allow_access' for name in item.value}
        assert not asked & self.refused[self.work.scope_hash], 'asked again for what was refused'
        for old in self.work.decisions:
            if question.kind == old.kind == 'want' and question.subject[:4] == old.subject[:4] == 'run:':
                assert old.question != question.question, 'asked again after an answer'
        last = next((r for r in store.snapshot(self.db).runs if r.work_id == self.id), None)
        if self.quiet and last.fault:  # Nothing has happened since the fault.
            assert question.answers[0].do in ('more_minutes', 'use_new_text'), 'asked about a fault'
        if question.kind == 'risk':  # It shows every open risk, and none that was accepted.
            said = question.question + question.about
            shown = {name for name in RISK_WORDS if RISK_WORDS[name] in said or RISK_QUESTIONS[name] in said}
            assert shown == self.flagged[self.work.head_oid, self.work.scope_hash], shown
        self.do(store.ask, self.id, question, version=self.work.version)
        if question.issue_texts:
            assert question.issue_texts == self.work.ask.issue_texts, 'showed another text'

    def problem(self, step, _):
        assert not questions.technical(step.text)
        store.set_problem(self.db, self.id, version=self.work.version, key=step.key, text=step.text)

    def wait(self, step, live):
        """Every wait must be one that the world can end."""
        work = self.work
        if live:
            self.finish(live)
        elif step.why == 'answer':
            answer = self.pick(work.ask.answers[:-1] * 5 + work.ask.answers[-1:])
            if answer.do == 'accept_risk':
                this = work.head_oid, work.scope_hash
                self.truth.update({key: 'pass' for key, said in self.truth.items()  # On any base.
                                   if key[0] == 'security' and (key[1], key[3]) == this and said == 'ask'})
                self.accepted[this] |= self.flagged.pop(this)
            if answer.do == 'resume' and work.ask.kind == 'more':
                self.refused[work.scope_hash] |= {name for item in work.ask.answers if item.do == 'allow_access' for name in item.value}
            self.do(store.answer, self.id, ask_id=work.ask.id, answer_id=answer.id, actor=self.OPERATOR)
            self.quiet, self.answered = [], work.ask.question
        elif step.why == 'problem':
            # Whoever looks after Forge adds what was missing to every template.
            names = tuple(work.problem_key.split(':', 1)[1].split(',')) if 'missing:' in work.problem_key else ()
            names = tuple(name for name in names if ' ' not in name)
            self.available = replace(self.available, templates=tuple(
                replace(t, tools=t.tools + names) for t in self.available.templates))
            store.clear_problem(self.db, work.problem_key)
            self.quiet = []
            now = self.work
            assert (now.needs, now.scope_hash, now.approval) == (work.needs, work.scope_hash, work.approval), 'granted something'
        elif step.why == 'publish':
            build = next(r for r in store.snapshot(self.db).runs if r.work_id == self.id and r.output_oid and r.ending == 'done')
            head = build.published_oid or f'signed-{World.clock}'
            self.db.execute('INSERT OR IGNORE INTO publication_intents '
                            "VALUES(?,?,?,?,'{}',?,'{}','{}','{}','confirmed',NULL,1,1,1)",
                            ('i' + build.id, build.id, self.id, build.fence, 'd' * 64))
            self.db.execute("INSERT OR IGNORE INTO publication_receipts VALUES(?,json_object('head_oid',?,"
                            "'repository_id',1,'branch','forge','pull_number',?),1)", ('i' + build.id, head, self.number))
            self.author[head] = build.provider
            self.do(store.published, self.id, version=work.version, branch='forge', pull_number=self.number,
                    head_oid=head, base_oid=work.base_oid or 'b0', base_ref='main')
        elif step.why in ('check tests', 'check mac'):
            self.record(step.why.split()[1], self.pick(['pass', 'pass', 'changes']),
                        (World.clock, World.clock, 1), self.exact())
        elif step.why == 'provider':
            self.available = replace(self.available, providers=('claude', 'codex'))
        else:
            raise AssertionError(f'stuck: {step.why}')

    def merge(self, step, _):
        work, exact = self.work, self.exact()
        for name in work.required:
            assert self.truth.get((name, *exact)) == 'pass', f'merged without {name}'
        this = work.head_oid, work.scope_hash
        assert not self.flagged[this], 'merged with a risk that nobody accepted'
        assert not {('verdict', *this), ('security', *this)} & self.rejected, 'merged what a check refused'
        assert work.approved and not store.changed_issues(work)
        key = f'merge-{self.id}'
        effect = self.do(store.intend, self.id, key=key, kind='merge', payload=dict(head_oid=exact[0], base_oid=exact[1]))
        self.do(store.claim_merge, effect, base_ref='main')
        assert self.do(store.merged, self.id, pull_number=work.pull_number, head_oid=exact[0], merge_oid='m',
                       actor=Actor('forge', 'github', 'Bot'))


class Walk(unittest.TestCase):
    def setUp(self):
        """The real schema, in memory: thousands of small transactions would wear out a disk."""
        with tempfile.TemporaryDirectory() as directory:
            made = CoreStore.create(Path(directory).resolve())
            blank = sqlite3.connect(':memory:')
            with made.read_snapshot() as source:
                blank.executescript(''.join(f'{row[0]};\n' for row in source.execute(
                    "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' ORDER BY rowid")))
        blank.execute("INSERT INTO repositories VALUES(1,'o/r',1)")
        blank.execute("INSERT INTO operator_identities VALUES('1',1,'op',1,1)")
        blank.commit()
        self.blank = blank.serialize()
        blank.close()

    def world(self, seed):
        db = sqlite3.connect(':memory:', isolation_level=None)
        self.addCleanup(db.close)
        db.deserialize(self.blank)
        db.row_factory = sqlite3.Row
        return World(db, random.Random(seed).choice, seed)

    def test_an_undone_edit_puts_the_work_back(self):
        world = self.world(1)
        world.pick = lambda options: options[0]  # Nothing goes wrong.
        while world.work.state != 'checking':
            world.step()
        world.edit(1)
        while world.work.state != 'waiting':
            world.step()
        world.edit(0)
        self.assertEqual((world.work.state, world.work.ask), ('checking', None))
        while world.work.state != 'finished':
            world.step()
            self.assertLess(world.steps, 60)
        self.assertEqual(world.work.outcome, 'merged')

    def test_a_risk_nobody_described_is_judged_again(self):
        world = self.world(1)
        world.pick = lambda options: UNDESCRIBED if UNDESCRIBED in options else options[0]
        while not world.work.problem:
            world.step()
        first = world.work.problem_key
        self.assertTrue(first.startswith('undescribed-risk:'))
        self.assertIsNone(world.work.ask)
        world.step()  # The problem is cleared.
        world.pick = lambda options: CONCERN if CONCERN in options else options[0]
        while not world.work.ask:
            world.step()
            self.assertIsNone(world.work.problem)
        self.assertEqual(world.work.ask.about, CONCERN.about)
        judged = [r for r in store.snapshot(world.db).runs if r.returns == 'security']
        self.assertEqual([r.input_oid for r in judged], [world.work.head_oid] * 3)

    def test_refused_access_then_a_new_scope(self):
        """Seed 2216 once made recovery start a run that the store refused."""
        world = self.world(2216)
        while world.work.state != 'finished':
            world.step()

    def test_every_story_ends_within_the_limits(self):
        outcomes = Counter()
        for seed in range(1, SEEDS + 1):
            world = self.world(seed)
            try:
                while world.work.state != 'finished':
                    world.step()
                    assert world.steps < 1500, 'never ends'
            except Exception as error:
                raise AssertionError(f'seed {seed}, step {world.steps}: {error!r}') from error
            outcomes[world.work.outcome] += 1
        self.assertGreater(outcomes['merged'], SEEDS // 4, outcomes)
        self.assertGreater(outcomes['dropped'], SEEDS // 20, outcomes)


if __name__ == '__main__':
    unittest.main()
