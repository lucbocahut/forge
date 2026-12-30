"""Where the time of one job went, from its issue to its merge. It only reads.

Every moment counts once. At each moment the first of these that holds is the reason: Forge or the project was off; an agent worked on the job; it waited for the person;
the manager had it; GitHub had it; the engine's own reason why its turn did not start; other jobs of the same issue were going on; or nobody knows.
The parts add up to the whole. Times are the engine's own, which stands still while the program is off, so that has a line of its own and is added.
"""
import json

UNKNOWN = 'nobody knows'
WORDS = {
    'at work': 'its agents were busy', 'no room': 'no memory was free', 'room kept': 'memory was kept for another job', 'in use': '{thing} was in use', 'used up': '{model} was at its limit',
    'signed out': '{model} was signed out', 'disk full': 'the disk was full', 'little power': 'little power: one heavy job at a time', 'very little power': 'the battery was nearly empty',
    'their build': 'somebody else built an app on the Mac', 'machine off': '{machine} was off', 'too large': 'no machine was large enough', 'not connected': '{model} was not connected',
    'not offered': 'no machine had what it needs', 'nobody': 'no agent could do it', 'day used up': 'the minutes of the day were used up',
    'made ready': 'its iPhone was made ready',
    'earlier job': 'waited for an earlier job', 'in line': 'waited in line to be merged', 'mac builds': 'the Mac built it, or it was in line there', 'computer held back': 'the computer was held back',
    'main is tested': 'the main branch was tested alone', 'main is broken': 'the main branch was broken', 'strange branch': 'somebody else changed its branch',
    'forge off': 'Forge was switched off', 'project off': 'the project was switched off', 'program off': 'the program did not run, or the clock was moved'}
CHECKS = {'test': 'the tests ran', 'mac': 'the result of the Mac was read', 'simulator': 'the iPhone tester worked'}


class Names(dict):
    def __missing__(self, key):
        return 'something'


def words(code, data='{}'):
    return WORDS.get(code, code).format_map(Names({k: str(v).capitalize() for k, v in json.loads(data).items()}))


def account(db, work):
    """{'from', 'to', 'over', 'minutes', 'parts': [(what, minutes)]}, the largest part first and what nobody knows last; None if there is no such job."""
    w = db.row('SELECT * FROM work WHERE id = ?', work)
    if not w:
        return None
    now, over, spans = db.setting('time', 0.0), w['merged'] is not None or w['dropped'] is not None, []
    numbers = [r[0] for r in db.all('SELECT number FROM work_issue WHERE work = ?', work)]
    marks = ','.join(map(str, numbers)) or 'NULL'
    begins = min([w['made_at']] + [r[0] for r in db.all(f"SELECT min(at) FROM event WHERE project = ? AND number IN ({marks}) AND kind = 'issue'", w['project']) if r[0] is not None])

    def add(rank, what, rows):
        spans.extend((rank, what, a, now if b is None else b) for a, b in rows)
    mine = db.all('SELECT * FROM session WHERE work = ? ORDER BY id', work)
    for s in mine:
        what = 'a builder worked' if s['task'] == 'build' else CHECKS.get(s['about'], 'an inspector worked')
        add(1, what, [(s['started_at'], s['ended_at'])])
    asked = db.all(f"""SELECT asked_at, ended_at FROM question WHERE id IN (SELECT question FROM question_work WHERE work = ?) OR project = ? AND json_extract(data, '$.number') IN ({marks})""", work, w['project'])
    add(2, 'it waited for your answer', asked)
    events = db.all(f'SELECT at, handled_at, session, work FROM event WHERE work = ? OR project = ? AND number IN ({marks})', work, w['project'])
    for s in {e['session'] for e in events if e['session']}:
        add(3, 'the manager worked', db.all('SELECT started_at, ended_at FROM session WHERE id = ?', s))
    effects = db.all("SELECT made_at, ended_at, kind, state FROM effect WHERE work = ? AND kind IN ('publish', 'update', 'again', 'merge')", work)
    add(4, 'GitHub took it', [(e['made_at'], e['ended_at']) for e in effects])
    waits = db.all('SELECT * FROM waited WHERE work = ?', work)
    for r in waits:
        add(5, words(r['code'], r['data']), [(r['since'], r['until'])])
    last = max([begins] + [t for t in [r['ended_at'] for r in (*mine, *effects, *db.all('SELECT ended_at FROM question WHERE id IN (SELECT question FROM question_work WHERE work = ?)', work))]
                             + [r['until'] for r in waits] + [e['handled_at'] for e in events if e['work'] == work] if t is not None])          # what comes later for its issue is about other jobs
    merged = next((e['ended_at'] for e in effects if e['kind'] == 'merge' and e['state'] == 'done'), None)
    ends = merged if merged is not None else last if over else now
    for r in db.all("SELECT * FROM waited WHERE since < ? AND (until IS NULL OR until > ?) AND (turn IN ('forge', ?) OR turn = ?)", ends, begins, f'project:{w["project"]}', f'manage:{db.value("SELECT name FROM project WHERE id = ?", w["project"])}:'):
        if r['turn'].startswith('manage:'):
            add(6, 'the manager did not start: ' + words(r['code'], r['data']), clipped(r, events, now))
        else:
            add(0, words(r['code']), [(r['since'], r['until'])])
    add(7, 'the manager was told', [(e['at'], e['handled_at']) for e in events])
    add(8, 'earlier jobs of the same issue went on', [(o['made_at'], w['made_at']) for o in db.all(f'SELECT made_at FROM work WHERE id <> ? AND made_at < ? AND id IN (SELECT work FROM work_issue WHERE project = ? AND number IN ({marks}))', work, w['made_at'], w['project'])])
    minutes = {}
    cuts = sorted({begins, ends, *(t for _, _, a, b in spans for t in (a, b) if begins < t < ends)})
    for a, b in zip(cuts, cuts[1:]):
        what = min(((rank, what) for rank, what, x, y in spans if x <= a and y >= b), default=(9, UNKNOWN))[1]
        minutes[what] = minutes.get(what, 0) + (b - a) / 60
    gaps = db.value("SELECT sum(json_extract(data, '$.seconds')) FROM waited WHERE turn = 'program' AND since >= ? AND until <= ?", begins, ends)
    if gaps:
        minutes[words('program off')] = gaps / 60
    unknown = minutes.pop(UNKNOWN, 0)
    return {'from': begins, 'to': ends, 'over': over, 'merged': w['merged'] is not None, 'minutes': (ends - begins + (gaps or 0)) / 60, 'parts': sorted(minutes.items(), key=lambda x: -x[1]) + [(UNKNOWN, unknown)]}


def clipped(r, events, now):
    """The part of this wait in which a message about the job was open."""
    until = now if r['until'] is None else r['until']
    return [(max(r['since'], e['at']), min(until, now if e['handled_at'] is None else e['handled_at'])) for e in events if e['at'] < until and (e['handled_at'] is None or e['handled_at'] > r['since'])]
