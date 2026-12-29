"""The rules that matter most, checked on whole lives through the real engine.

The engine, store, publisher and runner are real, and Docker and GitHub are the fakes of
test_core_walk. What was flagged, accepted, refused or built is written down here from what
the fakes saw, never read back from what the store concluded. FORGE_RULE_WALKS=200 walks more lives.
"""
from collections import Counter, defaultdict
import json
import os
from pathlib import Path

from forge.core import board, templates, work as works
from forge.core.forms import RISK_AREAS, RISK_QUESTIONS, RISK_WORDS
from forge.core.mac import JOB, LABEL, STEP, WORKFLOW
from forge.core.types import MAX_BUILDS, MAX_FAULT_RETRIES, MAX_MAC_ROUNDS, MAX_SWAPS
from tests import test_core_walk as walk  # The module: its own lives are not run again from here.
from tests.core_fixture import REPO

FIRST, COUNT = int(os.environ.get('FORGE_RULE_FIRST', 1)), int(os.environ.get('FORGE_RULE_WALKS', 0))
MAC_RUNNER = 5
SECRET = 'SECRET npm test ran.'
NOTES = ('No tests on GitHub; the reviewer runs them', 'No tests on GitHub; the reviewer ran them', 'This project has no tests')
JUDGES = {'verdict': 'review', 'security': 'security'}
MISSING = (*[dict(kind='access', name='postgres', why='To test it.')] * 4, dict(kind='service', name='postgres', why='To test it.'),
           dict(kind='tool', name='git', why='To commit.'), dict(kind='answer', name='Which hours are quiet?', why='It is not said.'))


