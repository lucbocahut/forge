"""Every change to a Work, its Runs and its Checks.

`db` is the connection of `with store.write() as db:`. The caller owns that
transaction, so one state change and the GitHub effects it needs (`intend`)
commit together or not at all. Let a refusal leave that block: it rolls back.
`now` is Unix seconds, always passed in. A refusal is a StoreError with a stable
`code`; `stale` means the Work changed since it was read: take a new snapshot.
Every accepted change raises `Work.version`. The schema writes `moves`.
"""
from dataclasses import asdict, replace
import json
import re
import time
import uuid

from ..store.canonical import _json, manifest_hash
from ..store.db import StoreError
from . import projects, setup_issue
from . import types as t
from .people import is_person

COUNTERS = {'builds': ('builds_used', t.MAX_BUILDS), 'faults': ('faults_used', t.MAX_FAULT_RETRIES),
            'swaps': ('swaps_used', t.MAX_SWAPS), 'mac': ('mac_rounds', t.MAX_MAC_ROUNDS)}
JUDGES = {'review': 'verdict', 'security': 'security'}  # Check -> what its Run returns.
FINISHED_SHOWN = 50
FOREIGN_MERGE = 'foreign-merge:'  # Problem key: a bot merged without Forge.
BUILD_ANSWERS = ('retry', 'use_new_text', 'keep_text')            # Another build, whatever the last one did.
GO_ON_ANSWERS = BUILD_ANSWERS + ('more_minutes', 'allow_access')  # Go on after a Run that was stopped.
RETIRE_SECONDS = 600                                              # Longer than any request of ours can live.
LAPSED = 'The group changed. Set ready again to go on.'
TO_MERGE = 'Every check passed. A person has to merge the pull request.'  # A wait for a person, not a fault.
_BEGUN = "EXISTS (SELECT 1 FROM publication_steps WHERE intent_id=publication_intents.id AND status!='prepared')"
FORGE = 'forge'                                                   # Who decided, when no person did.
UNBLOCK_ANSWERS = ('resume', 'allow_access')                      # What a blocked Run asks for.


def _require(ok, code, message):
    if not ok:
        raise StoreError(code, message)


def text_hash(title, body):
    return manifest_hash([title, body])


def scope_hash(repository_id, issues, goal, done_when, risk, needs, base_branch, members=()):
    """What an approval covers. `issues` holds (number, title, body), `members` a whole group."""
    return manifest_hash(dict({'members': list(members)} if members else {}, repository_id=repository_id, issues=sorted(map(list, issues)), goal=goal,
                              done_when=list(done_when), risk=risk, needs=sorted(needs), base_branch=base_branch))


def required_checks(needs, github_tests=None):
    """Where it is not known whether GitHub runs tests, they are required."""
    return (() if github_tests == 0 else ('tests',)) + ('review', 'security') + (('mac',) if 'mac' in needs else ())


def changed_issues(work):
    return tuple((issue.number, issue.latest_hash) for issue in work.issues if issue.changed)


def standing(work, checks):
    """The check that counts now, by name -> {name: types.Check}. Pure.

    Each must have spoken on this exact base. For review and security the newest word on this
    commit and scope then counts, whatever its base: it holds all that is still open.
    Where GitHub runs no tests, a review passes only when it says how the project's own tests went.
    """
    same = [c for c in checks if (c.work_id, c.commit_oid, c.scope_hash) == (work.id, work.head_oid, work.scope_hash)]
    found = {c.name: c for c in same if c.base_oid == work.base_oid}
    for name in {*JUDGES} & {*found}:
        if found[name].verdict != 'pending':
            found[name] = max((c for c in same if c.name == name and c.verdict != 'pending'), key=lambda c: c.source[:1])
    review = found.get('review')
    if asks_own_tests(work) and review and review.verdict == 'pass' and not review.own_tests:
        found['review'] = replace(review, verdict='pending')
    return found


def asks_own_tests(work):
    """Whether the reviewer must say how the project's own tests went: neither GitHub nor a Mac runs them. Pure."""
    return work.github_tests == 0 and 'mac' not in work.required


def silent_on_tests(work, run):
    """A review that passed without a word on the project's own tests, where GitHub runs none. Pure.
    Such a one started while GitHub's tests were still required, so nobody asked it."""
    return bool(asks_own_tests(work) and run.returns == 'verdict' and run.ending == 'done' and run.result
                and run.result.verdict == 'pass' and not run.result.own_tests)


def tests_note(work, checks):
    """What stands in the place of the tests where GitHub runs none, or None. Pure, and never a worker's own words."""
    if work.github_tests != 0:
        return None
    if not asks_own_tests(work):
        return 'The Mac build runs the tests'
    review = standing(work, checks).get('review')
    said = review and review.own_tests
    return {None: 'No tests on GitHub; the reviewer runs them', 'none': 'This project has no tests'}.get(
        said, 'No tests on GitHub; the reviewer ran them')


def may_merge(work, checks):
    """The merge rule. Pure: the caller reads head and base from GitHub first."""
    verdicts = {name: check.verdict for name, check in standing(work, checks).items()}
    return bool(work.state == 'checking' and work.approved and work.problem is None and work.ask is None
                and work.head_oid and work.base_oid and not changed_issues(work)
                and all(verdicts.get(name) == 'pass' for name in work.required))


def question_current(work):
    """False when an answer would be refused: ask anew with `ask`. Pure."""
    changed = changed_issues(work)
    return (work.ask is not None and work.ask.scope_hash == work.scope_hash and work.ask.commit_oid == work.head_oid
            and bool(work.ask.issue_texts) == bool(changed)
            and all((number, digest) in changed for number, _, _, digest in work.ask.issue_texts))


def difference(work, runs):
    """The planner's sentence about exactly the text that is new now, or ''. Pure."""
    return next((run.result.difference for run in sorted(runs, key=lambda run: -run.ordinal)
                 if run.work_id == work.id and run.ending == 'done' and run.saw
                 and run.saw == changed_issues(work) and run.result.difference), '')


# Reading

def _plain(row, *left_out):
    return {key: row[key] for key in row.keys() if not key.endswith('_json') and key not in left_out}


def _question(value):
    value.pop('check', None)
    value['answers'] = tuple(t.Answer(**answer) for answer in value['answers'])
    value['issue_texts'] = tuple(map(tuple, value['issue_texts']))
    return t.Question(**value)


def _result(value):
    value.update(missing=tuple(t.Missing(**item) for item in value['missing']),
                 findings=tuple(t.Finding(**item) for item in value['findings']),
                 concern=value['concern'] and t.Concern(**{**value['concern'], 'areas': tuple(value['concern']['areas'])}),
                 works=tuple(value['works']), own_tests=tuple(value.get('own_tests', ())))
    return t.Result(**value)


def _run(row):
    code, network, services = json.loads(row['access_json'])
    return t.Run(**_plain(row, 'log_ref', 'stopping'), access=(code, network, tuple(services)),
                 saw=tuple(map(tuple, json.loads(row['saw_json']))),
                 result=_result(json.loads(row['result_json'])) if row['result_json'] else None)


def _check(row):
    return t.Check(**_plain(row), source=tuple(json.loads(row['source_json'])),
                   findings=tuple(t.Finding(**item) for item in json.loads(row['findings_json'])))


