"""From open issues to planned Works, and to the groups that GitHub shows.

A planner only suggests. The one thing it can influence is the form it returns:
which issues go together, a goal, "done when", a risk and needs. Code decides which
issues it may touch, a person approves, and without a planner a `ready` label still
starts work. `db` is the connection of `with store.write() as db:`, `now` Unix seconds.
"""
from dataclasses import dataclass
import json
import logging

from ..store.canonical import _json
from . import work as works
from .types import MAX_FAULT_RETRIES

LOG = logging.getLogger(__name__)
QUIET_SECONDS = 10 * 60      # Nothing changed for this long: a burst of issues becomes one run.
DAY_SECONDS = 24 * 60 * 60
MINUTES_A_DAY = 60           # Of planner work, for one repository.
MAX_ISSUES = 8               # In one Work.
SETTLED_SECONDS = 60         # GitHub's lists may be this far behind what Forge just did.


@dataclass(frozen=True)
class Open:
    """One open issue as GitHub shows it. Pull requests are left out."""
    number: int
    title: str
    body: str
    changed_at: float
    labels: tuple = ()
    parent: int | None = None  # The issue it is below.
    has_below: bool = False    # It is itself a group.

    @property
    def text(self):
        return self.number, works.text_hash(self.title, self.body)


def marker(work_id):
    return f'<!-- forge-group {work_id} -->'


# When to plan. Pure.

def _loose(work):
    """Nobody approved it, so it may still be planned another way."""
    return work.state == 'planned' and work.approval is None


def plannable(issues, all_works, parents, hold=('hold',)):
    """The issues a planner may group: open, not on hold, not in a Work that a person
    approved, not a group, and not in a group that a person made."""
    taken = {i.number for w in all_works if w.state != 'finished' and not _loose(w) for i in w.issues}
    ours = [marker(w.id) for w in all_works]
    return tuple(sorted((i for i in issues if i.number not in taken and not set(hold) & set(i.labels)
                         and i.number not in parents and not i.has_below and not any(mark in i.body for mark in ours)
                         and (i.parent is None or i.parent in parents)), key=lambda i: i.number))


def due(issues, all_works, runs, parents, *, now, minutes, hold=('hold',), minutes_a_day=MINUTES_A_DAY):
    """The issues to give to a planner now, or () -> tuple of Open.

    `all_works` are the Works of this repository, `runs` its `work.planner_runs` of the
    last day, `parents` comes from `parents`, `minutes` is what one planner may take.
    """
    if any(run.state != 'ended' for run in runs):
        return ()
    if sum(run.minutes for run in runs if run.started_at > now - DAY_SECONDS) + minutes > minutes_a_day:
        return ()
    given = plannable(issues, all_works, parents, hold)
    planned = {i.number for w in all_works if w.state != 'finished' for i in w.issues}
    last = runs[0] if runs else None
    new = [i for i in given if i.number not in planned and (last is None or i.text not in last.saw)]
    since = max((i.changed_at for i in new), default=0)
    if not new:
        same = [run for run in runs if run.saw == last.saw] if last else []
        if not last or not given or not (last.fault or last.ending == 'stopped') or len(same) > MAX_FAULT_RETRIES:
            return ()
        since = last.ended_at  # That run broke: it says nothing about these issues.
    return given if now - since >= QUIET_SECONDS else ()


def saw(issues):
    """What `start_run` saves for a planner that gets these issues."""
    return tuple(i.text for i in issues)


# From a plan to planned Works.

def _kept(db, domain, subject):
    row = db.execute('SELECT settings_json FROM configuration WHERE domain=? AND subject=? AND active=1', (domain, subject)).fetchone()
    return json.loads(row[0]) if row else None


def _keep(db, domain, subject, value, now):
    db.execute('INSERT INTO configuration(domain,subject,revision,active,settings_json,created_at) VALUES(?,?,1,1,?,?) '
               'ON CONFLICT(domain,subject,revision) DO UPDATE SET settings_json=excluded.settings_json', (domain, subject, _json(value), now))


def _works(db, repository_id):
    return [w for w in works.snapshot(db).works if w.repository_id == repository_id]


def _propose(db, repository_id, texts, base_branch, now, like=None):
    """A Work of these issues. `like` is the Work they come from; one issue alone needs only its title."""
    fields = dict(goal=texts[0][1], done_when=(), risk='normal', needs=())
    if like and len(texts) > 1:
        fields = dict(goal=like.goal, done_when=like.done_when, risk=like.risk, needs=like.needs)
    return works.propose(db, repository_id=repository_id, issues=texts, base_branch=base_branch, now=now, **fields)


def _texts(work, leave=()):
    return [(i.number, i.title, i.body) for i in work.issues if i.number not in leave]


