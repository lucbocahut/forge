"""The loop: look at GitHub, look at the workers, and take the next step of each Work.

What comes next is not decided here. `after` (recovery.after) says it, and this
module carries it out. Every step reads what it needs from the store and GitHub
again, so stopping at any point and starting over is safe.
"""
import logging
import re
import threading
import time
import uuid

from ..factory.config import merge_mode
from ..factory.github import GitHubUnavailable
from ..factory.runner import RunnerError
from ..mirror.policy import MirrorError
from ..request_metrics import RequestBudgetExhausted
from ..store.configuration import Configuration
from ..store.db import StoreError
from . import board, observe, planner, projects, questions, setup_issue, status, templates, work as works
from .github_effects import MODES, STATUS_SECONDS, Paused, admit, announce, begun, mode_in
from .types import AskNext, Available, MergeNext, ProblemNext, RunNext, WaitNext

LOG = logging.getLogger(__name__)
TESTS_WORKFLOW = '.github/workflows/ci.yml'
SEEN_AGAIN = ('tests-', 'mac-', 'pull:', 'merge:', 'wait:')  # Problems the next look at GitHub can end.
# What a new version of Forge does not end: a merge by another program, a worker's own question, and a leak.
PROVIDER_RETRY = 3600  # Seconds.
KEPT_PROBLEMS = ('foreign-merge:', 'asks:', 'repeats:', 'undescribed-risk:', 'leaked-key:')
SAME_ERROR_TIMES = 3
NOT_YET = 'GitHub does not show yet that this can be merged.'
# The first word of a WaitNext that may not last. The others are for a person, or have a deadline of their own.
WAITS = {'check': 'A check on GitHub is not finished after half an hour.', 'verdict': 'The answer of a check was not saved.',
         'publish': 'The finished change was not put on GitHub.', 'merge': NOT_YET}
# The outside world gave no clear answer. Nothing is concluded; the next pass looks again.
UNCLEAR = (GitHubUnavailable, RequestBudgetExhausted, RunnerError, MirrorError, BlockingIOError)


class Waiting(Exception):
    """Something Forge needs is not there right now. The text is for a person, and is Forge's own."""