def _work(db, row):
    needs = tuple(json.loads(row['needs_json']))
    waits = row['state'] == 'planned' and not row['approval_json'] and row['moved_why'] != 'Planned'
    return t.Work(**_plain(row, 'moved_why', 'merge_oid', 'go_ahead', 'ready_at', 'github_tests', 'tests_now'), needs=needs,
                  why=row['moved_why'] if waits else None,
                  required=required_checks(needs, row['tests_now']), github_tests=row['tests_now'],
                  issues=tuple(t.Issue(*issue) for issue in db.execute(
                      'SELECT number,title,body,text_hash,latest_hash,seen_hash,latest_title,latest_body '
                      'FROM work_issues WHERE work_id=? ORDER BY number', (row['id'],))),
                  done_when=tuple(json.loads(row['done_when_json'])), members=tuple(json.loads(row['members_json'])),
                  approval=t.Approval(**json.loads(row['approval_json'])) if row['approval_json'] else None,
                  ask=_question(json.loads(row['ask_json'])) if row['ask_json'] else None,
                  decisions=tuple(t.Decision(*item) for item in db.execute(
                      'SELECT subject,kind,question,answer,action,actor,at FROM decisions WHERE work_id=? ORDER BY sequence',
                      (row['id'],))))


# A finished Work keeps what was so when it finished.
_WORKS = ("SELECT w.*, r.full_name AS repository, CASE WHEN w.state='finished' THEN w.github_tests ELSE "
          '(SELECT present FROM github_tests WHERE repository_id=w.repository_id) END AS tests_now '
          'FROM works w JOIN repositories r ON r.id=w.repository_id ')
_CHECKS = "SELECT c.*, (SELECT json_extract(result_json,'$.own_tests[0]') FROM runs WHERE id=c.run_id) AS own_tests FROM checks c "
# GitHub signs its own commit of the same tree; only the receipt knows its id.
_RUNS = ("SELECT r.*, (SELECT json_extract(p.receipt_json,'$.head_oid') FROM publication_receipts p "
         'JOIN publication_intents i ON i.id=p.intent_id WHERE i.job_id=r.id) AS published_oid FROM runs r ')


def get(db, work_id):
    """-> types.Work"""
    row = db.execute(_WORKS + 'WHERE w.id=?', (work_id,)).fetchone()
    _require(row, 'work_unknown', 'This Work does not exist')
    return _work(db, row)


def snapshot(db):
    """-> types.Snapshot: every open Work in order, then the latest finished
    ones, their Runs and Checks, and each repository's latest planner Run.
    Also takes a connection from `store.read_snapshot()`.
    """
    rows = [*db.execute(_WORKS + "WHERE w.state!='finished' ORDER BY w.position"),
            *db.execute(_WORKS + "WHERE w.state='finished' ORDER BY w.moved_at DESC,w.position DESC LIMIT ?",
                        (FINISHED_SHOWN,))]
    keys, among = (_json([row['id'] for row in rows]),), 'work_id IN (SELECT value FROM json_each(?)) '
    return t.Snapshot(
        version=db.execute('SELECT (SELECT COALESCE(SUM(version),0) FROM works) + '
                           '(SELECT COUNT(*)+COUNT(ended_at) FROM runs WHERE work_id IS NULL)').fetchone()[0],
        works=tuple(_work(db, row) for row in rows),
        runs=tuple(map(_run, db.execute(
            _RUNS + f'WHERE {among} OR work_id IS NULL AND ordinal=(SELECT MAX(o.ordinal) FROM runs o '
            'WHERE o.work_id IS NULL AND o.repository_id=r.repository_id) ORDER BY started_at DESC,ordinal DESC', keys))),
        checks=tuple(map(_check, db.execute(_CHECKS + f'WHERE {among} ORDER BY at,name', keys))))


def switched_at(db, repository_id):
    """Changes whenever a person switches the repository off, or on again."""
    row = db.execute('SELECT at FROM ready_after WHERE repository_id=?', (repository_id,)).fetchone()
    return row and row[0]


def github_tests(db, repository_id):
    """What is known about tests on GitHub for this project -> a row with `present` and `commit_oid`, or None."""
    return db.execute('SELECT * FROM github_tests WHERE repository_id=?', (repository_id,)).fetchone()


def know_github_tests(db, repository_id, *, present, commit_oid):
    """Save whether this commit of the project has workflows. A yes stays, also for Works that are already checking."""
    before = github_tests(db, repository_id)
    present = int(present or bool(before and before['present']))
    db.execute('INSERT INTO github_tests VALUES(?,?,?) ON CONFLICT(repository_id) DO UPDATE SET present=excluded.present,'
               'commit_oid=excluded.commit_oid', (repository_id, present, commit_oid))
    if before is None or before['present'] != present:
        for row in db.execute("SELECT id FROM works WHERE state!='finished' AND repository_id=?", (repository_id,)).fetchall():
            _set(db, row[0])


def _foreign_merge(db, work_id):
    return db.execute('SELECT foreign_merge_json FROM works WHERE id=?', (work_id,)).fetchone()[0]


def planner_runs(db, repository_id, since):
    """Planner Runs without a Work that started after `since`, and always the latest -> newest first."""
    return tuple(map(_run, db.execute(
        _RUNS + 'WHERE r.work_id IS NULL AND r.repository_id=? AND (r.started_at>? OR r.ordinal=(SELECT MAX(ordinal) FROM runs '
        'WHERE work_id IS NULL AND repository_id=r.repository_id)) ORDER BY r.ordinal DESC', (repository_id, since)).fetchall()))


def _live_run(db, work_id):
    return db.execute("SELECT * FROM runs WHERE work_id=? AND state!='ended'", (work_id,)).fetchone()


def _merge_sent(db, work_id):
    """A merge that may have happened is only observed, never replaced."""
    return db.execute("SELECT 1 FROM effects WHERE work_id=? AND kind='merge' "
                      "AND status IN ('sent','uncertain','confirmed')", (work_id,)).fetchone()


# Writing

def _set(db, work_id, **fields):
    db.execute('UPDATE works SET ' + ''.join(key + '=?,' for key in fields) + 'version=version+1 WHERE id=?',
               (*fields.values(), work_id))


def _move(db, work, state, why, now, **fields):
    _set(db, work.id, state=state, moved_why=why, moved_at=now, **fields)


def _open(db, work_id, version):
    work = get(db, work_id)
    _require(work.state != 'finished', 'finished', 'This Work is finished')
    _require(work.version == version, 'stale', 'This Work changed; read it again')
    return work


def _rescope(db, work, now, person=None, needs=None):
    """The fields of a scope that just changed. `person` said yes to the change:
    that extends an approval, and never makes one."""
    needs = list(work.needs if needs is None else needs)
    issues = [tuple(row) for row in db.execute('SELECT number,title,body FROM work_issues WHERE work_id=?', (work.id,))]
    kept = person and work.approved
    scope = scope_hash(work.repository_id, issues, work.goal, work.done_when, work.risk, needs, work.base_branch, work.members if kept else ())
    approval = _json(asdict(t.Approval(person, 'board', scope, now))) if kept else None
    return dict(needs_json=_json(needs), scope_hash=scope, approval_json=approval)


