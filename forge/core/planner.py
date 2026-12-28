"""From open issues to planned Works, and one parent issue on GitHub for each group.

A planner only suggests: which issues go together, a goal, "done when", a risk and
needs. It gets only issues that are in no Work and below no other issue. Forge
creates a group's parent once and links its issues; from then on GitHub says what
the group is. `db` is the connection of `with store.write() as db:`, `now` Unix seconds.
"""
from collections import namedtuple
from dataclasses import dataclass
import json

from ..store.canonical import _json
from . import work as works

QUIET_SECONDS = 10 * 60      # Nothing changed for this long: a burst of issues becomes one run.
DAY_SECONDS = 24 * 60 * 60
MINUTES_A_DAY = 60           # Of planner work, for one repository.
MAX_ISSUES = 8               # In one Work.
MAX_LOOKS = 2                # Planner runs that get an issue. After that it is a Work of one.
SETTLED_SECONDS = 60         # GitHub's lists may be this far behind what Forge just did.
UNSURE_SECONDS = 30 * 60     # How long a parent issue may stay unseen after it was asked for.
DONE_WHEN = '**Done when**'
PLAN_AGAIN = 'The visibility of the repository changed'

Group = namedtuple('Group', 'number attempts at settled')


@dataclass(frozen=True)
class Open:
    """One open issue as GitHub shows it. Pull requests are left out."""
    number: int
    title: str
    body: str
    changed_at: float
    labels: tuple = ()
    parent: int | None = None  # The issue it is below.
    has_below: bool = False
    by_forge: bool = False     # Its author is Forge's own App.


def marker(work_id, above=''):
    """Ends a parent's text. It tells whether what stands above "Done when" is still as Forge wrote it."""
    return f'<!-- forge-group {work_id} {works.text_hash("", " ".join(above.split()))[:16]} -->'


def _texts(issues):
    return tuple((i.number, works.text_hash(i.title, i.body)) for i in issues)


def _visibility(public):
    return (0, 'public' if public else 'private')


def saw(issues, public):
    """What `start_run` saves for a planner that gets these issues: the repository's visibility, then each text."""
    return (_visibility(public), *_texts(issues))


def _loose(work):
    """Nobody ever approved it. One whose approval lapsed has a branch, and waits for a person."""
    return work.state == 'planned' and work.approval is None and not work.lapsed


def _open_works(db, repository_id):
    return [w for w in works.snapshot(db).works if w.repository_id == repository_id and w.state != 'finished']


def plannable(db, repository_id, issues, hold=('hold',)):
    """The issues that wait for a plan. One that was in a Work before counts only with a new text."""
    held = {i.number for w in _open_works(db, repository_id) for i in w.issues}
    before = {tuple(row) for row in db.execute(
        'SELECT i.number,i.latest_hash FROM work_issues i JOIN works w ON w.id=i.work_id WHERE i.repository_id=? AND w.moved_why!=?',
        (repository_id, PLAN_AGAIN))}
    ours = {g.number for g in _groups(db, repository_id).values()}
    return tuple(sorted((i for i in issues if i.parent is None and not i.has_below and i.number not in held | ours
                         and not set(hold) & set(i.labels) and _texts([i])[0] not in before), key=lambda i: i.number))


def due(waiting, runs, *, now, minutes, minutes_a_day=MINUTES_A_DAY):
    """Whether a planner starts now with these `plannable` issues. Pure.

    `runs` are the `work.planner_runs` of the last day, `minutes` is what one may take.
    """
    recent = [run for run in runs if run.started_at > now - DAY_SECONDS]
    return bool(waiting and all(run.state == 'ended' for run in runs)
                and sum(run.minutes for run in recent) + minutes <= minutes_a_day
                and now - max([i.changed_at for i in waiting] + [run.ended_at for run in recent]) >= QUIET_SECONDS)


# From issues to planned Works.

def _single(db, repository_id, issue, base_branch, now):
    return works.propose(db, repository_id=repository_id, issues=[(issue.number, issue.title, issue.body)], goal=issue.title,
                         done_when=(), risk='normal', needs=(), base_branch=base_branch, now=now)


def _refill(db, work, issues, base_branch, now, **fields):
    """An unapproved Work follows GitHub: these issues with the text they have now. Without any it is over."""
    texts = [(i.number, i.title, i.body) for i in sorted(issues, key=lambda i: i.number)]
    fields = dict(goal=work.goal, done_when=work.done_when) | fields
    if not texts:
        works.drop(db, work.id, version=works.get(db, work.id).version, why='Its group is no longer on GitHub', now=now)
    elif (texts, *fields.values()) != ([(i.number, i.title, i.body) for i in work.issues], work.goal, work.done_when):
        works.propose(db, repository_id=work.repository_id, issues=texts, risk=work.risk, needs=work.needs,
                      base_branch=base_branch, now=now, work_id=work.id, **fields)


