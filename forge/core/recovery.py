"""What comes next for a Work: one pure function, from first build to merge.

`after` reads top to bottom as the life of a Work. It uses only what it is given:
no database, clock, network or randomness. Running again without changing anything
is not recovery, so every way back is counted and ends in a question about the goal
or in a problem for Forge, never in a question about a fault of Forge.
"""
import re
from dataclasses import dataclass

from forge.core import questions
from forge.core.templates import match
from forge.core.types import (
    MAX_BUILDS, MAX_FAULT_RETRIES, MAX_MAC_ROUNDS, MAX_SWAPS,
    AskNext, Concern, Finding, MergeNext, ProblemNext, RunNext, WaitNext)
from forge.core.work import FORGE, bare, changed_issues, may_merge, question_current, refused_access, silent_on_tests, standing

MAX_EXPLAIN_TRIES = 2


def after(work, runs, checks, available):
    """The next step. A WaitNext starts with one fixed word, so that the engine can put a deadline on it."""
    case = Case(work, tuple(sorted((r for r in runs if r.work_id == work.id), key=lambda r: r.ordinal)),
                tuple(c for c in checks if c.work_id == work.id), available)

    if work.state == 'finished':
        return WaitNext('finished')
    if work.ask and question_current(work):
        return WaitNext('answer')
    if not work.approved:
        return WaitNext('approval')
    if work.problem:
        return WaitNext('problem')
    if changed_issues(work):
        return case.explain_change()  # Also while a worker runs: whatever comes next, it must stop first.
    if any(run.state != 'ended' for run in case.runs):
        return WaitNext('worker')

    build = case.last('change')
    if build is None:
        return case.build('builds')
    if build.ending != 'done' or build.fault or not build.output_oid:
        return case.recover(build)
    if build is not [run for run in case.runs if run.returns == 'change'][-1]:
        return case.build('builds')  # An edit was made and undone: what was built since is not this.
    if work.state != 'checking' or build.published_oid is None or build.published_oid != work.head_oid:
        return WaitNext('publish')

    # GitHub's checks first: they cost no worker.
    verdicts = {name: case.verdict(name) for name in work.required}
    if verdicts.get('tests') == 'changes':
        return case.build('builds')
    for name in ('tests', 'mac'):
        if verdicts.get(name, 'pass') not in ('pass', 'changes'):
            return WaitNext(f'check {name}')
    if verdicts.get('mac') == 'changes':
        return case.build('builds' if 'changes' in (verdicts['review'], verdicts['security']) else 'mac')

    for name, returns in (('review', 'verdict'), ('security', 'security')):
        if verdicts[name] == 'changes':
            return case.build('builds')
        if verdicts[name] != 'pass':
            run, check = case.last(returns), case.check(name)
            if verdicts[name] == 'ask' and questions.describes(case.concern(check)):
                return case.ask(questions.risk(work, case.concern(check)))
            if verdicts[name] == 'ask' and run.ending == 'done':  # Nobody can say yes to that. It gets one more run.
                asked = next(r for r in case.runs if r.id == check.run_id)  # Perhaps on another base.
                if len(case.finished(asked)) == 1 or case.decided(f'run:{asked.id}') == 'resume':
                    return case.run(returns)
                return ProblemNext(f'undescribed-risk:{asked.id}',
                                   'The security check could not say in plain words what this change does.')
            if run is None:
                return case.run(returns)
            if run.ending == 'done' and not run.fault:
                if silent_on_tests(work, run):
                    return case.again(run)
                return WaitNext(f'verdict {name}')
            return case.recover(run)
    return MergeNext() if may_merge(work, case.checks) else WaitNext('merge')


