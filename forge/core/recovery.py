"""What comes next for a Work: one pure function, from first build to merge.

`after` reads top to bottom as the life of a Work. It uses only what it is given:
no database, clock, network or randomness. Running again without changing anything
is not recovery, so every way back is counted and ends in a question about the goal
or in a problem for Forge, never in a question about a fault of Forge.
"""
import math
import re
from dataclasses import dataclass

from forge.core import questions
from forge.core.templates import match
from forge.core.work import changed_issues, difference, may_merge, question_current, required_checks
from forge.core.types import (
    MAX_BUILDS, MAX_FAULT_RETRIES, MAX_MAC_ROUNDS, MAX_SWAPS,
    AskNext, Concern, Finding, MergeNext, ProblemNext, RunNext, WaitNext)

MAX_EXPLAIN_TRIES = 2


def after(work, runs, checks, available):
    case = Case(work, tuple(sorted((r for r in runs if r.work_id == work.id), key=lambda r: r.ordinal)),
                tuple(c for c in checks if c.work_id == work.id), available)

    if work.state == 'finished':
        return WaitNext('nothing: finished')
    if (work.state == 'waiting' or work.ask) and (not work.ask or question_current(work)):
        return WaitNext('an answer')
    if not work.approved:
        return WaitNext('approval')
    if work.problem:
        return WaitNext('Forge to be fixed')
    if changed_issues(work):
        return case.explain_change()  # Also while a worker runs: whatever comes next, it must stop first.
    if any(run.state != 'ended' for run in case.runs):
        return WaitNext('the worker')

    build = case.last('change')
    if build is None:
        return case.build('builds')
    if build.ending != 'done' or build.fault or not build.output_oid:
        return case.recover(build, 'change')
    if work.state != 'checking' or build.published_oid is None or build.published_oid != work.head_oid:
        return WaitNext('the commit to be published')

    # GitHub's checks first: they cost no worker.
    verdicts = {name: case.verdict(name) for name in required_checks(work.needs)}
    if verdicts['tests'] == 'changes':
        return case.build('builds')
    for name in ('tests', 'mac'):
        if verdicts.get(name, 'pass') not in ('pass', 'changes'):
            return WaitNext(f'the {name} check')
    if verdicts.get('mac') == 'changes':
        return case.build('mac')

    for name, returns in (('review', 'verdict'), ('security', 'security')):
        if verdicts[name] == 'changes':
            return case.build('builds')
        if verdicts[name] == 'ask':
            return AskNext(questions.risk(work, case.concern(case.check(name)) or Concern('')))
        if verdicts[name] != 'pass':
            run = case.last(returns)
            if run is None:
                return case.run(returns)
            if run.ending == 'done' and not run.fault:
                return WaitNext(f'the {name} verdict to be recorded')
            return case.recover(run, returns)
    return MergeNext() if may_merge(work, case.checks) else WaitNext('the merge rule')


def security_verdict(work, run, runs, checks):
    """What a finished security run says as a Check: pass, changes, or ask when a person must decide.

    A yes stands for the commit it was given on, so the same concern after the base moved is a pass.
    """
    concern = run.result.concern
    if run.result.verdict == 'changes' or concern is None:
        return run.result.verdict
    concerns = {r.id: r.result.concern for r in runs if r.result}
    allowed = (concerns.get(c.run_id) for c in checks if (c.work_id, c.name, c.commit_oid, c.scope_hash, c.verdict)
               == (work.id, 'security', run.input_oid, run.scope_hash, 'pass'))
    return 'pass' if any(old and questions.already_allowed(concern, old) for old in allowed) else 'ask'