def alone(db, repository_id, number, *, issues, base_branch, now):
    """The Work of one that a `ready` label on this open issue approves, with its text as it is now -> its id."""
    shown = {i.number: i for i in issues}
    held = next((w for w in _open_works(db, repository_id) if _loose(w) and number in {i.number for i in w.issues}), None)
    grouped = held and (len(held.issues) > 1 or held.id in _groups(db, repository_id))
    if held:
        _refill(db, held, [shown[i.number] for i in held.issues if i.number in shown and not (grouped and i.number == number)],
                base_branch, now)
    return held.id if held and not grouped else _single(db, repository_id, shown[number], base_branch, now)


def apply(db, repository_id, run, waiting, *, public, base_branch, now):
    """Make planned Works of a plan -> their ids.

    A plan with an issue the planner was not given, an issue twice or a Work that is too
    big makes nothing, and so does one from before the visibility changed. A Work with an issue that changed or went away since is left out.
    """
    plan, free = run.result.works, {i.number: i for i in waiting if _texts([i])[0] in run.saw}
    numbers = [number for item in plan for number in item['issues']]
    if (_visibility(public) not in run.saw or len(set(numbers)) != len(numbers) or not set(numbers) <= {number for number, _ in run.saw}
            or not all(1 <= len(item['issues']) <= MAX_ISSUES for item in plan)):
        return ()
    return tuple(works.propose(
        db, repository_id=repository_id, issues=[(n, free[n].title, free[n].body) for n in item['issues']], goal=item['goal'],
        done_when=item['done_when'], risk=item['risk'], needs=item['needs'], base_branch=base_branch, now=now)
        for item in plan if set(item['issues']) <= set(free))


# Groups on GitHub.

def _groups(db, repository_id):
    """Work id -> Group, for each parent issue that Forge asked for. `settled` is the time of its last link."""
    return {row['work_id']: Group(row['remote_id'] and int(row['remote_id']), row['attempts'], row['updated_at'], row['settled'])
            for row in db.execute(
                "SELECT e.*,(SELECT CASE WHEN SUM(l.status NOT IN ('confirmed','refused')) THEN NULL ELSE MAX(l.updated_at) END "
                "FROM effects l WHERE l.work_id=e.work_id AND l.kind='issue') AS settled FROM effects e JOIN works w ON w.id=e.work_id "
                "WHERE w.repository_id=? AND e.key='group:' || w.id", (repository_id,))}


def created(db, work_id, number, *, now):
    """GitHub shows the parent issue that Forge created for this Work."""
    db.execute("UPDATE effects SET status='confirmed',remote_id=?,updated_at=? WHERE key=? AND status IN ('sent','uncertain')",
               (str(number), now, 'group:' + work_id))
    works.clear_problem(db, 'group:' + work_id)


def _observe_created(db, repository_id, issues, now):
    """A creation without a clear answer is only looked for, never sent again."""
    for key, group in _groups(db, repository_id).items():
        if group.number or not group.attempts:
            continue
        found = next((i for i in issues if i.by_forge and f'<!-- forge-group {key} ' in i.body), None)
        work = works.get(db, key)
        if found:
            created(db, key, found.number, now=now)
        elif work.state != 'finished' and not work.problem and now - group.at >= UNSURE_SECONDS:
            works.set_problem(db, key, version=work.version, key='group:' + key, text='The group could not be created on GitHub.')


def _follow(db, repository_id, issues, read_at, base_branch, now):
    """Until a person approves it, a planned Work is what GitHub shows: its group, or its one issue."""
    shown, left, groups = {i.number: i for i in issues}, [], _groups(db, repository_id)
    for work_id in [w.id for w in _open_works(db, repository_id) if _loose(w)]:
        work, group = works.get(db, work_id), groups.get(work_id)
        if not _loose(work):
            continue  # Its issues just moved to another group.
        if group is None or not group.number or group.settled is None or group.settled > read_at - SETTLED_SECONDS:
            _refill(db, work, [shown.get(i.number, i) for i in work.issues], base_branch, now)
            continue
        parent = shown.get(group.number)
        taken = {i.number for w in _open_works(db, repository_id) if not _loose(w) for i in w.issues}
        members = [i for i in issues if parent and i.parent == parent.number and i.number not in taken]
        left += {i.number for i in work.issues} - {i.number for i in members}
        _refill(db, work, members, base_branch, now,
                **(dict(goal=parent.title, done_when=_done_when(parent.body)) if parent else {}))
    held = {i.number for w in _open_works(db, repository_id) for i in w.issues}
    for number in left:
        if number in shown and number not in held and shown[number].parent not in shown:
            _single(db, repository_id, shown[number], base_branch, now)


def _short(text, width=200):
    text = ' '.join(str(text).split())
    return text if len(text) <= width else text[:width - 1] + '…'


def _line(text, width=200):
    """Text from an issue or a planner may not notify anyone, or pass for a marker or a part of the page."""
    return _short(text, width).replace('@', '@\u200b').replace('<', '&lt;')


def _done_when(body):
    """What a parent issue lists under "Done when" now. All of its text when a person changed more than that list."""
    text, mark, after = body.partition('<!-- forge-group ')
    above, _, below = text.partition(DONE_WHEN)
    lines = [line.strip() for line in below.splitlines() if line.strip()]
    if (mark + after).strip() != marker(after.split(' ')[0], above) or not all(line.startswith('- ') for line in lines):
        lines = ['  ' + (text + after.partition('-->')[2]).strip()]
    return tuple(line[2:].replace('@\u200b', '@').replace('&lt;', '<') for line in lines if line.strip())