@dataclass(frozen=True)
class Case:
    """The four inputs, and the few things recovery needs to know about them."""
    work: object
    runs: tuple      # Oldest first.
    checks: tuple
    available: object

    # What happened.

    def last(self, returns):
        """The newest run of this kind that still counts: same scope, and for a check the same commit."""
        exact = (self.work.head_oid, self.work.base_oid)
        return next((r for r in reversed(self.runs) if r.returns == returns and r.scope_hash == self.work.scope_hash
                     and (returns == 'change' or (r.input_oid, r.base_oid) == exact)), None)

    def finished(self, run):
        """The runs that judged exactly what this one judged."""
        return [r for r in self.runs if r.ending == 'done' and (r.returns, r.input_oid, r.base_oid, r.scope_hash)
                == (run.returns, run.input_oid, run.base_oid, run.scope_hash)]

    def check(self, name):
        return standing(self.work, self.checks).get(name)

    def verdict(self, name):
        """pass, changes, ask or pending. A risk that a person said no to is a `changes`; a yes made it a pass."""
        check = self.check(name)
        if check and check.verdict == 'ask' and self.decided(questions.risk_subject(self.work)) == 'retry':
            return 'changes'
        return check.verdict if check else 'pending'

    def concern(self, check):
        run = next((r for r in self.runs if r.id == check.run_id), None)
        return run.result.concern if run and run.result and run.result.concern else Concern('')

    def decided(self, subject):
        """What a person answered to the newest question about this, or None."""
        return next((d.do for d in reversed(self.work.decisions) if d.subject == subject), None)

    # What to do about it.

    def explain_change(self):
        """The planner says what changed, from the newest text. After two tries Forge shows it itself."""
        changed, said = changed_issues(self.work), {}
        tries = [r for r in self.runs if r.returns == 'plan' and r.scope_hash == self.work.scope_hash
                 and set(changed) <= set(r.saw)]
        if tries and tries[-1].state != 'ended':
            return WaitNext('worker')
        for run in tries:
            lines = run.result.difference.splitlines() if run.result else ()
            if len(lines) == len(run.saw):
                said.update({number: line for (number, _), line in zip(run.saw, lines) if questions.explains(line)})
        planner = self.choose('plan', ())
        if (all(number in said for number, _ in changed) or len(tries) >= MAX_EXPLAIN_TRIES
                or not (planner and self.available.providers and self.has_time())):
            return AskNext(questions.issue_changed(self.work, said))
        return RunNext(planner.name)

    def recover(self, run):
        """The recovery table: a run ended without what it was for."""
        if run.ending == 'stopped':
            return self.run(run.returns)  # Only an edit stops a run, and the edit has been settled.
        if run.ending == 'blocked':
            return self.unblock(run)
        if run.returns == 'change' and not run.fault:
            return self.build('builds')
        return self.again(run)  # A check that failed says nothing about the code.

    def again(self, run, template=None):
        if self.work.faults_used < MAX_FAULT_RETRIES:
            return self.run(run.returns, 'faults', template)
        if run.fault == 'provider':
            return ProblemNext(f'provider:{run.provider}', 'The connection to an AI provider keeps failing.')
        return ProblemNext(f'run:{run.template}', 'A worker keeps stopping before it is done.')

    def unblock(self, run):
        """Tools are for Forge to supply. Then a person is asked one thing, and only once."""
        refused = refused_access(self.work, self.runs)
        missing = [m for m in (run.result.missing if run.result else ()) if m.kind == 'answer' or bare(m.name) not in refused]
        same = next((t for t in self.available.templates if t.name == run.template), None)
        allowed = self.allowed()
        answers = [m for m in missing if m.kind == 'answer']
        access = {requirement(m.name): m for m in missing if m.kind == 'access'}
        if same and offers(same, access):
            access = {}  # It was promised, or has been added since.
        needed = {requirement(m.name) for m in missing if m.kind in ('tool', 'service')} | allowed & set(access)
        swap = None
        if needed and not (same and offers(same, needed)):
            swap = self.choose(run.returns, needed, run)
            if swap is None or self.work.swaps_used >= MAX_SWAPS:
                return self.lacks(needed)

        decision = next((d for d in reversed(self.work.decisions) if d.subject == f'run:{run.id}'), None)
        asked = set(access) - allowed
        if asked and (decision is None or decision.actor == FORGE):
            if self.choose(run.returns, asked, run, asked) is None:
                return self.lacks(asked)
            return self.ask(questions.more_access(self.work, run, access[min(asked)], sorted(asked)))
        if answers and not decision:
            if questions.is_upkeep(self.work, answers[0], self.available.templates):
                return ProblemNext(f'asks:{run.template}', 'A worker needs something that only Forge can set up.')
            question = questions.unclear(self.work, run, answers[0])
            if not questions.answered_before(self.work, question):
                return self.ask(question)
        if not decision and (answers or run.result and len(missing) < len(run.result.missing)):
            return ProblemNext(f'repeats:{run.template}', 'A worker keeps asking what was already answered.')
        if swap:
            return self.run(run.returns, 'swaps', swap)
        keep = same if same and no_wider(same, run, needed, allowed) else None  # It offers what was lacking by now.
        return self.run(run.returns, template=keep) if decision else self.again(run, keep)

    def lacks(self, names):
        return ProblemNext('missing:' + ','.join(sorted(names)), 'No worker has everything this work needs.')

    def ask(self, question):
        """Time first: an answer allows one run, which must then be able to start."""
        return AskNext(question if self.has_time() else questions.more_minutes(self.work))

    def build(self, counts):
        """Build, or build again with what was wrong, until the tries are used up."""
        used, limit = ((self.work.mac_rounds, MAX_MAC_ROUNDS) if counts == 'mac'
                       else (self.work.builds_used, MAX_BUILDS))
        if used >= limit:
            return self.ask(questions.goal_not_reached(self.work, self.findings()))
        return self.run('change', counts)

    def run(self, returns, counts=None, template=None):
        """Every start goes through here: time, template and provider are settled in one place."""
        if not self.has_time():
            return AskNext(questions.more_minutes(self.work))
        before = next((r for r in reversed(self.runs) if r.returns == returns), None)
        template = template or self.choose(returns, self.work.needs, before)
        if template is None and returns != 'change':
            template = self.choose(returns, (), before)  # A check may do without, and says so if not.
        if template is None:
            return self.lacks(self.work.needs or (returns,))
        avoid = self.avoid(returns)
        if not set(self.available.providers) - {avoid}:
            return WaitNext('provider')
        return RunNext(template.name, avoid, self.findings() if returns == 'change' else (), counts)

    def has_time(self):
        return self.work.minutes_limit - self.work.minutes_used >= 1  # A run gets whole minutes.

    def allowed(self):
        return set(map(requirement, self.work.needs))

    def choose(self, returns, names, before=None, asked=()):
        """The template with the least access that offers these names, or the one already in use.

        Never wider than the run `before` it, but for what a person approved or is `asked` to approve.
        """
        fits = [t for t in match((), self.available.templates) if t.returns == returns and offers(t, names)
                and (before is None or no_wider(t, before, names, self.allowed().union(asked)))]
        used = next((r.template for r in reversed(self.runs) if r.template in {t.name for t in fits}), None)
        return next((t for t in fits if used in (None, t.name)), None)

    def avoid(self, returns):
        """A verdict never comes from the provider that built the head. A new build prefers another one."""
        if returns != 'change':
            return next(r.provider for r in reversed(self.runs) if r.published_oid == self.work.head_oid)
        tried = [r.provider for r in self.runs
                 if r.returns == 'change' and r.ending in ('done', 'failed') and not r.fault]
        return tried[-1] if tried and set(self.available.providers) - {tried[-1]} else None

    def findings(self):
        """What the next builder has to put right. A person's answers reach it with the Work."""
        found = []
        for name in self.work.required:
            check = self.check(name)
            if self.verdict(name) != 'changes':
                continue
            if check.verdict == 'ask':
                concern = self.concern(check)
                found.append(Finding('', None, f'Do it without this risk: {concern.about} {concern.details}'.strip()))
            else:
                found += check.findings or [Finding('', None, f'The {name} check failed. {check.url or ""}'.strip())]
        tried = [r for r in self.runs if r.returns == 'change' and r.scope_hash == self.work.scope_hash and not r.fault]
        if tried and tried[-1].ending == 'failed' and tried[-1].result:
            found.append(Finding('', None, tried[-1].result.why))
        return tuple(found)


def requirement(name):
    """A worker's name for a tool or service as templates write it: `SQLite 3.51` is `sqlite>=3.51`."""
    name = name.strip().lower()
    found = re.match(r'([a-z][a-z0-9_-]*)(?:[\s>=v]*(\d+(?:\.\d+)*))?', name)
    return '>='.join(filter(None, found.groups())) if found else name


def offers(template, names):
    if template.network == 'packages':
        names = set(names) - {'network', 'packages'}
    return bool(match(names, (template,)))


def no_wider(new, run, missing, approved):
    """Each capability on its own. A missing service may be added: it lives inside the worker's own sandbox."""
    code, network, services = run.access
    return ((code == 'write' or new.code == 'read')
            and (network == 'packages' or new.network == 'none' or bool(approved & {'network', 'packages'}))
            and set(new.services) <= {*services, *missing, *approved})