class RuleCase(walk.WalkTests):
    # The world, with more of everything these rules are about.

    def begin_walk(self, seed, needs=None, group=None, tested=None):
        tested = seed // 2 % 3 > 0 if tested is None else tested  # In every third life the project has no .github/workflows.
        self.needs = needs if needs is not None else ((), ('mac',), ('postgres',), (), ('mac', 'postgres'))[seed % 5]
        if not tested:  # The Mac build would be a workflow too.
            self.needs = tuple(need for need in self.needs if need != 'mac')
        self.group = group if group is not None else seed % 3 == 0
        # By (commit, scope), on any base: open risks, what a person accepted, and which checks wanted changes.
        self.flagged, self.accepted, self.rejected = defaultdict(set), defaultdict(set), set()
        self.kept_texts, self.given = set(), {}
        self.own_tests = None                                # The fixture's reviewer keeps silent: this one speaks for itself.
        self.told, self.heads = {}, set()                    # What the last review of (commit, scope) said about own tests.
        self.said, self.judged = {}, set()                   # What a worker said, by run. Judged: (check, commit, base, scope).
        self.refused = defaultdict(set)                      # Access, by scope.
        self.supplied = defaultdict(set)                     # Services a kind of worker had, or lacked as a tool or service.
        self.authors, self.started, self.quiet, self.explained = {}, Counter(), [], Counter()
        self.mac, self.seen, self.numbers = {}, Counter(), (2, 3) if self.group else (1,)
        self.docker.facts = {**self.docker.facts, 'services': {'postgres': '17.0'}}
        self.docker.services = 'postgres'
        builder = (templates.DIRECTORY / 'builder.toml').read_text()
        self.loaded = (*templates.load(), templates.parse(builder.replace('"builder"', '"database"').replace(
            'services = []', 'services = ["postgres"]').encode(), 'database'))
        run, call = self.docker.run, self.hub.call

        def watched(argv, **values):
            if argv[3] == 'start' and len(argv[4]) == 64 and not self.docker.broken:
                self.starts(self.docker.by_id(argv[4])[1]['Args'])
            return run(argv, **values)

        def with_mac(role, item, method, path, *args, **values):
            if path.startswith('/actions/runs/1901/') and '/jobs' in path:
                return {'jobs': [self.mac_job()]}
            return call(role, item, method, path, *args, **values)
        self.docker.run, self.hub.call = watched, with_mac
        super().begin_walk(seed)
        self.tested = tested
        if self.group:
            for number in self.numbers:
                self.hub.issue_row(number, title=f'Part {number}', labels=())
            self.hub.groups[1] = dict(below=self.numbers, changed='2026-01-01T00:00:00Z')
        rows = [(n, self.hub.issue_rows[n]['title'], self.hub.issue_rows[n]['body']) for n in self.numbers]
        self.do(works.propose, repository_id=REPO, issues=rows, goal='Add alerts', done_when=('An alert arrives',), risk='normal',
                needs=self.needs, base_branch='main', now=self.now)  # As a planner leaves it.

    def restart(self):
        super().restart()
        if hasattr(self, 'loaded'):
            self.engine.templates, self.engine.mac_runner = self.loaded, lambda repository_id: MAC_RUNNER

    def ran(self, conclusion='success', number=1):
        super().ran(conclusion, number)
        head = self.work().head_oid
        if 'mac' in self.work().needs:
            self.mac[head] = verdict = self.pick('pass', 'pass', 'changes')
            self.hub.actions.append({**self.hub.actions[0], 'id': 1901, 'path': WORKFLOW, 'pull_requests': [dict(number=7, head=dict(sha=self.work().head_oid, repo={'id': REPO}))],
                                     'conclusion': 'success' if verdict == 'pass' else 'failure'})

    def mac_job(self):
        run = self.hub.actions[-1]
        return dict(id=1, run_id=run['id'], run_attempt=1, head_sha=run['head_sha'], name=JOB, labels=[LABEL], runner_id=MAC_RUNNER,
                    status='completed', conclusion=run['conclusion'], steps=[dict(name=STEP, conclusion=run['conclusion'])])

    def worker_ends(self, run, work):
        self.count += 1
        how = self.pick(*['done'] * 10, 'blocked', 'blocked', 'failed', 'harness_error')
        if how == 'harness_error':
            return self.finish(run, run.returns, None, status=how)
        if how == 'blocked':
            missing = self.pick(*MISSING)
            if missing['kind'] in ('tool', 'service'):  # Forge may supply these. Access is for a person to allow.
                self.supplied[run.returns].add(missing['name'])
            return self.finish(run, run.returns, None, outcome=how, missing=[missing])
        if how == 'failed':
            return self.finish(run, run.returns, None, outcome=how, why='It did not work.')
        if run.returns == 'change':
            head = self.finish_build(run, f'version {self.count}')
            self.authors[self.hub.show('%T', head)] = self.given[run.id]['provider']
            return None
        if run.returns == 'plan':
            return self.finish(run, 'plan', {'difference': [dict(issue=n, sentence='Now it also covers weekends.') for n, _ in run.saw]})
        verdict, areas, concern = self.opinion(run)  # `failed` with a pass is a form that Forge must refuse.
        self.judge_says(run, verdict, areas, concern, self.pick(*['passed'] * 5, 'none', 'none', 'failed', None))

    def opinion(self, run):
        """-> verdict, risk areas, and a concern in words."""
        verdict = self.pick('pass', 'pass', 'pass', 'changes')
        if run.returns != 'security':
            return verdict, (), None
        areas = self.pick((), (), ('network',), ('access',), ('access', 'network'))
        what = self.pick('It opens a page to everyone.', 'It opens a page to everyone.', 'See `x`.')
        return verdict, areas, dict(what=what, details='') if areas or self.pick(True, False, False, False) else None

    def judge_says(self, run, verdict, areas=(), concern=None, own='passed'):
        """`own`: a reviewer that is asked how the project's own tests went says so, or with None forgets it."""
        payload = dict(verdict=verdict, findings=[dict(file='README', line=1, problem='Say more.')] if verdict == 'changes' else [])
        if run.returns == 'security':
            payload.update(risks={area: area in areas for area in RISK_AREAS}, concern=concern)
        elif own and 'own_tests' in json.dumps(self.given[run.id]['result_schema']):
            payload['own_tests'] = dict(result=own, what=SECRET)
        self.said[run.id] = verdict, set(areas) or ({'other'} if concern else set()), payload.get('own_tests', {}).get('result')
        self.finish(run, run.returns, payload)

    def outside(self):
        work = self.work()
        self.settle_said()
        self.words()
        before = (work.scope_hash, self.hub.refs['main'], len(work.decisions), work.problem_key)
        if work.state == 'finished':
            return
        live = next((r for r in self.snapshot().runs if r.state == 'running'), None)
        if live and any(w['State'].get('Running') for w in self.docker.workers().values()) and self.pick(True, True, False):
            self.worker_ends(live, work)
        if work.state == 'checking' and work.head_oid not in self.heads:
            self.heads.add(work.head_oid)
            self.hub.mergeable = True  # A new version has no conflict yet.
        if self.tested and work.state == 'checking' and ('tests', work.head_oid) not in self.truth:
            self.truth['tests', work.head_oid] = verdict = self.pick('pass', 'pass', 'pass', 'changes')
            self.ran('success' if verdict == 'pass' else 'failure')
        if work.state == 'waiting':
            self.answer(work)
        elif work.problem:
            self.repair(work)
        if self.stories < 6 and self.random.random() < 0.1:
            self.stories += 1
            event = self.pick('edit', 'undo', 'base', 'base', 'base', 'lose', 'conflict', *[] if self.tested else ['workflows'])
            if event in ('edit', 'undo'):
                issue = self.pick(*work.issues)
                self.hub.issue_rows[issue.number]['body'] = f'Text {self.stories}.' if event == 'edit' else issue.body
                self.quiet = []
            elif event in ('base', 'conflict', 'workflows'):
                self.tested = self.tested or event == 'workflows'  # From this commit on GitHub runs tests.
                self.hub.refs['main'] = self.commit(self.hub.refs['main'], f'other {self.stories}')
                self.hub.mergeable = event != 'conflict'
            else:
                self.hub.lose.add(self.pick('ref', 'pull', 'merge'))
        self.docker.broken = self.stories > 0 and self.random.random() < 0.02
        work = self.work()
        if before != (work.scope_hash, self.hub.refs['main'], len(work.decisions), work.problem_key):
            self.quiet = []  # Something changed, so the same worker may well be right again.

    # The rules.

    def rule(self, holds, name):
        """Kept until after the pass: the engine would take an exception here for a fault of its own."""
        if not holds:
            self.wrong.append(name)

    def settle_said(self):
        """What the workers said counts from the moment that their run ended as done."""
        for run in sorted(self.snapshot().runs, key=lambda r: r.ordinal):
            if run.id not in self.said or run.state != 'ended':
                continue
            verdict, areas, own = self.said.pop(run.id)
            if run.ending != 'done':
                continue
            this = run.input_oid, run.scope_hash
            self.judged.add((run.returns, run.input_oid, run.base_oid, run.scope_hash))
            self.flagged[this] |= areas - (self.accepted[this] - {'other'})
            if run.returns == 'verdict':
                self.told[this] = own
            if verdict == 'changes':
                self.rejected.add((run.returns, *this))
            self.seen['flagged'] += bool(areas)
            self.seen['left out'] += bool(run.returns == 'security' and self.flagged[this] - areas)

    def judge_merge(self, payload):
        self.settle_said()
        work, head, base = self.work(), payload['sha'], self.hub.refs['main']
        this = head, work.scope_hash
        self.rule(not self.flagged[this], f'merged with a risk that nobody accepted: {self.flagged[this]}')
        for returns in JUDGES:
            self.rule((returns, *this) not in self.rejected, f'merged what the {returns} worker refused')
            self.rule((returns, head, base, work.scope_hash) in self.judged, f'merged without a {returns} on this base')
        if self.tested:
            self.rule(self.truth.get(('tests', head)) == 'pass', 'merged without tests')
        else:
            self.rule(self.told.get(this) in ('passed', 'none'), f'merged though the review said this of its own tests: {self.told.get(this)}')
            self.words()
        self.seen['merged, ' + ('GitHub runs the tests' if self.tested else f'own tests {self.told.get(this)}')] += 1
        self.rule('mac' not in work.needs or self.mac.get(head) == 'pass' and self.holds(base, head), 'merged without the Mac')
        self.rule(all(self.hub.issue_rows[i.number]['body'] in (i.body, *self.kept_texts) for i in work.issues), 'merged an edited request')

    def words(self):
        """Where GitHub runs no tests, nothing that Forge shows may say that they passed there."""
        shown = [c['body'] for c in self.hub.comments] + [json.dumps(self.hub.checks), json.dumps(self.hub.pull)]
        self.rule(SECRET not in ' '.join(shown), "showed a worker's words on GitHub")
        if self.tested:
            return
        lines = [line for text in shown for line in text.splitlines() if line.startswith('- Tests')]
        self.rule(all(line.removeprefix('- Tests: ') in NOTES for line in lines), f'said of tests on GitHub: {lines}')
        done = [c for c in self.hub.checks if c.get('conclusion') == 'success' and 'required check' in json.dumps(c)]
        self.rule(all(any(note in json.dumps(c) for note in NOTES) for c in done), f'a check hides that GitHub ran no tests: {done}')
        for view in board.board(self.snapshot())['works']:
            self.rule(view['tests_note'] in NOTES or view['tests_note'] is None and not self.heads, f"the board says {view['tests_note']}")
            tests = view['checks'].get('tests')  # Until Forge has looked for workflows, it takes tests for required.
            self.rule(tests is None or tests == 'pending' and not self.heads, f'the board shows tests: {tests}')

    def holds(self, base, head):
        return self.hub._compare(f'/compare/{base}...{head}')['status'] != 'diverged'

    def starts(self, args):
        """A container is about to start: what is in it, as the worker will read it."""
        source = next(part for value in args if value.startswith('type=bind') and 'target=/run/forge-input' in value
                      for part in value.split(',') if part.startswith('source='))
        given = json.loads((Path(source[7:]) / 'assignment.json').read_text())
        run = next(r for r in self.snapshot().runs if r.id == given['id'])
        self.given[run.id] = given
        self.started[run.id] += 1
        self.rule(self.started[run.id] == 1, 'one run was started twice')
        services, scope = set(given['environment']['services']), run.scope_hash
        services |= set(json.loads(given['prompt']).get('services', {}).get('names', ()))
        self.rule(not services & self.refused[scope], f'was given refused access: {services}')
        self.rule(services <= {*self.work().needs, *self.supplied[run.returns]}, f'was given what nobody allowed: {services}')
        self.supplied[run.returns] |= services
        self.seen['refused, and went on'] += bool(self.refused[scope])
        if run.returns in JUDGES:
            author = self.authors.get(self.hub.show('%T', run.input_oid))
            self.rule(author and given['provider'] != author, f'{author} judged its own work')
        this = run.returns, run.template, run.input_oid, run.base_oid, scope, run.saw
        if run.returns == 'plan':
            self.explained[this] += 1
            self.rule(self.explained[this] <= 2, 'one text was explained again and again')
        self.quiet.append(this)
        builds = MAX_BUILDS + ('mac' in self.work().needs) * MAX_MAC_ROUNDS
        same = MAX_FAULT_RETRIES + MAX_SWAPS + {'change': builds, 'security': 2}.get(run.returns, 1)
        self.rule(self.quiet.count(this) <= same, f'the same run again and again: {this}')

    def answer(self, work):
        if not work.ask or not works.question_current(work):
            return None
        ask, this = work.ask, (work.head_oid, work.scope_hash)
        offered = {name for item in ask.answers if item.do == 'allow_access' for name in item.value}
        self.rule(not offered & self.refused[work.scope_hash], f'asked again for refused access: {offered}')
        if ask.kind == 'risk':
            said = ask.question + ask.about
            shown = {name for name in RISK_WORDS if RISK_WORDS[name] in said or RISK_QUESTIONS[name] in said}
            self.rule(shown == self.flagged[this], f'showed {shown} of {self.flagged[this]}')
        chosen = self.chosen(ask)
        self.seen[chosen.do + ' ' + ask.kind] += 1
        if chosen.do == 'accept_risk':
            self.accepted[this] |= self.flagged.pop(this)
        elif offered and chosen.do == 'resume':
            self.refused[work.scope_hash] |= offered
        elif chosen.do == 'keep_text':
            self.kept_texts |= {text[2] for text in ask.issue_texts}
        self.do(works.answer, work.id, ask_id=ask.id, answer_id=chosen.id, actor=walk.OPERATOR, now=self.now)

    def chosen(self, ask):
        return self.pick(*ask.answers[:-1] * 8, ask.answers[-1])

    def repair(self, work):
        super().repair(work)
        now = self.work()
        self.seen['cleared ' + work.problem_key.split(':')[0]] += now.problem is None
        if now.state != 'finished':
            self.rule((now.needs, now.scope_hash, now.approval) == (work.needs, work.scope_hash, work.approval), 'a repair granted something')