def propose(db, *, repository_id, issues, goal, done_when, risk, needs, base_branch, now, work_id=None):
    """Make a planned Work from (number, title, body) issues -> work id.

    Replaces planned Works that nobody approved and that hold one of the issues.
    With `work_id` it fills that unapproved Work anew, also one whose approval lapsed.
    Refuses `issue_taken` when an issue is in any other unfinished Work.
    In a project with a Mac of its own, every Work needs a Mac build.
    """
    needs = {*needs, *(('mac',) if projects.mac_runner(db, repository_id) else ())}
    issues, done_when, needs = sorted(map(tuple, issues)), list(done_when), sorted(set(needs))
    numbers = [issue[0] for issue in issues]
    _require(numbers and len(set(numbers)) == len(numbers) and risk in t.RISKS
             and all(isinstance(text, str) and text.strip() for text in (goal, base_branch, *done_when, *needs)),
             'invalid_work', 'A Work needs issues, a goal, a risk and a base branch')
    held = [get(db, row[0]) for row in db.execute(
        'SELECT DISTINCT w.id FROM work_issues i JOIN works w ON w.id=i.work_id WHERE i.active=1 AND i.repository_id=? '
        'AND i.number IN (SELECT value FROM json_each(?)) ORDER BY w.position', (repository_id, _json(numbers))).fetchall() if row[0] != work_id]
    lapsed = any(work.lapsed for work in held)
    held = [get(db, work_id), *held] if work_id else held
    _require(not lapsed and all(work.state == 'planned' and not work.approval and work.repository_id == repository_id for work in held),
             'issue_taken', 'An issue is already in an unfinished Work')
    fields = dict(goal=goal, done_when_json=_json(done_when), risk=risk, needs_json=_json(needs), base_branch=base_branch,
                  scope_hash=scope_hash(repository_id, issues, goal, done_when, risk, needs, base_branch))
    if held:
        work_id = held[0].id
        _set(db, work_id, **fields)
        db.execute('DELETE FROM work_issues WHERE work_id=?', (work_id,))
    else:
        work_id = str(uuid.uuid4())
        fields.update(id=work_id, repository_id=repository_id, state='planned', created_at=now, moved_at=now,
                      moved_why='Planned', position=db.execute('SELECT COALESCE(MAX(position),0)+1 FROM works').fetchone()[0])
        db.execute(f"INSERT INTO works({','.join(fields)}) VALUES({','.join('?' * len(fields))})", tuple(fields.values()))
    for other in held[1:]:
        if {issue.number for issue in other.issues} <= set(numbers):
            _finish(db, other, 'dropped', 'Planned again in another Work', now)
            continue
        db.execute('DELETE FROM work_issues WHERE work_id=? AND number IN (SELECT value FROM json_each(?))',
                   (other.id, _json(numbers)))
        _set(db, other.id, **_rescope(db, other, now))
    for number, title, body in issues:
        digest = text_hash(title, body)
        db.execute('INSERT INTO work_issues(work_id,repository_id,number,title,body,text_hash,latest_title,latest_body,'
                   'latest_hash) VALUES(?,?,?,?,?,?,?,?,?)', (work_id, repository_id, number, title, body, digest, title, body, digest))
    return work_id


def say(db, work, why=None):
    """What this planned Work waits for, on the board. None: nothing special."""
    if work.why != why:
        _set(db, work.id, moved_why=why or 'Planned')


def _approve(db, work, scope, person, source, now, **fields):
    _require(work.state == 'planned', 'not_planned', 'Only a planned Work can be approved')
    _require(work.scope_hash == scope, 'stale', 'The approval is for another scope')
    if not work.approved:
        _set(db, work.id, approval_json=_json(asdict(t.Approval(person, source, scope, now))), moved_why='Planned', **fields)


def approve(db, work_id, *, scope_hash, actor, labeled_at, edited_at, now, parent=None, members=()):
    """The `ready` label, added by `actor` (people.Actor). For a group, `edited_at`
    is the latest edit of the parent, its list and every issue (None: never edited),
    `parent` its number and `members` every issue below it, open or closed. A Work
    whose approval lapsed keeps its branch, commit, pull request and Runs, and starts
    a new scope with fresh tries.
    """
    _require(is_person(actor, db), 'not_a_person', 'Only a person with write access can approve')
    _require(edited_at is None or labeled_at > edited_at, 'edited_after_ready', 'An issue was edited after `ready`')
    work, members, fields = get(db, work_id), sorted(members), {}
    _require(work.scope_hash == scope_hash, 'stale', 'The approval is for another scope')
    ready_at = db.execute('SELECT ready_at FROM works WHERE id=?', (work_id,)).fetchone()[0]
    _require(not work.lapsed or labeled_at > ready_at, 'edited_after_ready', 'The group changed after `ready`')
    off = db.execute('SELECT at FROM ready_after WHERE repository_id=?', (work.repository_id,)).fetchone()
    _require(off is None or labeled_at > off[0], 'edited_after_ready', 'The repository was switched on, or Forge was reset, after `ready`')
    if parent or members:
        _require(parent and parent not in members and len(set(members)) == len(members)
                 and {issue.number for issue in work.issues} <= set(members), 'invalid_group', 'This is not the group of this Work')
    if work.lapsed:
        fields = dict(builds_used=0, mac_rounds=0)
    if members and not work.approved:
        # What was built and checked before the list changed was for another scope, also when the old list is back.
        scope_hash = manifest_hash([scope_hash, members, now])
        work = replace(work, scope_hash=scope_hash)
    _approve(db, work, scope_hash, actor.login, 'ready', now, scope_hash=scope_hash, parent_number=parent,
             members_json=_json(members), ready_at=labeled_at, **fields)


def approve_setup(db, work_id, *, now):
    """The installer's own test issue, by the operator who approved the plan.

    The Work must have exactly the scope the plan covers: that one issue with its
    title as the goal, no "done when", no needs, low risk, the default branch.
    """
    work, plan = get(db, work_id), setup_issue.approved_in(db)
    _require(plan and work.scope_hash == scope_hash(**plan[0]), 'not_setup_issue',
             'Setup approves only its own unchanged test issue')
    _approve(db, work, work.scope_hash, plan[1], 'setup', now)


def bare(name):
    """A tool, service or access without its version."""
    return (re.match('[a-z0-9_-]+', name.strip().lower()) or [name])[0]


def refused_access(work, runs):
    """What a person said this scope must do without. That is settled: a worker that asks again asks nothing new."""
    asked = {d.subject for d in work.decisions if d.kind == 'more' and d.do == 'resume' and d.actor != FORGE}
    return {bare(item.name) for run in runs if run.scope_hash == work.scope_hash and 'run:' + run.id in asked and run.result
            for item in run.result.missing if item.kind == 'access'}


def _supplied(missing, work, template, last):
    """Does this template, or what a person allowed, now offer what a Run lacked?"""
    name, offered = bare(missing.name), {*map(bare, template.tools + template.services)}
    if template.network == 'packages':
        offered |= {'network', 'packages'}
    if missing.kind == 'access':  # Another template may offer more than a person allowed.
        return name in map(bare, work.needs) or template.name == last['template'] and name in offered
    return name in offered


def _checks_of(db, work_id):
    return tuple(map(_check, db.execute(_CHECKS + 'WHERE work_id=?', (work_id,)).fetchall()))


def _runs_of(db, work_id):
    return tuple(map(_run, db.execute(_RUNS + 'WHERE r.work_id=? ORDER BY r.ordinal', (work_id,)).fetchall()))