def alone(db, repository_id, issue, *, base_branch, now):
    """The Work of one that a `ready` label on this issue (number, title, body) approves -> its id.

    It needs no planner. What it was grouped with stays together in its own Work.
    """
    held = next((w for w in _works(db, repository_id) if _loose(w) and issue[0] in {i.number for i in w.issues}), None)
    if held and len(held.issues) == 1:
        return held.id
    if held:
        _propose(db, repository_id, _texts(held, {issue[0]}), base_branch, now, like=held)
    return _propose(db, repository_id, [tuple(issue)], base_branch, now)


def _fault(plan, given):
    """Why this plan cannot be used at all, or None. `given` are the issues the planner got."""
    numbers = [number for item in plan for number in item['issues']]
    if len(set(numbers)) != len(numbers):
        return 'an issue is in it twice'
    if not set(numbers) <= given:
        return 'it names an issue that the planner was not given'
    if any(not 1 <= len(item['issues']) <= MAX_ISSUES for item in plan):
        return 'a Work has no issue or too many'
    return None


def apply(db, repository_id, result, *, saw, issues, base_branch, now, hold=('hold',)):
    """Make planned Works from a plan -> their ids, or None when the plan is refused and nothing changed.

    `saw` is what the planner was given, `issues` every open issue now. A Work of the
    plan is left out when one of its issues was closed, edited, put on hold or approved
    since, or when a person took these issues apart. What is left out stays as it is.
    """
    fault = _fault(result.works, {number for number, _ in saw})
    if fault:
        LOG.warning('The plan for repository %s is refused: %s', repository_id, fault)
        return None
    before = _works(db, repository_id)
    free = {i.number: i for i in plannable(issues, before, parents(db, repository_id), hold) if i.text in set(map(tuple, saw))}
    apart = _kept(db, 'planner_apart', str(repository_id)) or []
    made = []
    for item in result.works:
        numbers = set(item['issues'])
        if not numbers <= set(free) or any(one in numbers and numbers & set(others) for one, others in apart):
            continue
        made.append(works.propose(
            db, repository_id=repository_id, issues=[(n, free[n].title, free[n].body) for n in sorted(numbers)], goal=item['goal'],
            done_when=item['done_when'], risk=item['risk'], needs=item['needs'], base_branch=base_branch, now=now))
    # Whatever was in a Work before still is in one.
    held = {i.number for w in _works(db, repository_id) if w.state != 'finished' for i in w.issues}
    for old in filter(_loose, before):
        rest = _texts(old, held)
        if rest:
            _propose(db, repository_id, rest, base_branch, now, like=old)
    return tuple(made)


# Groups on GitHub. Each row in `effects` says what one thing should be; the newest wins.

def _rows(db, work_id, subject):
    """What was wanted of the parent issue, or of one issue below it, oldest first."""
    return db.execute("SELECT * FROM effects WHERE work_id=? AND kind='issue' AND json_extract(payload_json,'$.subject')=? "
                      'ORDER BY rowid', (work_id, subject)).fetchall()


def _want(db, work_id, subject, wanted, now):
    rows = _rows(db, work_id, subject)
    payload = dict(subject=subject, marker=marker(work_id), **wanted)
    if rows and json.loads(rows[-1]['payload_json']) == payload:
        return
    db.execute("UPDATE effects SET status='refused',updated_at=? WHERE id IN (SELECT value FROM json_each(?)) AND status='intended'",
               (now, _json([row['id'] for row in rows])))
    works.intend(db, work_id, key=f'group:{work_id}:{subject}:{len(rows) + 1}', kind='issue', payload=payload, now=now)


def parents(db, repository_id):
    """Forge's own parent issues in this repository -> {number: Work id}."""
    return {int(row[0]): row[1] for row in db.execute(
        "SELECT e.remote_id,e.work_id FROM effects e JOIN works w ON w.id=e.work_id WHERE e.kind='issue' AND w.repository_id=? "
        "AND e.remote_id IS NOT NULL AND json_extract(e.payload_json,'$.subject')='parent'", (repository_id,))}


def _line(text, width=200):
    """Text from an issue or a planner may not notify anyone, or pass for a marker or a part of the page."""
    text = ' '.join(str(text).split())
    text = text if len(text) <= width else text[:width - 1] + '…'
    return text.replace('@', '@\u200b').replace('<', '&lt;')


def parent_text(work, *, public):
    """(title, body) of the parent issue. In a public repository it says only what the issues already say."""
    issues = [f'- #{i.number} {_line(i.title)}' for i in work.issues]
    if public:
        first, second = (_line(i.title, 80) for i in work.issues[:2])
        rest = len(work.issues) - 2
        title = f'{first}, {second} and {rest} more' if rest else f'{first} and {second}'
        lines = ['These requests are planned as one piece of work:', '', *issues]
    else:
        title = _line(work.goal)
        lines = [_line(work.goal, 1000), '', '**Requests**', *issues, '', '**Done when**',
                 *(f'- {_line(text, 500)}' for text in work.done_when), '', f'Risk: {work.risk}',
                 'Needs: ' + (', '.join(map(_line, work.needs)) or 'nothing special')]
    return title, '\n'.join([*lines, '', 'Approving this issue approves everything listed here.', '', marker(work.id)])