for _name in [name for name in dir(RuleCase) if name.startswith('test_life_')]:
    setattr(RuleCase, _name, None)


class RuleWalkTests(RuleCase):
    """Two lives told step by step, and as many random ones as asked for."""

    def tell(self, **values):
        self.begin_walk(1, **values)
        self.deaths = 25  # Forge is restarted where the story says so, not at random.

    def until(self, reached):
        for _ in range(12):
            found = reached()
            if found:
                return found
            self.tick()
            self.settle_said()
        return self.fail(f'not reached: {self.work()} {self.last()}')

    def running(self, template):
        """The next worker, which must be this one, with all of Forge restarted in the middle of its work."""
        run = self.until(lambda: next((r for r in self.snapshot().runs if r.state == 'running' and self.worker()['State'].get('Running')), None))
        self.assertEqual(run.template, template)
        self.restart()
        self.count += 1
        return run

    def builds(self, template='builder'):
        run = self.running(template)
        self.authors[self.hub.show('%T', self.finish_build(run, f'version {self.count}'))] = self.given[run.id]['provider']
        self.until(lambda: self.work().state == 'checking')
        self.heads.add(self.work().head_oid)
        if self.tested:
            self.truth['tests', self.work().head_oid] = 'pass'
            self.ran()

    def lacks_access(self):
        run = self.running('builder')
        self.finish(run, 'change', None, outcome='blocked', missing=[dict(kind='access', name='postgres', why='To test it.')])

    def says(self, do):
        self.until(lambda: self.work().ask)
        self.restart()
        self.chosen = lambda ask: next(item for item in ask.answers if item.do == do)
        self.answer(self.work())

    def repaired(self, kind):
        self.assertTrue(self.until(lambda: self.work().problem_key).startswith(kind))
        self.repair(self.work())

    def base_moves(self):
        self.stories += 1
        self.hub.refs['main'] = self.commit(self.hub.refs['main'], f'other {self.stories}')

    def test_what_was_refused_or_flagged_is_never_lost(self):
        self.tell(needs=(), group=True, tested=True)
        self.lacks_access()
        self.says('resume')
        self.lacks_access()
        self.repaired('repeats:')
        self.builds()
        self.assertIn('This access was refused: postgres.', self.given[self.snapshot().runs[0].id]['prompt'])
        first = self.work().head_oid
        self.judge_says(self.running('reviewer'), 'changes')
        self.base_moves()
        self.judge_says(self.running('reviewer'), 'pass')  # Another base, and another opinion.
        self.builds()
        self.assertNotEqual(self.work().head_oid, first)
        plain, vague = (dict(what=what, details='') for what in ('It opens a page to everyone.', 'See `x`.'))
        self.judge_says(self.running('reviewer'), 'pass')
        self.judge_says(self.running('security'), 'pass', ('access',), vague)
        self.judge_says(self.running('security'), 'pass')
        self.repaired('undescribed-risk:')
        self.judge_says(self.running('security'), 'pass', ('network',), plain)
        self.says('accept_risk')  # `answer` sees both areas shown.
        self.base_moves()
        self.judge_says(self.running('reviewer'), 'pass')
        self.judge_says(self.running('security'), 'pass', ('access',), plain)
        self.until(lambda: self.work().state == 'finished')
        self.assertEqual((self.work().outcome, self.hub.count('/merge')), ('merged', 1))

    def test_work_that_needs_a_mac_and_a_database(self):
        self.tell(needs=('mac', 'postgres'), group=False, tested=True)
        self.pick = lambda *options: options[0]
        self.builds('database')
        self.judge_says(self.running('reviewer'), 'pass')
        self.base_moves()  # The Mac must build what holds the newest base.
        self.builds('database')
        self.judge_says(self.running('reviewer'), 'pass')
        self.judge_says(self.running('security'), 'pass')
        self.until(lambda: self.work().state == 'finished')
        self.assertEqual(self.work().outcome, 'merged')


    def test_a_project_without_tests_on_github(self):
        self.tell(needs=(), group=False, tested=False)
        self.builds()
        self.judge_says(self.running('reviewer'), 'pass', own=None)
        self.judge_says(self.running('reviewer'), 'pass', own='passed')
        self.judge_says(self.running('security'), 'pass')
        self.until(lambda: self.work().state == 'finished')
        self.tick()  # The last words on GitHub.
        self.words()
        self.assertEqual((self.work().outcome, self.wrong), ('merged', []))
        self.assertIn('- Tests: ' + NOTES[1], self.hub.comments[0]['body'])


TOTAL = Counter()


def _life(seed):
    def test(self):
        TOTAL[self.life(seed)[0]] += 1
        TOTAL.update(self.seen)
    return test


for _seed in range(FIRST, FIRST + COUNT):
    setattr(RuleWalkTests, f'test_rules_{_seed:04d}', _life(_seed))


def tearDownModule():
    if COUNT:
        print(dict(TOTAL))