@dataclass(frozen=True)
class Case:
    """The four inputs, and the few things recovery needs to know about them."""
    work: object
    runs: tuple      # Oldest first.
    checks: tuple
    available: object = None

    # What happened.

    def history(self, returns, any_scope=False):
        """The runs of this kind that still count: same scope, and for a check the same commit."""
        kinds = {t.name: t.returns for t in self.available.templates}
        return [r for r in self.runs if kinds.get(r.template) == returns
                and (any_scope or r.scope_hash == self.work.scope_hash)
                and (returns == 'change' or (r.input_oid, r.base_oid) == (self.work.head_oid, self.work.base_oid))]

    def template(self, run):
        return next(t for t in self.available.templates if t.name == run.template)

    def last(self, returns):
        """The newest run of this kind, if it still counts. An edit can be undone: an older build is then gone."""
        newest = next(reversed(self.history(returns, any_scope=True)), None)
        return newest if newest and newest.scope_hash == self.work.scope_hash else None

    def check(self, name):
        exact = (name, self.work.head_oid, self.work.base_oid, self.work.scope_hash)
        found = [c for c in self.checks if (c.name, c.commit_oid, c.base_oid, c.scope_hash) == exact]
        return max(found, key=lambda c: c.at, default=None)

    def verdict(self, name):
        """pass, changes, ask or pending. A security `ask` that a person said no to is a `changes`."""
        check = self.check(name)
        if check and check.verdict == 'ask' and self.refused(check):
            return 'changes'
        return check.verdict if check else 'pending'

    def refused(self, check):
        """A no sets the builds back to 0, and a new build follows. A yes makes the check a pass."""
        judged = next((r.ordinal for r in self.runs if r.id == check.run_id), math.inf)
        return self.work.builds_used == 0 or any(r.ordinal > judged for r in self.history('change'))

    def concern(self, check):
        run = next((r for r in self.runs if r.id == check.run_id), None)
        return run.result.concern if run and run.result else None

    def answered(self, run):
        """A Work moves after a run stops only when a person answers."""
        return self.work.moved_at > (math.inf if run.ended_at is None else run.ended_at)

    # What to do about it.

    def explain_change(self):
        """The planner says what changed, from the newest text. After two tries Forge shows it itself."""
        tries = [r for r in self.runs if r.saw == changed_issues(self.work)]
        if tries and tries[-1].state != 'ended':
            return WaitNext('the worker')
        said = difference(self.work, self.runs)
        planner = self.choose('plan', set())
        if said or len(tries) >= MAX_EXPLAIN_TRIES or not (planner and self.available.providers and self.has_time()):
            return AskNext(questions.issue_changed(self.work, said))
        return RunNext(planner.name)

    def recover(self, run, returns):
        """The recovery table: a run ended without what it was for."""
        if run.ending == 'stopped' and not run.fault and self.answered(run):
            return self.run(returns)
        if run.fault or run.ending == 'stopped':
            return self.again(run, returns)
        if run.ending == 'blocked':
            return self.unblock(run, returns)
        if returns == 'change':
            return self.build('builds')
        return self.again(run, returns)  # A check that failed says nothing about the code.

    def again(self, run, returns):
        if self.work.faults_used < MAX_FAULT_RETRIES:
            return self.run(returns, 'faults')
        if run.fault == 'provider':
            return ProblemNext(f'provider:{run.provider}', 'The connection to an AI provider keeps failing.')
        return ProblemNext(f'run:{run.template}', 'A worker keeps stopping before it is done.')

    def lacking(self, run):
        """What a blocked run lacked: tools for Forge to supply, or things to ask a person about.

        Tools come first. Both are empty when the template already offers it all: it was promised, or added since.
        """
        missing = run.result.missing if run.result else ()
        known = {requirement(name).split('>=')[0] for t in self.available.templates for name in t.tools + t.services}
        # A tool is Forge's to supply, also when the worker calls it a missing answer.
        tools = {requirement(m.name) for m in missing if m.kind in ('tool', 'service') or m.kind == 'answer'
                 and requirement(m.name).split('>=')[0] in known and ONLY_A_TOOL.fullmatch(m.name.strip())}
        access = tuple(m for m in missing if m.kind == 'access')
        names = tools | {requirement(m.name) for m in access}
        if names and offers(self.template(run), names):
            return set(), ()
        return tools, () if tools else access or missing[:1]  # One question at a time.

    def unblock(self, run, returns):
        tools, ask = self.lacking(run)
        if tools:
            swap = self.choose(returns, tools, no_wider_than=self.template(run))
            if swap and self.work.swaps_used < MAX_SWAPS:
                return self.run(returns, 'swaps', swap)
            return self.lacks(tools)
        if not ask:
            return self.again(run, returns)
        if ask[0].kind == 'access':
            names = {requirement(m.name) for m in ask}
            template = self.choose(returns, names)
            if template is None:
                return self.lacks(names)
            if names <= set(map(requirement, self.work.needs)):
                return self.run(returns, template=template)
            if not self.answered(run):
                return AskNext(questions.more_access(self.work, ask[0], sorted(names)))
        elif not self.answered(run):
            return AskNext(questions.unclear(self.work, ask[0]))
        return self.run(returns)

    def lacks(self, names):
        return ProblemNext('missing:' + ','.join(sorted(names)), 'No worker has everything this work needs.')

    def build(self, counts):
        """Build, or build again with what was wrong, until the tries are used up."""
        used, limit = ((self.work.mac_rounds, MAX_MAC_ROUNDS) if counts == 'mac'
                       else (self.work.builds_used, MAX_BUILDS))
        if used >= limit:
            return AskNext(questions.goal_not_reached(self.work, self.findings('change')))
        return self.run('change', counts)

    def run(self, returns, counts=None, template=None):
        """Every start goes through here: time, template and provider are settled in one place."""
        if not self.has_time():
            return AskNext(questions.more_minutes(self.work))
        needs = set(self.work.needs)
        template = template or self.choose(returns, needs)
        if template is None and returns != 'change':
            template = self.choose(returns, set())  # A check may do without, and says so if not.
        if template is None:
            return self.lacks(needs or {returns})
        avoid = self.avoid(returns)
        if not set(self.available.providers) - {avoid}:
            return WaitNext('a free AI provider')
        return RunNext(template.name, avoid, self.findings(returns), counts)

    def has_time(self):
        return self.work.minutes_limit - self.work.minutes_used >= 1  # A run gets whole minutes.

    def choose(self, returns, names, no_wider_than=None):
        """The loaded template with the least access that offers these names, or the one already in use."""
        fits = [t for t in match((), self.available.templates) if t.returns == returns and offers(t, names)]
        if no_wider_than:
            return next((t for t in fits if no_wider(t, no_wider_than, names)), None)
        last = next((r.template for r in reversed(self.runs) if r.template in {t.name for t in fits}), None)
        return next((t for t in fits if t.name == last), fits[0] if fits else None)

    def avoid(self, returns):
        """A verdict never comes from the provider that built the head. A new build prefers another one."""
        if returns != 'change':
            return next(r.provider for r in reversed(self.runs) if r.published_oid == self.work.head_oid)
        tried = [r.provider for r in self.runs if r.ending in ('done', 'failed') and not r.fault
                 and r.template in {t.name for t in self.available.templates if t.returns == 'change'}]
        return tried[-1] if tried and set(self.available.providers) - {tried[-1]} else None

    def findings(self, returns):
        """What the next worker has to know: what the checks said, and how the last run ended."""
        found = []
        for name in required_checks(self.work.needs) if returns == 'change' else ():
            check = self.check(name)
            if self.verdict(name) != 'changes':
                continue
            if check.verdict == 'ask':
                concern = self.concern(check)
                risk = f'{concern.about} {concern.details}'.strip() if concern else 'see the security check'
                found.append(Finding('', None, f'The operator chose the safer way. Avoid this risk: {risk}'))
            else:
                found += check.findings or [Finding('', None, f'The {name} check failed. {check.url or ""}'.strip())]
        needs = set(map(requirement, self.work.needs))
        ended = [r for r in self.history(returns) if not r.fault and r.ending != 'stopped']
        for run in ended:
            if run.ending == 'blocked' and self.answered(run):
                found += [Finding('', None, f'Go on without this, using your own judgment: {m.name}')
                          for m in self.lacking(run)[1] if requirement(m.name) not in needs]
        if ended and ended[-1].ending == 'failed' and ended[-1].result:
            found.append(Finding('', None, ended[-1].result.why))
        return tuple(dict.fromkeys(found))


ONLY_A_TOOL = re.compile(  # Such as "sqlite 3.51.3 is not installed".
    r'[a-z][a-z0-9_-]*[\sv\d.<>=~]*((is |was )?(missing|unavailable|not (found|installed|available)))?', re.I)


def requirement(name):
    """A worker's name for a tool or service as templates write it: `SQLite 3.51` is `sqlite>=3.51`."""
    name = name.strip().lower()
    found = re.match(r'([a-z][a-z0-9_-]*)(?:[\s>=v]*(\d+(?:\.\d+)*))?', name)
    return '>='.join(filter(None, found.groups())) if found else name


def offers(template, names):
    if template.network == 'packages':
        names = set(names) - {'network', 'packages'}
    return bool(match(names, (template,)))


def no_wider(new, old, missing):
    """A swap may add the missing service itself, and no other access."""
    return (new.name != old.name and (old.code == 'write' or new.code == 'read')
            and (old.network == 'packages' or new.network == 'none')
            and set(new.services) <= set(old.services) | missing)