def _counts(db, work, template, input_oid, base_oid, conflict):
    """The tries this Run uses up, or a refusal when nothing asks for it."""
    kind = template.returns
    if kind == 'plan':
        return None
    last = db.execute("SELECT * FROM runs WHERE work_id=? AND returns=? AND scope_hash=? AND (returns='change' "
                      'OR input_oid=? AND base_oid=?) ORDER BY ordinal DESC LIMIT 1',
                      (work.id, kind, work.scope_hash, input_oid, base_oid)).fetchone()
    if last is None:
        return 'builds' if kind == 'change' else None
    # An answer about one Run lets only that Run go on. Any other counts for the next Run.
    about = db.execute('SELECT action,actor FROM decisions WHERE work_id=? AND subject=? ORDER BY sequence DESC LIMIT 1',
                       (work.id, 'run:' + last['id'])).fetchone()
    said = about[0] if about else db.execute('SELECT go_ahead FROM works WHERE id=?', (work.id,)).fetchone()[0]
    if last['ending'] == 'failed':
        return 'builds' if kind == 'change' and not last['fault'] else 'faults'
    if last['ending'] == 'blocked':
        go_on = about and said in UNBLOCK_ANSWERS
        lacked = _result(json.loads(last['result_json'])).missing if last['result_json'] else ()
        refused = refused_access(work, _runs_of(db, work.id)) if go_on else ()
        # Forge can answer a worker's question, or repeat a person's no. Only a person can settle anything else.
        _require(go_on and about['actor'] != FORGE or all(
            go_on and (item.kind == 'answer' or bare(item.name) in refused) or _supplied(item, work, template, last) for item in lacked),
            'needs_answer', 'What the last Run lacked is still missing')
        if go_on:
            return None
        return 'swaps' if last['template'] != template.name else 'faults'
    if last['ending'] == 'stopped':
        return None if last['stopping'] or said in GO_ON_ANSWERS else 'faults'
    if kind == 'security':
        judged = [r for r in _runs_of(db, work.id) if r.ending == 'done'
                  and (r.returns, r.input_oid, r.scope_hash) == (kind, input_oid, work.scope_hash)]
        cleared = any((d.subject, d.do, d.actor) == ('run:' + judged[-1].id, 'resume', FORGE) for d in work.decisions)
        if _undescribed(judged[-1].result) and (cleared or [r.base_oid for r in judged].count(judged[-1].base_oid) == 1):
            return None  # One more try to say it plainly, and another each time that problem is cleared.
    if silent_on_tests(work, next(r for r in _runs_of(db, work.id) if r.id == last['id'])):
        return 'faults'
    _require(kind == 'change', 'already_judged', 'This commit already has this verdict')
    if last['ordinal'] != db.execute("SELECT MAX(ordinal) FROM runs WHERE work_id=? AND returns='change'", (work.id,)).fetchone()[0]:
        return 'builds'  # An edit was made and undone: what was built since is not this.
    verdicts = {name: check.verdict for name, check in standing(work, _checks_of(db, work.id)).items()}
    failing = {name for name, verdict in verdicts.items() if verdict == 'changes'}
    refused = next((d.do for d in reversed(work.decisions) if d.subject == f'check:security:{work.head_oid}'), None) == 'retry'
    if refused and verdicts.get('security') == 'ask':
        failing.add('security')  # A person's no to a risk stands when the base moves.
    _require(said in BUILD_ANSWERS or work.state == 'checking' and (failing or conflict), 'nothing_to_build',
             'No check, conflict or answer asks for another build')
    return 'mac' if failing == {'mac'} else 'builds'


def start_run(db, work_id, *, version, template, provider, model, input_oid, base_oid,
              container, slot, now, counts=None, repository_id=None, conflict=False, saw=()):
    """Save a starting Run, its fence and its container lease -> types.Run.

    `template` is a types.Template. Which tries are used up is worked out here from
    what happened last; `counts` is accepted and ignored. `conflict`: GitHub shows
    that this head cannot be merged. What the template returns decides: `change` needs approval and moves the Work to building, `verdict`
    and `security` need it to be checking. `plan` runs before any Work (work_id
    and version None, repository_id given), or on a Work whose issues changed
    after approval, and moves nothing. Nothing starts while an earlier container
    of this Work (or planner of this repository) is not proven gone. `saw` is the
    (number, text hash) of each issue a planner without a Work is given.
    """
    work, kind = None if work_id is None else _open(db, work_id, version), template.returns
    if work is None:
        _require(kind == 'plan' and repository_id, 'needs_work', 'Only a planner runs without a Work')
    else:
        _require(repository_id in (None, work.repository_id), 'needs_work', 'The Work is in another repository')
        repository_id, changed = work.repository_id, changed_issues(work)
        _require(work.problem is None and (work.state != 'waiting' or kind == 'plan'), 'held',
                 'This Work waits for a person or for Forge')
        _require(bool(changed) == (kind == 'plan'), 'issue_changed',
                 'Only a planner starts while an issue is changed, and only then')
        _require(not _merge_sent(db, work_id), 'merge_sent', 'A merge may already have happened')
        if kind == 'change':
            _require(work.approved, 'not_approved', 'A person has not approved this scope')
        elif kind != 'plan':
            _require(work.state == 'checking' and (input_oid, base_oid) == (work.head_oid, work.base_oid),
                     'not_checking', 'A check needs the exact published commit and base')
    _require(kind == 'change' or template.code == 'read', 'invalid_template', 'Only a builder writes code')
    mine = 'r.work_id IS ? AND r.repository_id=?'
    _require(not db.execute(f"SELECT 1 FROM runs r JOIN leases l ON l.run_id=r.id WHERE {mine} "
                            "AND (r.state!='ended' OR l.released_at IS NULL)", (work_id, repository_id)).fetchone(),
             'run_live', 'An earlier Run or its container is not proven gone')
    if template.model == 'other':
        built = db.execute(f'SELECT provider FROM ({_RUNS}) WHERE work_id=? AND published_oid=? ORDER BY ordinal DESC',
                           (work_id, input_oid)).fetchone()
        _require(not built or built[0] != provider, 'same_provider', 'The provider that built it cannot judge it')
    _require(not db.execute('SELECT 1 FROM leases WHERE slot=? AND released_at IS NULL UNION ALL '
                            'SELECT 1 FROM auxiliary_leases WHERE slot=?', (slot, slot)).fetchone(),
             'slot_taken', 'This slot is still in use')
    minutes, fields = template.minutes, {}
    if work is not None:
        minutes = min(minutes, int(work.minutes_limit - work.minutes_used))
        _require(minutes > 0, 'minutes_used_up', 'The minutes of this Work are used up')
        counts = _counts(db, work, template, input_oid, base_oid, conflict)
    if work is not None and counts:
        column, limit = COUNTERS[counts]
        _require(getattr(work, column) < limit, 'limit_reached', 'No tries of this kind remain')
        fields[column] = getattr(work, column) + 1
    if kind != 'plan':
        fields['go_ahead'] = None  # An answer lets one Run start.
    ordinal = db.execute(f'SELECT COALESCE(MAX(ordinal),0)+1 FROM runs r WHERE {mine}', (work_id, repository_id)).fetchone()[0]
    values = dict(id=str(uuid.uuid4()), repository_id=repository_id, work_id=work_id, ordinal=ordinal, returns=kind,
                  template=template.name, template_hash=template.hash, provider=provider, model=model, input_oid=input_oid,
                  base_oid=base_oid, scope_hash=work.scope_hash if work else '', fence=uuid.uuid4().hex,
                  access_json=_json([template.code, template.network, list(template.services)]),
                  saw_json=_json(changed_issues(work) if work else saw), minutes_reserved=minutes, state='starting', started_at=now)
    db.execute(f"INSERT INTO runs({','.join(values)}) VALUES({','.join('?' * len(values))})", tuple(values.values()))
    db.execute('INSERT INTO leases(run_id,container,slot,acquired_at) VALUES(?,?,?,?)', (values['id'], container, slot, now))
    if kind == 'change' and work.state != 'building':
        _move(db, work, 'building', f'{template.name} started', now, **fields)
    elif work is not None:
        _set(db, work_id, **fields)
    return _run(db.execute(_RUNS + 'WHERE r.id=?', (values['id'],)).fetchone())


def mark_running(db, run_id, *, fence, container_id):
    """The container exists -> True, or False when this Run no longer owns it or must stop."""
    row = db.execute("SELECT work_id FROM runs WHERE id=? AND fence=? AND state!='ended' AND stopping=0", (run_id, fence)).fetchone()
    if row is None:
        return False
    db.execute("UPDATE runs SET state='running' WHERE id=?", (run_id,))
    db.execute('UPDATE leases SET container_id=? WHERE run_id=?', (container_id, run_id))
    _set(db, row[0])
    return True


def _undescribed(result):
    """A person must decide about a risk, but there is no sentence to show."""
    return bool(result.verdict == 'pass' and result.concern and result.concern.areas and not result.concern.about.strip())