def _parent_text(work):
    """All that a person approves. A planner knows only this repository's issues and code, so every reader may see it."""
    above = '\n'.join(['These requests are one piece of work.', '', *(f'- #{i.number} {_line(i.title)}' for i in work.issues), '',
                       f'Risk: {work.risk}. Needs: {", ".join(map(_line, work.needs)) or "nothing special"}.', ''])
    below = [DONE_WHEN, *(f'- {_line(text, 500)}' for text in work.done_when), ''] if work.done_when else []
    return dict(title=_short(work.goal), body='\n'.join([above, *below, marker(work.id, above)]))


def claim(db, effect_id, *, public, now):
    """Right before a group effect is sent, with the visibility GitHub shows now -> what to do, or None.

    {'do': 'create', title, body}, {'do': 'link', parent, issue} or {'do': 'close', parent}.
    A creation is claimed once; the others may be sent again. When the visibility changed
    since the plan, the plan is thrown away and its issues wait for a planner again.
    """
    row = db.execute("SELECT * FROM effects WHERE id=? AND kind='issue' AND status IN ('intended','sent','uncertain')", (effect_id,)).fetchone()
    if row is None:
        return None
    work, wanted = works.get(db, row['work_id']), json.loads(row['payload_json'])
    if wanted['do'] == 'create':
        if row['status'] != 'intended':
            return None
        stale = not _loose(work) or len(work.issues) < 2 or wanted.pop('public') != public
        if stale:
            db.execute("UPDATE effects SET status='refused',updated_at=? WHERE work_id=? AND kind='issue' AND status='intended'", (now, work.id))
            if _loose(work) and len(work.issues) > 1:
                works.drop(db, work.id, version=work.version, why=PLAN_AGAIN, now=now)
            return None
        wanted.update(_parent_text(work))
    else:
        wanted['parent'] = _groups(db, work.repository_id)[work.id].number
        stale = wanted['do'] == 'link' and wanted['issue'] not in {i.number for i in work.issues}
        if not stale and not wanted['parent']:
            return None  # Its parent comes first.
    db.execute('UPDATE effects SET status=?,attempts=attempts+?,updated_at=? WHERE id=?',
               ('refused' if stale else 'sent', int(not stale), now, effect_id))
    return None if stale else wanted


def _intend(db, repository_id, public, now):
    """One parent and one link for each issue of a new group. The parent is closed when the Work is finished."""
    groups = _groups(db, repository_id)
    for work in works.snapshot(db).works:
        if work.repository_id != repository_id:
            continue
        key, wanted = 'group:' + work.id, {}
        if work.state == 'finished' and work.id in groups and groups[work.id].number:
            wanted = {key + ':close': dict(do='close')}
        elif _loose(work) and len(work.issues) > 1 and work.id not in groups:
            wanted = {key: dict(do='create', public=public), **{f'{key}:{i.number}': dict(do='link', issue=i.number) for i in work.issues}}
        for name, payload in wanted.items():
            works.intend(db, work.id, key=name, kind='issue', payload=payload, now=now)


def refresh(db, repository_id, *, issues, read_at, public, base_branch, now, hold=('hold',)):
    """Bring the planned Works of one repository in step -> the issues that wait for a planner. Safe to repeat.

    `issues` is every open issue (Open), complete, from a listing that began at `read_at`.
    `public`: whether anyone can read the repository, also when that is not known.
    """
    _observe_created(db, repository_id, issues, now)
    _follow(db, repository_id, issues, read_at, base_branch, now)
    last = next(iter(works.planner_runs(db, repository_id, now)), None)
    if last and last.ending == 'done' and db.execute(  # Once: what became of it since is for people to say.
            "INSERT OR IGNORE INTO configuration VALUES('planner_applied',?,1,1,'{}',NULL,?)", (last.id, now)).rowcount:
        apply(db, repository_id, last, plannable(db, repository_id, issues, hold), public=public, base_branch=base_branch, now=now)
    # Seen often enough, or taken out of a group by a person: not grouped again.
    looked = {row[0] for row in db.execute(
        "SELECT e.value ->> '$[0]' AS number FROM runs r,json_each(r.saw_json) e WHERE r.work_id IS NULL AND r.repository_id=? "
        "AND r.state='ended' AND r.saw_json ->> '$[0][1]'=? GROUP BY number HAVING COUNT(*)>=? "
        "UNION SELECT e.payload_json ->> '$.issue' FROM effects e JOIN works w ON w.id=e.work_id WHERE w.repository_id=? "
        "AND e.key GLOB 'group:*' AND e.status='confirmed'", (repository_id, _visibility(public)[1], MAX_LOOKS, repository_id))}
    for issue in plannable(db, repository_id, issues, hold):
        if issue.number in looked:
            _single(db, repository_id, issue, base_branch, now)
    _intend(db, repository_id, public, now)
    return plannable(db, repository_id, issues, hold)