class Engine:
    """`config()` is the runtime configuration, `providers()` the signed-in entries
    of its provider pool, `workflow(repository_id)` the file that runs the tests.
    `mac_runner(repository_id)` is GitHub's id of the Mac that setup made for it, from the project's settings; without one no Mac build passes.
    `plan(engine, item)`, once there is a planner, gets each repository on every pass, before its Works.
    `generation` names this version of Forge and its worker image.
    """

    def __init__(self, store, github, containers, effects, *, after, config, providers, generation='',
                 workflow=lambda repository_id: TESTS_WORKFLOW, mac_runner=None, plan=None, loaded=None,
                 clock=time.time):
        self.store, self.github, self.containers, self.effects = store, github, containers, effects
        self.after, self.config, self.providers, self.generation = after, config, providers, generation
        self.workflow, self.mac_runner, self.plan, self.clock = workflow, mac_runner or self._mac_runner, plan, clock
        self.templates = templates.load() if loaded is None else loaded
        self.stopping, self.errors, self.unseen, self.repositories = threading.Event(), {}, set(), {}
        self.renewed = False
        containers.settle, effects.automatic = self.settle, self._automatic
        containers.allowed = lambda: self.mode() == 'running' and not self.stopping.is_set()  # For a launch only.

    # Start, pause, drain, stop.

    def mode(self):
        """`paused` and `draining` start nothing new. A draining Forge lets workers that already have a Run finish
        and sends what it began. A paused one sends nothing to GitHub at all."""
        with self.store.read_snapshot() as db:
            return mode_in(db)

    def set_mode(self, mode):
        if mode not in MODES:
            raise ValueError(mode)
        with self.store.write() as db:
            db.execute("INSERT INTO runtime_controls(name,enabled,cursor,updated_at) VALUES('engine',?,?,?) ON CONFLICT(name) "
                       'DO UPDATE SET enabled=excluded.enabled,cursor=excluded.cursor,updated_at=excluded.updated_at',
                       (int(mode == 'running'), mode, self.clock()))

    def drained(self):
        """True when an update may replace this version: no worker is left and nothing is on its way to GitHub.
        While draining, what was begun for GitHub must have arrived too. A pause does not wait for that.

        Every start and every send reads the mode in its own transaction, and whoever
        sends holds the lock. So once this is True it stays True until the mode changes.
        """
        try:
            with self.effects.lock(), self.store.read_snapshot() as db:
                mode = mode_in(db)
                return mode != 'running' and not (mode == 'draining' and (works.unsettled(db) or begun(db, self.clock()))) and not any(db.execute(query).fetchone() for query in (
                    'SELECT 1 FROM leases WHERE released_at IS NULL', "SELECT 1 FROM effects WHERE status='sent'",
                    "SELECT 1 FROM publication_intents WHERE status='working'"))
        except BlockingIOError:
            return False

    def stop(self):
        """End the loop after the current item. Workers go on; the next start finds them again."""
        self.stopping.set()

    def run(self, seconds=30):
        while not self.stopping.is_set():
            self._try('loop', self._pass)  # Whatever happens in one pass, the next one comes.
            self.stopping.wait(seconds)

    def _pass(self):
        if not self.renewed:
            self.effects.recover()
            self.renew()
            self.renewed = True
        self.tick()

    def renew(self):
        """A new version or image may lack nothing any more: ask again about every problem it could have fixed."""
        with self.store.write() as db:
            row = db.execute("SELECT source_generation FROM runtime_controls WHERE name='engine'").fetchone()
            if row is None or row[0] == self.generation:
                return
            for key in {w.problem_key for w in works.snapshot(db).works if w.problem_key}:
                if not key.startswith(KEPT_PROBLEMS):
                    works.clear_problem(db, key)
            db.execute("UPDATE runtime_controls SET source_generation=?,updated_at=? WHERE name='engine'", (self.generation, self.clock()))

    # One pass.

    def _retry_providers(self):
        """Work that an AI provider's failure stopped goes on once the provider works again, or after an hour to find out."""
        with self.store.read_snapshot() as db:
            failing = {row[0] for row in db.execute('SELECT provider FROM provider_cooldowns WHERE retry_at>? OR observed_at>?',
                                                    (self.clock(), self.clock() - PROVIDER_RETRY))}
            held = {w.problem_key for w in works.snapshot(db).works if w.problem_key}
        for key in held & {'provider:' + name for name in set(templates.PROVIDERS) - failing}:
            with self.store.write() as db:
                works.clear_problem(db, key)

    def tick(self):
        self._try('providers', self._retry_providers)
        of = {run.id: run.work_id for run in self._snapshot().runs}
        for run_id in self.containers.held():
            self._try(run_id, self._step, run_id, of.get(run_id), holds=lambda work: work.id == of.get(run_id))
        with self.store.read_snapshot() as db:
            repositories = [dict(repo_id=row['id'], repo=row['full_name']) for row in
                            db.execute('SELECT id,full_name FROM repositories WHERE enabled=1 ORDER BY id')]
        self.repositories, self.unseen = {}, set()
        for item in repositories:
            if self._try(item['repo'], self.look, item, holds=lambda work: work.repository_id == item['repo_id']) and self.plan and self.mode() == 'running':
                self._try(item['repo'] + ' plan', self.plan, self, item)
        for work in self._snapshot().works:
            if work.repository_id in self.repositories:
                this = lambda other: other.id == work.id
                if work.state != 'finished' and work.id not in self.unseen:
                    self._try(work.id, self.advance, work.id, holds=this)
                self._try('status:' + work.id, self.show, work.id, holds=this)
        for work_id in self.effects.left() if self.mode() != 'paused' else ():
            self._try('settle:' + work_id, self.effects.settle_left, work_id, holds=lambda other: other.id == work_id)

    def _step(self, run_id, work_id):
        starting = self.containers.job(run_id)['state'] == 'starting'
        waiting = starting and self.mode() != 'running'
        if starting and work_id:  # With a problem nothing starts. `advance` shows its own wait again if this does not help.
            with self.store.write() as db:
                works.clear_problem(db, 'wait:' + work_id)
        # Nothing may start now, and a Run that waits for its start would hold up the drain.
        self.containers.step(run_id, stop='Forge starts nothing now.' if waiting else None)

    def _try(self, name, step, *args, holds=lambda work: False):
        """Whether it went through. One item that fails never holds up the others, nor does reporting it.
        `holds(work)` says which Works a lasting failure is shown on."""
        if self.stopping.is_set():
            return False
        try:
            step(*args)
            self._went_on(name)
            return True
        except Paused:
            pass
        except Exception as error:
            try:
                self._failed(name, error, holds)
            except Exception as second:
                LOG.error('%s: %s could not be saved: %s', name, type(error).__name__, type(second).__name__)
        return False

    def _went_on(self, name):
        self.errors.pop(name, None)
        key = 'wait:' + name
        with self.store.read_snapshot() as db:
            waited = db.execute('SELECT 1 FROM runtime_controls WHERE name=?', (key,)).fetchone()
        if waited:
            with self.store.write() as db:
                db.execute('DELETE FROM runtime_controls WHERE name=?', (key,))
                works.clear_problem(db, key)

    def _failed(self, name, error, holds):
        """Count it, and make it visible once it lasts. Only names and codes are logged: the text can hold a secret."""
        kind = type(error).__name__
        LOG.warning('%s: %s', name, f'{kind} {error.code}' if isinstance(error, StoreError) else kind)
        key = 'wait:' + name
        with self.store.write() as db:  # Saved, so that a restart does not start the wait over.
            db.execute('INSERT OR IGNORE INTO runtime_controls(name,updated_at) VALUES(?,?)', (key, self.clock()))
            since = db.execute('SELECT updated_at FROM runtime_controls WHERE name=?', (key,)).fetchone()[0]
        if not isinstance(error, (Waiting, StoreError, *UNCLEAR)):
            before = self.errors.get(name, (kind, 0))
            self.errors[name] = (kind, before[1] + 1 if before[0] == kind else 1)
            if self.errors[name][1] == SAME_ERROR_TIMES:
                self._concerned(holds, ProblemNext('engine:' + kind, 'Forge runs into the same error each time.'))
        if self.clock() - since >= observe.LATE:  # Nothing waits for long unseen.
            self._concerned(holds, ProblemNext(key, str(error) if isinstance(error, Waiting) else
                                              'Forge cannot save the next step of this work.' if isinstance(error, StoreError) else
                                              'Forge gets no clear answer from GitHub or from a worker.'))

    def _concerned(self, holds, problem):
        """Set a problem on every open Work that is held up."""
        for work in self._snapshot().works:
            if work.state != 'finished' and holds(work):
                try:
                    self._problem(work.id, problem)
                except Exception as error:
                    LOG.error('%s: %s could not be saved: %s', work.id, problem.key.split(':')[0], type(error).__name__)

    def _snapshot(self):
        with self.store.read_snapshot() as db:
            return works.snapshot(db)

    def _read(self, work_id):
        """(Work, its Runs with the newest first, its Checks) as they are now."""
        snapshot = self._snapshot()
        return (next(w for w in snapshot.works if w.id == work_id), tuple(r for r in snapshot.runs if r.work_id == work_id),
                tuple(c for c in snapshot.checks if c.work_id == work_id))

    # Issues and `ready`.

    def look(self, item):
        repository = self.github.call('controller', item, 'GET', '')
        if repository.get('id') != item['repo_id'] or not repository.get('default_branch'):
            raise GitHubUnavailable('The repository could not be read')
        self.repositories[item['repo_id']] = repository
        self._try(item['repo'] + ' tests', self._know_tests, item, None, repository['default_branch'],
                  holds=lambda work: work.repository_id == item['repo_id'])
        mine = [w for w in self._snapshot().works if w.repository_id == item['repo_id'] and w.state != 'finished']
        for work in mine:
            if not self._try('issues:' + work.id, self._observe, item, work, holds=lambda other: other.id == work.id):
                self.unseen.add(work.id)  # Nothing is done on old knowledge.
        self._try(item['repo'] + ' setup', self._approve_setup, item, repository['default_branch'])
        config, approved = self.config(), {i.number for w in mine if w.approval for i in w.issues}
        for issue in self.github.issues(item):
            labels = {label['name'] if isinstance(label, dict) else label for label in issue.get('labels', [])}
            if issue['number'] not in approved and not labels & set(config['hold_labels']):
                self._try(f"{item['repo']}#{issue['number']}", self._consider, item, issue, repository['default_branch'],
                          holds=lambda work: work.repository_id == item['repo_id'] and (
                              work.parent_number == issue['number'] or issue['number'] in {i.number for i in work.issues}))

    def _know_tests(self, item, oid, branch=None):
        """Whether GitHub runs tests here. After a no every newer commit is looked at.
        Only the tip of the default `branch` can say no; any other base, given as `oid`, only yes."""
        with self.store.read_snapshot() as db:
            known, switched = works.github_tests(db, item['repo_id']), works.switched_at(db, item['repo_id'])
        if known and known['present']:
            return
        oid = oid or observe.base_tip(self.github, item, branch)
        if known is None or known['commit_oid'] != oid:
            # The Mac build is a check of its own. Any other workflow means that GitHub runs tests here.
            present = observe.has_workflows(self.github, item, oid, (observe.mac.WORKFLOW,) if self.mac_runner(item['repo_id']) else ())
            if not present and branch is None:
                return
            with self.store.write() as db:
                if works.switched_at(db, item['repo_id']) == switched:  # Else a person cleared it since: read it anew.
                    works.know_github_tests(db, item['repo_id'], present=present, commit_oid=oid)

    def _mac_runner(self, repository_id):
        with self.store.read_snapshot() as db:
            return projects.mac_runner(db, repository_id)

    def _observe(self, item, work):
        # A merge closes the issues too, so the pull request is read before them.
        if not work.pull_number or not self.effects.observe_merged(work, self.github.pr(item, work.pull_number)):
            self._read_issues(item, work)

    def _consider(self, item, issue, base_branch):
        found = observe.ready(self.github, item, issue, self.config()['ready_label'])
        if found:
            self._approve(item, issue['number'], found, base_branch)

    def _read_issues(self, item, work):
        for issue in work.issues:
            seen = self.github.call('controller', item, 'GET', f'/issues/{issue.number}')
            if seen.get('number') != issue.number:
                raise GitHubUnavailable('The issue could not be read')
            with self.store.write() as db:
                works.observe_issue(db, item['repo_id'], issue.number, title=seen['title'], body=seen.get('body') or '',
                                    closed=seen['state'] == 'closed', now=self.clock())
        self._same_group(item, work)

    def _same_group(self, item, work):
        """Whether the group still is the one that was approved. If not, its approval has lapsed when this returns."""
        if work.parent_number is None:
            return True
        members = observe.members(self.github, item, work.parent_number)
        with self.store.write() as db:
            return not works.observe_group(db, work.id, members=members, now=self.clock())

    def _approve_setup(self, item, base_branch):
        """The installer's own test issue. The operator approved it with the installation plan."""
        with self.store.write() as db:
            plan = setup_issue.approved_in(db)
            if plan and plan[0]['repository_id'] == item['repo_id'] and plan[0]['base_branch'] == base_branch and not db.execute(
                    'SELECT 1 FROM work_issues WHERE repository_id=? AND number=?', (item['repo_id'], plan[0]['issues'][0][0])).fetchone():
                works.approve_setup(db, works.propose(db, **plan[0], now=self.clock()), now=self.clock())

    def _approve(self, item, number, found, base_branch):
        """Approve the planned Work with exactly these issues. Without one, the approval itself makes the Work."""
        numbers = sorted(issue[0] for issue in found.issues)
        try:
            with self.store.write() as db:
                marks = ','.join('?' * len(numbers))
                last = db.execute('SELECT max(w.moved_at) FROM works w JOIN work_issues i ON i.work_id=w.id WHERE '
                                  f"w.state='finished' AND i.repository_id=? AND i.number IN ({marks})",
                                  (item['repo_id'], *numbers)).fetchone()[0]
                if last is not None and found.labeled_at <= last:
                    return  # This label already led to a Work that is over.
                if found.parent is None and planner.in_group(db, item['repo_id'], number):
                    return  # The planner's step says so on the board.
                mine = [w for w in works.snapshot(db).works if w.state == 'planned' and w.repository_id == item['repo_id']]
                lapsed = next((w for w in mine if w.lapsed and w.parent_number == number), None)
                planned = next((w for w in mine if not w.lapsed and [i.number for i in w.issues] == numbers), None)
                if lapsed:  # The same Work goes on, with the list as it is now.
                    works.propose(db, repository_id=item['repo_id'], issues=found.issues, goal=found.title, done_when=lapsed.done_when,
                                  risk=lapsed.risk, needs=lapsed.needs, base_branch=lapsed.base_branch, now=self.clock(), work_id=lapsed.id)
                elif planned and sorted((i.number, i.title, i.body) for i in planned.issues) != sorted(found.issues):
                    return  # The text just changed. The next pass has it.
                elif planned and found.parent and not planner.shows(db, planned, found.parent, found.title, found.body):
                    return  # The same for a parent issue: what is approved is what a person sees there.
                work_id = (lapsed or planned).id if lapsed or planned else works.propose(
                    db, repository_id=item['repo_id'], issues=found.issues, goal=found.title, done_when=(), risk='normal',
                    needs=(), base_branch=base_branch, now=self.clock())
                works.approve(db, work_id, scope_hash=works.get(db, work_id).scope_hash, actor=found.actor,
                              labeled_at=found.labeled_at, edited_at=found.edited_at, parent=found.parent,
                              members=found.members, now=self.clock())
        except StoreError as error:
            if error.code not in ('issue_taken', 'edited_after_ready', 'not_a_person', 'not_planned', 'invalid_work'):
                raise

    # One Work.

    def advance(self, work_id):
        work, runs, _ = self._read(work_id)
        item, conflict = dict(repo=work.repository, repo_id=work.repository_id), False
        if work.problem_key == 'wait:' + work_id:
            self._problem(work_id, None)  # Try again. It comes back at once if nothing changed.
        if work.pull_number:
            read_at = self.clock()
            pr = self.github.pr(item, work.pull_number)
            if not self._follow(item, work, runs, pr, read_at):
                return
            conflict = pr.get('mergeable') is False
        work, runs, _ = self._read(work_id)
        if not self._publish(work, runs):
            return
        work, runs, checks = self._read(work_id)
        step = self.after(work, runs, checks, Available(self.templates, tuple(dict.fromkeys(e['provider'] for e in self._pool()))))
        if (conflict and work.state == 'checking' and work.approved and not work.problem and not works.changed_issues(work)
                and not isinstance(step, (AskNext, ProblemNext))):
            # Recovery cannot see a conflict. No check of this version matters any more.
            last = next(run for run in runs if run.access[0] == 'write')
            step = RunNext(last.template, None, (observe.merge_base(work, work.base_oid),))
        else:
            conflict = False
        live = next((run for run in runs if run.state != 'ended'), None)
        if live and not isinstance(step, WaitNext):
            self.containers.step(live.id, stop='Something else comes first.')
            return
        word = step.why.split(' ')[0] if isinstance(step, WaitNext) else None
        if word == 'worker' and live and live.state == 'starting':
            raise Waiting('The worker for this work cannot start yet. Forge keeps trying.')
        if word in WAITS:
            raise Waiting(WAITS[word])
        if word == 'provider':
            built = next((run.provider for run in runs if run.published_oid and run.published_oid == work.head_oid), None)
            self._no_provider(work, built if work.state == 'checking' else None)
        elif isinstance(step, AskNext):
            self._ask(work, step.question)
        elif isinstance(step, ProblemNext):
            self._problem(work_id, step)
        elif self.mode() == 'running' and isinstance(step, RunNext) and self._same_group(item, work):
            self._start(item, work, checks, step, conflict)
        elif self.mode() == 'running' and isinstance(step, MergeNext):
            self._merge(work)

    def _ask(self, work, question):
        with self.store.write() as db:
            works.ask(db, work.id, question, version=work.version, now=self.clock())

    def _problem(self, work_id, problem):
        """Set it, or with None end the kind of problem that a look at GitHub can end."""
        with self.store.write() as db:
            if not db.execute("SELECT 1 FROM works WHERE id=? AND state!='finished'", (work_id,)).fetchone():
                return
            work = works.get(db, work_id)
            if problem:
                if work.problem_key is None or work.problem_key.startswith(SEEN_AGAIN):
                    works.set_problem(db, work_id, version=work.version, key=problem.key, text=problem.text)
            elif work.problem_key and work.problem_key.startswith(SEEN_AGAIN):
                works.clear_problem(db, work.problem_key)

    def _follow(self, item, work, runs, pr, read_at):
        """Read the pull request and what GitHub says about it. False: nothing else may happen to this Work now."""
        settled = self.effects.settle_merge(work, pr, read_at)
        if settled == 'stuck':
            self._problem(work.id, ProblemNext('merge:' + work.id, 'GitHub does not say whether the merge happened.'))
        if settled != 'gone':
            return False
        if work.state != 'checking':
            return True
        head = pr.get('head') or {}
        if pr.get('state') != 'open' or pr.get('draft') is not False or (head.get('ref'), head.get('sha')) != (work.branch, work.head_oid) or (
                pr.get('base') or {}).get('ref') != work.base_branch:
            self._problem(work.id, ProblemNext('pull:' + work.id, 'The pull request was closed or changed by someone else.'))
            return False
        tip = observe.base_tip(self.github, item, work.base_branch)
        self._know_tests(item, tip)
        work = self._read(work.id)[0]
        if tip != work.base_oid and not works.changed_issues(work):
            with self.store.write() as db:
                works.published(db, work.id, version=work.version, branch=work.branch, pull_number=work.pull_number,
                                head_oid=work.head_oid, base_oid=tip, base_ref=pr['base']['ref'], now=self.clock())
            work = self._read(work.id)[0]
        live = next((run for run in runs if run.state != 'ended'), None)
        if live and (live.input_oid, live.base_oid) != (work.head_oid, work.base_oid):
            self.containers.step(live.id, stop='It judges a version that is no longer the newest.')
        self._problem(work.id, self._read_checks(item, work, pr)[0])
        return True

    def _read_checks(self, item, work, pr):
        """Save what GitHub's own checks say -> the first problem among them or None, and whether all of them show a pass."""
        readings, needed = [], set(work.required) - set(works.JUDGES)
        if needed and pr.get('mergeable') is not False:  # With a conflict GitHub runs no checks, and old ones say nothing.
            found = observe.workflow_runs(self.github, item, work)
            if 'tests' in needed:
                file = self.workflow(work.repository_id)
                readings.append(observe.tests(self.github, item, work, found, file, self._workflow_id(item, file), self.clock()))
            if 'mac' in work.needs and self.github.contains(item, work.base_oid, work.head_oid):
                readings.append(observe.mac_build(
                    self.github, item, work, found, self._workflow_id(item, observe.mac.WORKFLOW),
                    self.mac_runner(work.repository_id), self.clock()))
            elif 'mac' in work.needs:  # The Mac builds the head itself, so the head must hold the base.
                readings.append(observe.mac.Reading(observe.stale(work, self.clock())))
        for check in (reading.check for reading in readings):
            if check.source:
                with self.store.write() as db:
                    works.record_check(db, work.id, check.name, commit_oid=check.commit_oid, base_oid=check.base_oid,
                                       scope_hash=check.scope_hash, verdict=check.verdict, source=check.source,
                                       findings=check.findings, url=check.url, now=self.clock())
        passed = {r.check.name for r in readings if r.check.source and r.check.verdict == 'pass' and not r.problem}
        return (next((reading.problem for reading in readings if reading.problem), None),
                needed <= passed)

    def _workflow_id(self, item, workflow):
        """GitHub's number for this file, read once and kept: a later file of the same name is another workflow."""
        kept, subject = Configuration(self.store), f"{item['repo_id']}:{workflow}"
        saved = kept.get('workflow_ids', subject)
        if saved:
            return saved['settings']['id']
        found = observe.workflow_id(self.github, item, workflow)
        if found:
            with self.store.write() as db:
                kept.replace_in(db, 'workflow_ids', {'id': found}, subject=subject, expected_revision=0)
        return found

    def _publish(self, work, runs):
        """Put a finished build on GitHub. False while that is not done."""
        build = next((run for run in runs if run.access and run.access[0] == 'write'), None)
        if (work.state != 'building' or work.problem or works.changed_issues(work) or build is None
                or build.ending != 'done' or build.scope_hash != work.scope_hash):
            return True
        if build.id in self.containers.held():
            return False
        with self.store.read_snapshot() as db:
            begun = db.execute('SELECT 1 FROM publication_intents WHERE job_id=?', (build.id,)).fetchone()
        mode = self.mode()
        if mode == 'paused' or not begun and mode != 'running':
            return False
        if not self._same_group(dict(repo=work.repository, repo_id=work.repository_id), work):
            return False
        # Nothing a worker wrote: the repository may be public, now or later. Its summary is on the board.
        result = self.effects.publish(build.id, dict(
            pr_title=work.goal[:200], commit_message=work.goal[:200],
            pr_body=f'{status.literal(work.goal)}\n\nForge built this and checks it before it is merged.\n'))
        if isinstance(result, dict):
            code = str(result.get('code'))
            LOG.warning('Publishing %s stopped: %s', work.id, code if re.fullmatch('[a-z_]{1,64}', code) else 'unknown')
            self._problem(work.id, ProblemNext('publish:' + work.id, 'The finished change could not be put on GitHub.'))
        if result == 'pending':
            raise Waiting('The finished change cannot be put on GitHub yet. Forge keeps trying.')
        return result == 'published'

    def settle(self, db, run_id, now):
        """The verdict of a Run, saved in the transaction that ends it."""
        run = db.execute('SELECT * FROM runs WHERE id=?', (run_id,)).fetchone()
        name = {'verdict': 'review', 'security': 'security'}.get(run['returns'])
        if name and run['ending'] == 'done':
            works.record_check(db, run['work_id'], name, commit_oid=run['input_oid'], base_oid=run['base_oid'],
                               scope_hash=run['scope_hash'], source=(run['ordinal'],), run_id=run_id, now=now)

    # Start a worker.

    def _pool(self):
        """Signed-in providers that can run a template and are not resting."""
        with self.store.read_snapshot() as db:
            resting = {row[0] for row in db.execute('SELECT provider FROM provider_cooldowns WHERE retry_at>?', (self.clock(),))}
        return [e for e in self.providers() if e['provider'] in templates.PROVIDERS and e['provider'] not in resting]

    def choose(self, template, pool):
        """The first of the pool whose worker image has what the template needs -> it, and what is missing when none has."""
        entry, missing = None, ()
        for entry in pool:
            missing = templates.preflight(template, entry['provider'], templates.image_facts(
                self.containers.image_facts(entry['provider'], entry['model'])))
            if not missing:
                break
        return entry, missing

    @staticmethod
    def container():
        return 'forge-job-' + str(uuid.uuid4())

    def _start(self, item, work, checks, step, conflict=False):
        template = next(t for t in self.templates if t.name == step.template)
        pool = [e for e in self._pool() if e['provider'] != step.avoid_provider]
        if not pool and template.returns not in ('verdict', 'security') and template.model != 'other':
            pool = self._pool()  # For a build another provider is only a preference.
        entry, missing = self.choose(template, pool)
        if not pool:
            self._no_provider(work, step.avoid_provider)
            return
        if missing:
            self._problem(work.id, ProblemNext('missing:' + ','.join(sorted(m.name for m in missing)),
                                               'The worker image does not have what this work needs.'))
            return
        slot = next(iter(self.free_slots()), None)
        if slot is None or not self.containers.room(entry['provider'], entry['model']):
            raise Waiting('This computer has no room for another worker.')
        base, findings = work.base_oid, step.findings
        if template.returns not in ('verdict', 'security'):
            base = observe.base_tip(self.github, item, work.base_branch)
            if template.returns == 'change' and work.head_oid and not self.github.contains(item, base, work.head_oid):
                note = observe.merge_base(work, base)
                findings = (note, *(f for f in findings if f != note))
        self._know_tests(item, base)
        work = self._read(work.id)[0]
        try:
            run = self._save_run(work, template, entry, base, slot, checks, findings, conflict)
        except StoreError as error:
            question = {'limit_reached': lambda: questions.goal_not_reached(work, findings),
                        'minutes_used_up': lambda: questions.more_minutes(work)}.get(error.code)
            if template.returns != 'change' or question is None:
                raise
            self._ask(work, question())
            return
        self.containers.step(run.id)

    def _save_run(self, work, template, entry, base, slot, checks, findings, conflict):
        with self.store.write() as db:
            admit(db)
            run = works.start_run(db, work.id, version=work.version, template=template, provider=entry['provider'],
                                  model=entry['model'], input_oid=work.head_oid or base, base_oid=base, slot=slot,
                                  container=self.container(), conflict=conflict, now=self.clock())
            results = [c for c in checks if c.name in ('tests', 'mac') and (c.commit_oid, c.base_oid, c.scope_hash)
                       == (run.input_oid, run.base_oid, run.scope_hash)]
            self.containers.captures.begin(run.id, template, templates.launch(work, run, findings, results, self.templates))
        return run

    def _no_provider(self, work, avoid):
        """A provider that rests comes back by itself. For one that is signed out, a person is needed."""
        usable = lambda entries: {e['provider'] for e in entries} & set(templates.PROVIDERS) - {avoid}
        if usable(self.providers()):
            raise Waiting('Every AI provider this work may use is resting.')
        signed_out = sorted(usable(self.config()['provider_pool']))
        if signed_out:
            self._ask(work, questions.sign_in(work, signed_out[0].capitalize()))
        else:
            self._problem(work.id, ProblemNext('provider:none', 'Forge needs a second AI provider for this, and none is connected.'))

    def free_slots(self):
        with self.store.read_snapshot() as db:
            taken = {row[0] for row in db.execute('SELECT slot FROM leases WHERE released_at IS NULL UNION SELECT slot FROM auxiliary_leases')}
        return [slot for slot in (f'build-{n + 1}' for n in range(self.config()['slots']['build'])) if slot not in taken]

    # Merge, and tell people.

    def _automatic(self, repository_id):
        """Whether the settings, as they are saved right now, let Forge merge here without a person."""
        config = self.config()
        return bool(config['enabled'] and config['merge_enabled'] and not config['human_required']
                    and merge_mode(config, repository_id) == 'auto')

    def _merge(self, work):
        if not self._automatic(work.repository_id):
            if not self.effects.summarize(work.id, lambda: self._look_again(work.id)):
                raise Waiting(NOT_YET)
            raise Waiting(works.TO_MERGE)
        result = self.effects.merge(work.id, lambda: self._look_again(work.id))
        if result in ('waiting', 'changed'):
            raise Waiting(NOT_YET)
        if result == 'lost':
            self._problem(work.id, ProblemNext('lost-merge:' + work.id, 'GitHub never answers when this is merged.'))
        if result == 'refused':
            self._problem(work.id, ProblemNext('refused:' + work.id, 'GitHub refuses to merge this pull request.'))

    def _look_again(self, work_id):
        """Right before a merge -> whether GitHub shows every required check as passed right now."""
        work = self._read(work_id)[0]
        item = dict(repo=work.repository, repo_id=work.repository_id)
        self._read_issues(item, work)
        problem, passed = self._read_checks(item, work, self.github.pr(item, work.pull_number))
        if problem:
            self._problem(work_id, problem)
        return passed and not problem

    def show(self, work_id):
        """Checks and the status comment. What fails here is tried again and never holds up the Work."""
        snapshot = self._snapshot()
        work = next(w for w in snapshot.works if w.id == work_id)
        if self.mode() == 'paused':
            return
        if work.state == 'finished' and self.clock() - work.moved_at > STATUS_SECONDS:
            return
        shown = next(w for w in board.board(snapshot)['works'] if w['id'] == work_id)
        render = lambda public: status.text(shown, public=public)
        public = self.repositories[work.repository_id].get('private') is not True
        with self.store.write() as db:
            if mode_in(db) == 'running':  # A drain only sends what it finds.
                announce(db, work, [c for c in snapshot.checks if c.work_id == work_id], self.clock(),
                         status=render(public) if work.state != 'planned' or work.approved or work.lapsed else None)
        self.effects.flush(work_id, render)