def _with_earlier(db, run, result):
    """What a check says, with what earlier Runs said about the same commit and scope, on any base.

    `changes` stays for good, and a risk until a person accepts it. So another Run can add
    to a verdict, but never take from it. Each saved result holds all that is still open,
    which makes the last one enough. Accepted areas are left out: nobody is asked twice.
    """
    this = run['work_id'], run['input_oid'], run['scope_hash']
    row = db.execute("SELECT result_json,EXISTS(SELECT 1 FROM checks c WHERE c.run_id=r.id AND c.verdict='pass' "
                     "AND json_array_length(c.source_json)=2) AS accepted FROM runs r WHERE work_id=? AND input_oid=? "
                     "AND scope_hash=? AND returns=? AND ending='done' ORDER BY ordinal DESC LIMIT 1",
                     (*this, run['returns'])).fetchone()
    before, concern = _result(json.loads(row['result_json'])) if row else None, result.concern
    areas = set(concern.areas or (t.OTHER_RISK,)) if concern else set()
    if before and before.concern and not row['accepted']:
        areas |= {*before.concern.areas}
    areas -= _accepted(db, *this)
    if areas or concern:
        concern = replace(concern or t.Concern(''), areas=tuple(sorted(areas)))
    if before and before.verdict == 'changes':
        result = replace(result, verdict='changes', findings=tuple(dict.fromkeys((*before.findings, *result.findings))))
    return replace(result, concern=concern)


def end_run(db, run_id, *, fence, ending, minutes, now, result=None, fault=None,
            output_oid=None, tokens=None, log_ref=None):
    """Save how a Run ended -> True. An old fence or an ended Run: False, and
    nothing changes. An issue that changed gives its Run a new fence: with that
    one it ends as stopped, whatever is given, and keeps `output_oid`. The lease stays until `release`.
    A check's result is saved together with what earlier Runs said about the same commit.
    """
    row = db.execute("SELECT * FROM runs WHERE id=? AND fence=? AND state!='ended'", (run_id, fence)).fetchone()
    if row is None:
        return False
    if row['stopping']:
        ending, result, fault = 'stopped', None, None
    _require(ending in t.ENDINGS and (fault is None or fault in t.FAULTS and ending == 'failed'),
             'invalid_ending', 'A Run ends done, blocked, failed or stopped')
    _require(ending != 'done' or result and result.outcome == 'done' and (output_oid or row['returns'] != 'change')
             and (row['returns'] not in JUDGES.values() or result.verdict in ('pass', 'changes')),
             'invalid_ending', 'A finished Run needs its result, a build its commit and a check its verdict')
    if ending == 'done' and row['returns'] in JUDGES.values():
        result = _with_earlier(db, row, result)
    db.execute("UPDATE runs SET state='ended',ending=?,result_json=?,fault=?,output_oid=?,minutes=?,tokens_json=?,"
               'log_ref=?,ended_at=? WHERE id=?',
               (ending, _json(asdict(result)) if result else None, fault, output_oid, minutes,
                None if tokens is None else _json(tokens), log_ref, now, run_id))
    db.execute('UPDATE works SET minutes_used=minutes_used+?,version=version+1 WHERE id=?', (minutes, row['work_id']))
    return True


def release(db, run_id, *, now):
    """The Run ended and its container is proven gone; its slot is free."""
    db.execute('UPDATE leases SET released_at=? WHERE run_id=? AND released_at IS NULL', (now, run_id))


def published(db, work_id, *, version, branch, pull_number, head_oid, base_oid, base_ref, now):
    """GitHub shows the last build: building -> checking.

    The publication receipt of that Run must name this repository, branch, pull
    request and head, and a Work keeps its branch and pull request. While
    checking, the same head with a new base only records the new base.
    `base_ref` is the branch the pull request targets on GitHub now.
    """
    work = _open(db, work_id, version)
    _require(not changed_issues(work), 'issue_changed', 'An issue changed after approval')
    _require(base_ref == work.base_branch, 'wrong_base', 'The pull request targets a branch that nobody approved')
    if work.state == 'checking' and (branch, pull_number, head_oid) == (work.branch, work.pull_number, work.head_oid):
        _set(db, work_id, base_oid=base_oid)
        return
    _require(work.state == 'building', 'not_building', 'Only a finished build is published')
    build = db.execute("SELECT r.*,(SELECT p.receipt_json FROM publication_receipts p JOIN publication_intents i "
                       "ON i.id=p.intent_id WHERE i.job_id=r.id) AS receipt FROM runs r WHERE r.work_id=? "
                       "AND r.returns='change' ORDER BY r.ordinal DESC LIMIT 1", (work_id,)).fetchone()
    receipt = json.loads(build['receipt'] or '{}') if build else {}
    _require(build and build['ending'] == 'done' and head_oid and build['scope_hash'] == work.scope_hash
             and [receipt.get(name) for name in ('repository_id', 'branch', 'pull_number', 'head_oid')]
             == [work.repository_id, branch, pull_number, head_oid]
             and work.branch in (None, branch) and work.pull_number in (None, pull_number),
             'not_published', 'No receipt ties this commit and pull request to the last build')
    _move(db, work, 'checking', 'The build is published', now, branch=branch, pull_number=pull_number,
          head_oid=head_oid, base_oid=base_oid)


def _order(source, verdict):
    """GitHub's run number and attempt, or the Run's ordinal. A final verdict is
    newer than `pending` from the same source."""
    return (tuple(source[1:]) if len(source) == 3 else tuple(source)), verdict != 'pending'


def record_check(db, work_id, name, *, commit_oid, base_oid, scope_hash, source, now, verdict=None,
                 findings=(), run_id=None, url=None):
    """Save a verdict -> True, or False when a newer source already spoke, or a judge that only starts again.

    `source` is (run ordinal,) for review and security, and GitHub's
    (workflow run id, run number, attempt) for tests and mac. The verdict and
    findings of review and security come from the saved result of `run_id`; a
    given verdict that differs is refused. A risk that a person accepted for this
    commit and scope is not asked about again on another base: `end_run` left it out.
    """
    work, source = get(db, work_id), tuple(source)
    if name in JUDGES:
        run = db.execute('SELECT * FROM runs WHERE id=? AND work_id=?', (run_id, work_id)).fetchone()
        _require(run and source == (run['ordinal'],) and run['returns'] == JUDGES[name]
                 and (run['input_oid'], run['base_oid'], run['scope_hash']) == (commit_oid, base_oid, scope_hash)
                 and run['ending'] in (None, 'done'), 'invalid_check', 'This Run did not judge this commit')
        said, findings = 'pending', ()
        if run['ending']:
            result = _result(json.loads(run['result_json']))
            findings = result.findings
            said = result.verdict
            if said == 'pass' and result.concern and result.concern.areas:
                said = 'ask'
        _require(verdict in (None, said), 'invalid_check', 'The Run said something else')
        verdict = said
    else:
        _require(name in ('tests', 'mac') and verdict in ('pending', 'pass', 'changes') and run_id is None and len(source) == 3
                 and all(type(part) is int for part in source), 'invalid_check', 'GitHub gives this verdict')
    if work.state == 'finished':
        return False
    where = (work_id, name, commit_oid, base_oid, scope_hash)
    prior = db.execute('SELECT source_json,verdict FROM checks WHERE work_id=? AND name=? AND commit_oid=? '
                       'AND base_oid=? AND scope_hash=?', where).fetchone()
    if prior and (_order(source, verdict) <= _order(json.loads(prior[0]), prior[1])
                  or name in JUDGES and verdict == 'pending' != prior[1]):  # A repeat may fail: what was found stays.
        return False
    db.execute('INSERT OR REPLACE INTO checks(work_id,name,commit_oid,base_oid,scope_hash,verdict,findings_json,run_id,'
               'url,source_json,at) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
               (*where, verdict, _json([asdict(item) for item in findings]), run_id, url, _json(list(source)), now))
    _set(db, work_id)
    return True


