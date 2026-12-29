"""Whole lives of a Work through the real engine, store, recovery, publisher and runner.

Docker and GitHub are fakes. Everything else that happens is chosen at random: how a
worker ends, edits, answers, lost responses, a moving base, and a Forge that dies right
before or after any call to Docker, call to GitHub or saved transaction. What really
happened is written down apart from the store, and a merge is judged by that alone.
"""
from collections import Counter
from contextlib import contextmanager
import os
import random

from forge.core import recovery, work as works
from forge.core.forms import RISK_AREAS
from forge.core.people import Actor
from tests.core_fixture import CoreCase

SEEDS = range(1, int(os.environ.get('FORGE_WALKS', 6)) + 1)
OPERATOR = Actor('octo', 'operator')
MISSING = (dict(kind='tool', name='redis', why='To store it.'), dict(kind='tool', name='git', why='To commit.'),
           dict(kind='access', name='postgres', why='To test it.'), dict(kind='answer', name='Which hours are quiet?', why='It is not said.'))


class Died(BaseException):
    """The process is gone. Nothing after this line runs."""


class WalkTests(CoreCase):
    def begin_walk(self, seed):
        self.random, self.armed, self.deaths, self.wrong, self.truth = random.Random(seed), False, 0, [], {}
        self.count, self.problems, self.by_hand, self.stories, self.kept = 0, 0, False, 0, None
        self.next = recovery.after
        self.tested = seed % 2 == 1  # In every other life GitHub runs no tests for the project.
        self.hub.has_workflows = lambda oid: self.tested
        for owner, name in ((self.docker, 'run'), (self.hub, 'call')):
            setattr(owner, name, self.mortal(getattr(owner, name), name == 'call'))
        write = self.store.write

        @contextmanager
        def mortal_write(*args, **values):
            with write(*args, **values) as db:
                yield db
            self.die()
        self.store.write = mortal_write
        self.restart()
        self.engine.set_mode('running')
        self.hub.issue_row(1)

    def pick(self, *options):
        return self.random.choice(options)

    def die(self):
        if self.armed and self.deaths < 25 and self.random.random() < 0.004:
            self.deaths += 1
            raise Died

    def mortal(self, call, github):
        def wrapped(*args, **values):
            self.die()
            if github and args[2] == 'PUT' and args[3].endswith('/merge'):
                self.judge_merge(args[4])
            result = call(*args, **values)
            self.die()
            return result
        return wrapped

    def judge_merge(self, payload):
        work = self.work()
        exact = (payload['sha'], self.hub.refs['main'], work.scope_hash)
        for name, key in (('tests', payload['sha']), ('review', exact), ('security', exact)):
            if self.truth.get((name, key)) != ('pass' if name != 'tests' or self.tested else 'none'):
                self.wrong.append(f'merged without {name}')
        if self.hub.issue_rows[1]['body'] not in (work.issues[0].body, self.kept):
            self.wrong.append('merged a request that was edited')

    def tick(self):
        self.armed = True
        try:
            self.engine.tick()
        except Died:
            self.restart()
        finally:
            self.armed = False
        self.now += self.pick(31, 31, 31, 400)
        if self.random.random() < 0.05:
            self.restart()
        self.assertEqual((self.engine.errors, self.wrong), ({}, []))
        self.assertLessEqual(len(self.docker.workers()), 1)

    # The world around Forge.

    def outside(self):
        work = self.snapshot().works[0] if self.snapshot().works else None
        if work is None or work.state == 'finished':
            return
        live = next((r for r in self.snapshot().runs if r.state == 'running'), None)
        if live and any(w['State'].get('Running') for w in self.docker.workers().values()) and self.pick(True, False):
            self.worker_ends(live, work)
        if work.pull_number and self.hub.pull['head']['ref'] in self.hub.refs:
            head = self.hub.refs[self.hub.pull['head']['ref']]
            if ('tests', head) not in self.truth and work.head_oid == head and self.pick(True, False):
                self.truth['tests', head] = verdict = self.pick('pass', 'pass', 'pass', 'changes') if self.tested else 'none'
                if self.tested:
                    self.ran('success' if verdict == 'pass' else 'failure')
                self.hub.mergeable = True  # A new version has no conflict yet.
        if work.state == 'waiting':
            self.answer(work)
        elif work.problem:
            self.repair(work)
        if self.stories < 6 and self.random.random() < 0.08:
            self.stories += 1
            event = self.pick('edit', 'edit', 'undo', 'base', 'conflict', 'lose', 'lose', 'docker', 'provider')
            if event in ('edit', 'undo'):
                self.hub.issue_rows[1]['body'] = f'Text {self.stories}.' if event == 'edit' else work.issues[0].body
            elif event in ('base', 'conflict'):
                self.hub.refs['main'] = self.commit(self.hub.refs['main'], f'other {self.stories}')
                self.hub.mergeable = event == 'base'
            elif event == 'lose':
                self.hub.lose.add(self.pick('ref', 'pull', 'merge', 'comment', 'check'))
            elif event == 'provider':
                self.pool = [dict(provider=self.pick('claude', 'codex'), model=None)]
        else:
            self.pool = [dict(provider='codex', model=None), dict(provider='claude', model=None)]
        self.docker.broken = self.stories > 0 and self.random.random() < 0.03

    def worker_ends(self, run, work):
        self.count += 1
        how = self.pick(*['done'] * 9, 'failed', 'blocked', 'provider_error', 'harness_error')
        if how in ('provider_error', 'harness_error'):
            return self.finish(run, run.returns, None, status=how)
        if how != 'done':
            return self.finish(run, run.returns, None, outcome=how, why='It did not work.',
                               missing=[self.pick(*MISSING)] if how == 'blocked' else [])
        if run.returns == 'change':
            return self.finish_build(run, f'version {self.count}')
        if run.returns == 'plan':
            return self.finish(run, 'plan', {'difference': [dict(issue=number, sentence='Add alerts now works in another way.')
                                                            for number, _ in run.saw]})
        verdict = self.pick('pass', 'pass', 'pass', 'changes')
        payload = dict(verdict=verdict, findings=[dict(file='README', line=1, problem='Say more.')] if verdict == 'changes' else [])
        name = 'review'
        if run.returns == 'security':
            name, risky = 'security', self.pick(True, False, False)
            payload.update(risks={area: risky and area == 'network' for area in RISK_AREAS},
                           concern=dict(what='It opens a page to everyone.', details='') if risky else None)
            verdict = 'ask' if risky and verdict == 'pass' else verdict
        self.truth[name, (run.input_oid, run.base_oid, run.scope_hash)] = verdict
        self.finish(run, run.returns, payload)

    def answer(self, work):
        if not work.ask or not works.question_current(work) or self.pick(True, False):
            return
        chosen = self.pick(*work.ask.answers[:-1] * 6, work.ask.answers[-1])
        if chosen.do == 'accept_risk':
            for key in [k for k, v in self.truth.items() if k[0] == 'security' and k[1][0] == work.head_oid and v == 'ask']:
                self.truth[key] = 'pass'
        if chosen.do == 'keep_text':  # A person saw this text, and said that the approved one counts.
            self.kept = work.issues[0].latest_body
        self.do(works.answer, work.id, ask_id=work.ask.id, answer_id=chosen.id, actor=OPERATOR, now=self.now)

    def repair(self, work):
        """Whoever looks after Forge."""
        key = work.problem_key
        if key.startswith('merge:'):  # Forge may not send it again. A person looks, and merges.
            self.by_hand = True
            return self.hub.merged('octo', 'User')
        if key.startswith(('tests-', 'wait:', 'pull:')):
            return None  # These end by themselves.
        self.problems += 1
        if self.problems > 4 or key.startswith('publish:'):
            try:
                return self.do(works.drop, work.id, version=work.version, why='It cannot be repaired', now=self.now)
            except works.StoreError:
                return None
        return self.do(works.clear_problem, key, now=self.now)

    def life(self, seed):
        self.begin_walk(seed)
        for step in range(900):
            self.tick()
            if self.snapshot().works and self.work().state == 'finished' and not self.containers.held():
                break
            self.outside()
        else:
            self.fail(f'never ends: {self.work()} {self.last()}')
        self.docker.broken = False
        self.now += 2000
        self.engine.set_mode('draining')
        for _ in range(4):
            self.tick()
            self.now += 1000
        work, runs = self.work(), self.snapshot().runs
        self.assertEqual(self.containers.held(), [])
        self.assertFalse(any(self.docker.resources.values()), 'something was left behind')
        self.assertLessEqual(self.hub.count('/pulls', 'POST'), 1)
        self.assertLessEqual(self.hub.count('/git/commits', 'POST'), sum(r.returns == 'change' and r.ending == 'done' for r in runs))
        self.assertLessEqual(len(self.hub.comments), 1)
        self.assertEqual(work.outcome == 'merged', bool(self.hub.pull and self.hub.pull['merged']))
        if work.outcome == 'merged' and not self.by_hand:
            self.assertGreaterEqual(self.hub.count('/merge'), 1)
        self.assertLess(len(runs), 60)
        return work.outcome, self.deaths


def _life(seed):
    def test(self):
        outcome, deaths = self.life(seed)
        TOTAL[outcome] += 1
        TOTAL['deaths'] += deaths
    return test


TOTAL = Counter()
for _seed in SEEDS:
    setattr(WalkTests, f'test_life_{_seed:03d}', _life(_seed))


def tearDownModule():
    if len(SEEDS) >= 40:  # With enough lives, both ends must have been seen, and many deaths.
        assert TOTAL['merged'] > len(SEEDS) // 4 and TOTAL['dropped'] and TOTAL['deaths'] > len(SEEDS), TOTAL
    if os.environ.get('FORGE_WALKS'):
        print(dict(TOTAL))