def show_groups(db, repository_id, *, public, now):
    """Save what GitHub should show for every planned group that nobody approved yet. Safe to repeat."""
    for work in _works(db, repository_id):
        rows = _rows(db, work.id, 'parent')
        if work.state == 'finished' or _loose(work) and len(work.issues) == 1:
            if rows:
                _want(db, work.id, 'parent', dict(state='closed'), now)
        elif _loose(work):
            title, body = parent_text(work, public=public)
            _want(db, work.id, 'parent', dict(state='open', title=title, body=body), now)
        else:
            continue
        if work.state == 'finished':
            continue
        members = {i.number for i in work.issues} if len(work.issues) > 1 else set()
        known = {json.loads(row[0])['subject'] for row in db.execute(
            "SELECT payload_json FROM effects WHERE work_id=? AND kind='issue'", (work.id,))} - {'parent'}
        for number in sorted(members | known):
            _want(db, work.id, number, dict(state='below' if number in members else 'out'), now)


def claim(db, effect_id, *, now):
    """Right before a group effect is sent: count the attempt -> what to do, or None when it is not wanted now.

    `number` is the parent issue. When it is None, look for `marker` in a fresh
    listing first, and create the issue only when that shows none.
    """
    row = db.execute("SELECT * FROM effects WHERE id=? AND kind='issue' AND status IN ('intended','sent','uncertain')", (effect_id,)).fetchone()
    if row is None:
        return None
    work, payload = works.get(db, row['work_id']), json.loads(row['payload_json'])
    rows = _rows(db, work.id, payload['subject'])
    if rows[-1]['id'] != effect_id or not (_loose(work) or payload['state'] == 'closed'):
        # Something newer replaces it, or a person approved exactly what is there.
        db.execute("UPDATE effects SET status='refused',updated_at=? WHERE id=?", (now, effect_id))
        return None
    number = next((n for n, key in parents(db, work.repository_id).items() if key == work.id), None)
    if number is None and payload['subject'] != 'parent':
        return None  # Its parent comes first.
    db.execute("UPDATE effects SET status='sent',attempts=attempts+1,updated_at=? WHERE id=?", (now, effect_id))
    return dict(payload, number=number)


def _settled(rows, state, before):
    """GitHub has shown this for long enough that a listing read since must show it too."""
    return bool(rows and rows[-1]['status'] == 'confirmed' and rows[-1]['updated_at'] < before
                and json.loads(rows[-1]['payload_json'])['state'] == state)


def respect(db, repository_id, *, issues, read_at, base_branch, now):
    """A person who takes a group apart on GitHub wins. Each issue taken out becomes a Work of
    one, and is never planned again with those it was taken from. Closing the parent takes out all.
    """
    shown, numbers = {i.number: i for i in issues}, {key: n for n, key in parents(db, repository_id).items()}
    before = read_at - SETTLED_SECONDS
    for work in _works(db, repository_id):
        if not _loose(work) or len(work.issues) < 2 or not _settled(_rows(db, work.id, 'parent'), 'open', before):
            continue
        parent, members = numbers[work.id], [i.number for i in work.issues]
        out = members if parent not in shown else [
            n for n in members if n in shown and shown[n].parent != parent and _settled(_rows(db, work.id, n), 'below', before)]
        if not out:
            continue
        apart = _kept(db, 'planner_apart', str(repository_id)) or []
        _keep(db, 'planner_apart', str(repository_id), apart + [[n, [m for m in members if m != n]] for n in out], now)
        rest = _texts(work, out)
        if rest:
            _propose(db, repository_id, rest, base_branch, now, like=work)
        for text in _texts(work, rest and [n for n, _, _ in rest]):
            _propose(db, repository_id, [text], base_branch, now)


def refresh(db, repository_id, *, issues, read_at, base_branch, public, now, hold=('hold',)):
    """All of the above for one repository, after every look at GitHub. Safe to repeat.

    `issues` is every open issue (Open), complete, from a listing that began at `read_at`.
    """
    respect(db, repository_id, issues=issues, read_at=read_at, base_branch=base_branch, now=now)
    last = next(iter(works.planner_runs(db, repository_id, now)), None)
    if last and last.ending == 'done' and _kept(db, 'planner_applied', str(repository_id)) != last.id:
        apply(db, repository_id, last.result, saw=last.saw, issues=issues, base_branch=base_branch, now=now, hold=hold)
        _keep(db, 'planner_applied', str(repository_id), last.id, now)  # Once, also when it was refused.
    show_groups(db, repository_id, public=public, now=now)