def _accepted(db, work_id, commit_oid, scope_hash):
    """The named areas of risk a person accepted for this commit and scope, on any base."""
    rows = db.execute("SELECT r.result_json FROM checks c JOIN runs r ON r.id=c.run_id WHERE c.work_id=? AND c.name='security' "
                      "AND c.commit_oid=? AND c.scope_hash=? AND c.verdict='pass' AND json_array_length(c.source_json)=2",
                      (work_id, commit_oid, scope_hash))
    return {area for row in rows for area in json.loads(row[0])['concern']['areas']} - {t.OTHER_RISK}


def _security_ask(db, work):
    """The check that asks about a risk now: Run, commit, base, scope and areas."""
    check = standing(work, _checks_of(db, work.id)).get('security')
    if check is None or check.verdict != 'ask':
        return None
    result = db.execute('SELECT result_json FROM runs WHERE id=?', (check.run_id,)).fetchone()[0]
    return [check.run_id, check.commit_oid, check.base_oid, check.scope_hash, json.loads(result)['concern']['areas']]


def ask(db, work_id, question, *, version, now):
    """Set or replace the one open question -> its id. No Run may be live.

    Fills id, scope_hash and commit_oid. While an issue is changed, only a question
    offering use_new_text or keep_text is accepted. Its `issue_texts` are the changed
    issues it shows, as they are now; the others are asked about next. The wording
    is `questions.validate`'s to judge; here only what an answer needs to work.
    """
    work = _open(db, work_id, version)
    _require(not _live_run(db, work_id), 'run_live', 'Stop the Run before asking')
    _require(not _merge_sent(db, work_id), 'merge_sent', 'A merge may already have happened')
    changed = [(issue.number, issue.latest_title, issue.latest_body, issue.latest_hash)
               for issue in work.issues if issue.changed]
    texts = tuple(map(tuple, question.issue_texts))
    actions = [item.do for item in question.answers]
    _require(question.question and question.subject and len(actions) in (2, 3) and len({item.id for item in question.answers}) == len(actions)
             and set(actions) <= set(t.ANSWER_ACTIONS), 'invalid_question', 'A question needs two or three known answers')
    _require(bool(changed) == bool(texts) == bool({'use_new_text', 'keep_text'} & set(actions)), 'issue_changed',
             'A changed issue is asked about first, and only then')
    _require(len(set(texts)) == len(texts) and set(texts) <= set(changed), 'issue_changed',
             'The question shows a text that is not the one GitHub shows now')
    _require('accept_risk' not in actions or _security_ask(db, work), 'invalid_question',
             'The security check did not ask this')
    _require(work.approved or not {'more_minutes', 'allow_access'} & set(actions), 'not_approved',
             'Only an approved Work can get more')
    for item in question.answers:
        _require(item.do != 'more_minutes' or type(item.value) is int and item.value > work.minutes_limit,
                 'invalid_question', 'More time needs a higher limit')
        _require(item.do != 'allow_access' or isinstance(item.value, (tuple, list)) and item.value
                 and all(isinstance(need, str) and need for need in item.value),
                 'invalid_question', 'More access needs the names of what is allowed')
    asked = _json({**asdict(replace(question, id=uuid.uuid4().hex, scope_hash=work.scope_hash, commit_oid=work.head_oid, issue_texts=texts)),
                   'check': _security_ask(db, work)})
    if work.state == 'waiting':
        _set(db, work_id, ask_json=asked)
    else:
        _move(db, work, 'waiting', question.question, now, ask_json=asked, back_to=work.state)
    return json.loads(asked)['id']


def _decide(db, work_id, question_id, decision):
    db.execute('INSERT INTO decisions(question_id,work_id,subject,kind,question,answer,action,actor,at) VALUES(?,?,?,?,?,?,?,?,?)',
               (question_id, work_id, *asdict(decision).values()))


def answer(db, work_id, *, ask_id, answer_id, actor, now):
    """The signed-in operator (people.Actor) answers the exact open question -> types.Answer.

    Refuses `question_stale` when the question, scope, commit or issue texts are
    no longer the ones shown.
    """
    work = get(db, work_id)
    _require(is_person(actor, db) and actor.source == 'operator', 'not_a_person', 'Only the signed-in operator can answer')
    _require(work.ask and work.ask.id == ask_id and question_current(work), 'question_stale',
             'This question changed or was already answered')
    chosen = next((item for item in work.ask.answers if item.id == answer_id), None)
    _require(chosen, 'answer_unknown', 'This is not one of the answers')
    why, to, fields = f'{actor.login} answered: {chosen.label}', work.back_to, {}
    _decide(db, work_id, ask_id, t.Decision(work.ask.subject, work.ask.kind, work.ask.question, chosen.label, chosen.do,
                                            actor.login, now))
    if chosen.do == 'drop':
        _finish(db, work, 'dropped', why, now)
        return chosen
    if chosen.do == 'use_new_text':
        for number, title, body, digest in work.ask.issue_texts:
            db.execute('UPDATE work_issues SET title=?,body=?,text_hash=?,seen_hash=NULL WHERE work_id=? AND number=?',
                       (title, body, digest, work_id, number))
        fields = _rescope(db, work, now, actor.login)
        to = 'building' if to == 'checking' else to
    elif chosen.do == 'keep_text':
        for number, _, _, digest in work.ask.issue_texts:
            db.execute('UPDATE work_issues SET seen_hash=? WHERE work_id=? AND number=?', (digest, work_id, number))
    elif chosen.do == 'accept_risk':
        check = _security_ask(db, work)
        shown = json.loads(db.execute('SELECT ask_json FROM works WHERE id=?', (work_id,)).fetchone()[0])['check']
        _require(check and check == shown, 'question_stale', 'The security check changed')
        # The person's yes is newer than the verdict of that Run, not than a later Run.
        db.execute("UPDATE checks SET verdict='pass',source_json=json_array(json_extract(source_json,'$[0]'),1),at=? "
                   "WHERE name='security' AND run_id=?", (now, check[0]))
    elif chosen.do == 'more_minutes':
        fields = dict(minutes_limit=chosen.value)
    elif chosen.do == 'allow_access':
        fields = _rescope(db, work, now, actor.login, sorted({*work.needs, *chosen.value}))
    if chosen.do in ('retry', 'use_new_text', 'allow_access'):  # A fresh start; minutes never go back.
        fields.update(builds_used=0, mac_rounds=0)
    if not work.ask.subject.startswith('run:'):
        fields['go_ahead'] = chosen.do
    _move(db, work, to, why, now, ask_json=None, back_to=None, **fields)
    return chosen


def set_problem(db, work_id, *, version, key, text):
    """Forge is fixing this. Not a move."""
    work = _open(db, work_id, version)
    _require(key and text and '\n' not in text, 'invalid_problem', 'A problem needs a key and one plain sentence')
    if (work.problem_key, work.problem) != (key, text):
        _set(db, work_id, problem_key=key, problem=text)


def clear_problem(db, key, *, note=None, now=None):
    """The fault is fixed: every Work it held goes on -> their ids.

    `asks:<template>` and `repeats:<template>` hold a worker's own question. `note`
    answers it: a Decision by Forge that lets only that blocked Run go on, once.
    When a person already refused the access it asks for, the Decision says so.
    `undescribed-risk:<run>` lets the security check judge the same commit once more.
    It allows no access, scope or risk. `now` is the time of that Decision.
    """
    held = [row[0] for row in db.execute('SELECT id FROM works WHERE problem_key=?', (key,)).fetchall()]
    asked, _, name = key.partition(':')
    for work_id in held:
        work, run, words = get(db, work_id), None, note or 'Go on with your own judgment'
        if asked in ('asks', 'repeats'):
            run = db.execute('SELECT id,ending FROM runs WHERE work_id=? AND template=? AND scope_hash=? '
                             'ORDER BY ordinal DESC LIMIT 1', (work_id, name, work.scope_hash)).fetchone()
            runs = _runs_of(db, work_id)
            lacked = {bare(m.name) for r in runs if run and r.id == run['id'] and r.result for m in r.result.missing}
            if refused := sorted(lacked & refused_access(work, runs)):
                words = f'This access was refused: {", ".join(refused)}. The work must be done without it.' + (f' {note}' if note else '')
        elif asked == 'undescribed-risk':
            run = db.execute("SELECT id,ending FROM runs WHERE work_id=? AND id=? AND returns='security'", (work_id, name)).fetchone()
            words = note or 'Judge it again, and say in one plain sentence what the change does'
        if run and run['ending'] == ('done' if asked == 'undescribed-risk' else 'blocked'):
            _decide(db, work_id, uuid.uuid4().hex, t.Decision(
                'run:' + run['id'], 'do', work.problem, words, 'resume', FORGE,
                time.time() if now is None else now))
        # A long wait that is over repaired nothing, so the tries that were used stay used.
        fresh = {} if asked == 'wait' else dict(faults_used=0, swaps_used=0)
        _set(db, work_id, problem=None, problem_key=None, **fresh)
    return held


def observe_issue(db, repository_id, number, *, title, body, closed, now):
    """What GitHub shows now -> the unfinished Work's id, or None.

    Before approval the new text is simply the text; after it, a live Run gets a
    new fence and can only end as stopped. Drops the Work once all its issues are
    closed. A merge closes issues too: look at the pull request first.
    """
    row = db.execute('SELECT * FROM work_issues WHERE repository_id=? AND number=? AND active=1',
                     (repository_id, number)).fetchone()
    if row is None:
        return None
    work, digest = get(db, row['work_id']), text_hash(title, body)
    if (digest, bool(closed)) != (row['latest_hash'], bool(row['closed'])):
        db.execute('UPDATE work_issues SET latest_title=?,latest_body=?,latest_hash=?,closed=? WHERE work_id=? AND number=?',
                   (title, body, digest, int(closed), work.id, number))
        if work.approval or digest == row['text_hash']:
            _set(db, work.id)
        else:
            db.execute('UPDATE work_issues SET title=latest_title,body=latest_body,text_hash=latest_hash '
                       'WHERE work_id=? AND number=?', (work.id, number))
            _set(db, work.id, **_rescope(db, work, now))
        work = get(db, work.id)
        if changed_issues(work):
            db.execute("UPDATE runs SET stopping=1,fence=? WHERE work_id=? AND state!='ended' AND returns!='plan' "
                       'AND stopping=0', (uuid.uuid4().hex, work.id))
        elif work.ask and work.ask.issue_texts:
            _move(db, work, work.back_to, 'The issue shows the approved text again', now, ask_json=None, back_to=None)
            work = get(db, work.id)
    if not _foreign_merge(db, work.id) and not _merge_sent(db, work.id) and not db.execute(
            'SELECT 1 FROM work_issues WHERE work_id=? AND closed=0', (work.id,)).fetchone():
        _finish(db, work, 'dropped', 'All its issues were closed', now)
    return work.id


def observe_group(db, work_id, *, members, now):
    """Every issue below the parent issue now, open or closed -> True when the approval lapses.

    A person approved exactly the list they saw. With another list the Work goes back to
    planned until a person approves again; the old list coming back is not enough. A merge
    that may have happened is settled first.
    """
    work = get(db, work_id)
    if work.state == 'finished' or not work.approval or work.parent_number is None or _merge_sent(db, work_id) \
            or sorted(members) == list(work.members):
        return False
    db.execute("UPDATE runs SET stopping=1,fence=? WHERE work_id=? AND state!='ended' AND stopping=0", (uuid.uuid4().hex, work_id))
    if {issue.number for issue in work.issues} & set(members):  # An issue that was taken out is free again.
        db.execute('DELETE FROM work_issues WHERE work_id=? AND number NOT IN (SELECT value FROM json_each(?))', (work_id, _json(list(members))))
    _move(db, work, 'planned', LAPSED, now, ask_json=None, back_to=None, go_ahead=None, **_rescope(db, work, now))
    return True


def merged(db, work_id, *, pull_number, head_oid, merge_oid, actor, now):
    """A fresh read of GitHub shows this Work's pull request merged -> True.

    `actor` is GitHub's `merged_by`; having merged proves write access. A person
    may merge in any open state. A bot's merge counts only when Forge sent it, for this head;
    otherwise it is recorded and the Work gets a problem -> False. Forge's own merge
    effect is settled here: confirmed, or refused when another head was merged.
    """
    work = get(db, work_id)
    _require(work.state != 'finished', 'finished', 'This Work is finished')
    _require(pull_number and work.pull_number == pull_number and merge_oid and actor.login, 'not_merged',
             "This does not show the merge of this Work's pull request")
    sent = db.execute("SELECT * FROM effects WHERE work_id=? AND kind='merge' AND status IN ('sent','uncertain')",
                      (work_id,)).fetchone()
    ours = sent and json.loads(sent['payload_json'])['head_oid'] == head_oid
    late = db.execute("SELECT 1 FROM effects WHERE work_id=? AND kind='merge' AND proof_json ->> '$.state' = 'open' "
                      "AND payload_json ->> '$.head_oid' = ?", (work_id, head_oid)).fetchone()  # One we no longer waited for.
    if ours:
        db.execute("UPDATE effects SET status='confirmed',remote_id=?,updated_at=? WHERE id=?", (merge_oid, now, sent['id']))
    elif sent:
        retire_merge(db, sent['id'], pull_number=pull_number, head_oid=head_oid, state='closed', merged=True, now=now)
    if is_person(replace(actor, permission='write'), db):
        why = f'merged by {actor.login} on GitHub'
    elif ours or late:
        why = 'GitHub shows the merge'
    else:
        seen = _json(dict(pull_number=pull_number, head_oid=head_oid, merge_oid=merge_oid, login=actor.login))
        if _foreign_merge(db, work_id) != seen:
            _set(db, work_id, foreign_merge_json=seen)
            work = get(db, work_id)
        set_problem(db, work_id, version=work.version, key=FOREIGN_MERGE + work_id,
                    text='Another program merged this pull request without Forge.')
        return False
    _finish(db, work, 'merged', why, now, merge_oid=merge_oid)
    return True


def drop(db, work_id, *, version, why, now):
    """Finish without merging. Ends a live Run as stopped; its lease stays."""
    _finish(db, _open(db, work_id, version), 'dropped', why, now)


def _finish(db, work, outcome, why, now, **fields):
    _require(outcome == 'merged' or not _merge_sent(db, work.id), 'merge_sent', 'A merge may already have happened')
    run = _live_run(db, work.id)
    if run:
        end_run(db, run['id'], fence=run['fence'], ending='stopped', now=now,
                minutes=min(run['minutes_reserved'], max(0, now - run['started_at']) / 60))
    _move(db, work, 'finished', why, now, outcome=outcome, ask_json=None, back_to=None, problem=None, problem_key=None,
          github_tests=work.github_tests, **fields)


def reset(db, *, now):
    """Forge was reset: nothing that was approved, asked or intended goes on. The caller has settled whatever was sent."""
    for row in db.execute("SELECT id FROM works WHERE state!='finished'").fetchall():
        _finish(db, get(db, row[0]), 'dropped', 'Forge was reset.', now)
    # Nor does a label that Forge had not seen yet.
    db.execute('INSERT INTO ready_after SELECT id,? FROM repositories WHERE true '
               'ON CONFLICT(repository_id) DO UPDATE SET at=excluded.at', (now,))
    cancel_unsent(db, now=now)


def cancel_unsent(db, *, now):
    """What never left for GitHub never will."""
    db.execute("UPDATE effects SET status='refused',updated_at=? WHERE status='intended'", (now,))
    db.execute("UPDATE publication_intents SET status='superseded',version=version+1,updated_at=? "
               f"WHERE status='pending' AND NOT {_BEGUN}", (now,))


def unsettled(db):
    """Whether something may have reached GitHub and no answer is saved yet. A parent issue is looked for by the planner,
    also after a restart, so nothing waits for that."""
    return db.execute("SELECT 1 FROM effects WHERE status='sent' OR status='uncertain' AND kind!='issue' UNION ALL SELECT 1 FROM publication_intents "
                      f"WHERE status IN ('working','uncertain') OR status='pending' AND {_BEGUN} LIMIT 1").fetchone() is not None


def _merge_target(work):
    return {name: getattr(work, name) for name in ('repository_id', 'base_branch', 'branch', 'pull_number', 'head_oid', 'base_oid')}


def _merge_guard(db, work_id, payload):
    """`payload` may name less than the stored target, never anything else."""
    work = get(db, work_id)
    _require(may_merge(work, _checks_of(db, work_id)) and not _live_run(db, work_id) and not _merge_sent(db, work_id)
             and not _foreign_merge(db, work_id) and {'head_oid', 'base_oid'} <= set(payload)
             and payload.items() <= _merge_target(work).items(),
             'may_not_merge', 'The merge rule does not hold for this commit')


def claim_merge(db, effect_id, *, base_ref, now):
    """Right before the request leaves: the merge rule again, then count the attempt
    -> what to merge: repository_id, base_branch, branch, pull_number, head_oid and
    base_oid. `base_ref` is the branch the pull request targets on GitHub now."""
    row = db.execute("SELECT * FROM effects WHERE id=? AND kind='merge' AND status IN ('intended','refused') "
                     'AND uncertain_at IS NULL AND proof_json IS NULL',
                     (effect_id,)).fetchone()
    _require(row, 'merge_sent', 'This merge may already have been sent')
    target = json.loads(row['payload_json'])
    _merge_guard(db, row['work_id'], target)
    _require(base_ref == target['base_branch'], 'wrong_base', 'The pull request targets a branch that nobody approved')
    db.execute("UPDATE effects SET status='sent',attempts=attempts+1,updated_at=? WHERE id=?", (now, effect_id))
    return target


def retire_merge(db, effect_id, *, pull_number, head_oid, state, merged, now, read_at=None):
    """A fresh read of the pull request, after a merge that may have been sent -> True
    when it proves that this merge can no longer happen: closed without a merge,
    another head, or still open and not merged in a read that began (`read_at`) at
    least RETIRE_SECONDS after it was sent. The proof is kept and it is never sent
    again. False: only observe.
    """
    row = db.execute("SELECT * FROM effects WHERE id=? AND kind='merge' AND status IN ('sent','uncertain')",
                     (effect_id,)).fetchone()
    target = json.loads(row['payload_json']) if row else {}
    _require(row and target['pull_number'] == pull_number, 'not_this_merge', 'This is not the pull request of an open merge')
    never_came = state == 'open' and read_at is not None and read_at - row['updated_at'] >= RETIRE_SECONDS
    if not head_oid or head_oid == target['head_oid'] and (merged is not False or state != 'closed' and not never_came):
        return False
    proof = _json(dict(pull_number=pull_number, head_oid=head_oid, state=state, merged=merged, sent_at=row['updated_at'], read_at=read_at))
    db.execute("UPDATE effects SET status='refused',proof_json=?,updated_at=? WHERE id=?", (proof, now, effect_id))
    return True


def show_status(db, work_id, *, body, now):
    """The text the status comment should show -> its revision. The newest wins: it
    replaces one that was never sent; one that was sent stays open until `claim_status`.
    Its effect holds only the revision; the text and GitHub's id are in `comments`.
    """
    row = db.execute('SELECT body,revision FROM comments WHERE work_id=?', (work_id,)).fetchone()
    if row and row['body'] == body:
        return row['revision']
    revision = row['revision'] + 1 if row else 1
    db.execute('INSERT INTO comments(work_id,body,revision) VALUES(?,?,?) ON CONFLICT(work_id) DO UPDATE '
               'SET body=excluded.body,revision=excluded.revision', (work_id, body, revision))
    db.execute("UPDATE effects SET status='refused',updated_at=? WHERE work_id=? AND kind='comment' "
               "AND status='intended'", (now, work_id))
    _save_intent(db, work_id, f'status:{work_id}:{revision}', 'comment', _json({'revision': revision}), now)
    return revision


def _known_comment(db, work_id, remote_id):
    """The one status comment of this Work, by GitHub's id: kept, and never replaced."""
    _require(not db.execute('SELECT 1 FROM comments WHERE work_id=? AND remote_id!=?', (work_id, str(remote_id))).fetchone(),
             'other_comment', 'This Work already has another status comment')
    db.execute('UPDATE comments SET remote_id=? WHERE work_id=?', (str(remote_id), work_id))


def claim_status(db, work_id, *, found, now):
    """Right before the newest text leaves -> (revision, body, comment id), or None
    when GitHub already shows it. `found` is the id of the comment with this Work's
    marker in a listing read just now, or None when it shows none. Edit the comment
    with the returned id; create one only when that is None.
    """
    if found is not None:
        _known_comment(db, work_id, found)
    row = db.execute('SELECT * FROM comments WHERE work_id=? AND shown<revision', (work_id,)).fetchone()
    if row is None:
        return None
    key = f"status:{work_id}:{row['revision']}"
    db.execute("UPDATE effects SET status='refused',updated_at=? WHERE work_id=? AND kind='comment' AND key!=? "
               "AND status IN ('sent','uncertain')", (now, work_id, key))
    db.execute("UPDATE effects SET status='sent',attempts=attempts+1,updated_at=? WHERE key=?", (now, key))
    return row['revision'], row['body'], row['remote_id']


def status_shown(db, work_id, *, revision, remote_id, now):
    """GitHub shows this revision, in the comment with this id."""
    _known_comment(db, work_id, remote_id)
    db.execute('UPDATE comments SET shown=MAX(shown,?) WHERE work_id=?', (revision, work_id))
    db.execute("UPDATE effects SET status='confirmed',remote_id=?,updated_at=? WHERE key=? AND status IN ('sent','uncertain')",
               (str(remote_id), now, f'status:{work_id}:{revision}'))


def intend(db, work_id, *, key, kind, payload, now):
    """Save the intent of one GitHub effect, once per key -> effect id.

    The same key with another payload is refused. A merge needs `may_merge`, and
    `head_oid` and `base_oid` of the Work in its payload; the Work's whole stored
    target is saved. The status comment has `show_status`.
    kind: commit, push, pull, check, merge, issue or label.
    """
    _require(kind != 'comment', 'invalid_effect', 'The status comment is saved with show_status')
    text = _json(payload)
    if kind == 'merge':
        text = _json({**_merge_target(get(db, work_id)), **payload})
        # One that was never sent and no longer fits makes room for this one.
        db.execute("UPDATE effects SET status='refused',updated_at=? WHERE work_id=? AND kind='merge' AND status='intended' "
                   'AND key!=?', (now, work_id, key))
    prior = db.execute('SELECT * FROM effects WHERE key=?', (key,)).fetchone()
    if prior:
        _require((prior['work_id'], prior['kind'], prior['payload_json']) == (work_id, kind, text),
                 'effect_changed', 'This effect was already intended differently')
    if kind == 'merge' and (prior is None or prior['status'] in ('intended', 'refused')):
        _merge_guard(db, work_id, payload)
    if prior:
        return prior['id']
    return _save_intent(db, work_id, key, kind, text, now)


def _save_intent(db, work_id, key, kind, text, now):
    effect_id = str(uuid.uuid4())
    db.execute('INSERT INTO effects(id,work_id,key,kind,payload_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',
               (effect_id, work_id, key, kind, text, now, now))
    return effect_id
