"""Where the Mac's minutes of one day went: by project, by part and by use. From what `built.py` wrote down and the engine's store; GitHub is not asked.

A minute here is a minute in which a build held the Mac's one place. It says nothing about how busy the processors were.
"""
import calendar
from collections import defaultdict
import json
import time

from .check import ASK, LOCK, LOOK, OTHERS, STEP

LONG = 300                                  # seconds of waiting for other accounts that are worth a line of their own
QUEUE, FOR_LOCK, FOR_OTHERS = 'before a Mac took it', 'for another project', 'for other accounts'
READY, BUILD, SEEN, ALONE, HELD, CLEAR, BETWEEN, UNKNOWN = ('getting ready', 'building and testing', 'the iPhone, with its inspector', 'the iPhone, without an inspector', 'the iPhone, not known whether used',
                                                           'clearing up', 'between two steps', 'not known')
PARTS = READY, BUILD, SEEN, ALONE, HELD, CLEAR, BETWEEN, UNKNOWN
WAITS = QUEUE, FOR_LOCK, FOR_OTHERS
USED, WASTED, OPEN = 'used', 'not used', 'not known'


def parts(b, phone=None):
    """[(what, from, to)]: the time from asking to the end without a gap. What cannot be told is `not known`, never nothing.
    Empty when its beginning or its end is not known."""
    asked, picked, ended = b['asked'], b['picked'], b['ended']
    if ended is None:
        return []
    if picked is None:                                         # it never got the Mac
        return [(QUEUE, asked, ended)] if asked is not None and ended > asked else []
    out, at, sure, built = [(QUEUE, asked, picked)] if asked is not None and picked > asked else [], picked, True, False
    steps = [s for s in json.loads(b['steps']) if s['result'] != 'skipped']
    if not steps:
        return out + [(UNKNOWN, picked, ended)]
    for s in steps:
        if s['began'] is None:
            sure = False
            continue
        begin = min(max(s['began'], at), ended)
        if begin > at:
            out.append((BETWEEN if sure else UNKNOWN, at, begin))
        at, sure = begin, s['ended'] is not None
        if not sure:
            continue                                           # until the next step begins nobody knows what it did
        end = min(max(s['ended'], begin), ended)
        if s['name'] == LOOK:
            out += look(begin, end, phone)
        else:
            out.append(({LOCK: FOR_LOCK, OTHERS: FOR_OTHERS, STEP: BUILD}.get(s['name'], CLEAR if built else READY), begin, end))
        built, at = built or s['name'] == STEP, end
    if at < ended:
        out.append((BETWEEN if sure else UNKNOWN, at, ended))
    return [p for p in out if p[2] > p[1]]


def look(begin, end, phone):
    """The step in which an inspector may use the app."""
    if phone is None:
        return [(HELD, begin, end)]
    if phone['taken'] is None:
        return [(ALONE, begin, end)] if phone['left_at'] is not None else [(HELD, begin, end)]
    a = min(max(phone['taken'], begin), end)
    if phone['left_at'] is None:
        return [(ALONE, begin, a), (HELD, a, end)]
    z = min(max(phone['left_at'], a), end)
    return [(ALONE, begin, a), (SEEN, a, z), (ALONE, z, end)]


def became(b, others, db):
    """What became of its answer -> (used, not used or not known, in words). `others`: all builds of its project. `db`: the engine's store."""
    work, head = b['work'], b['head']
    if b['name'] == 'workshop':
        return USED, 'a builder worked with it'
    if not b['final']:
        return OPEN, 'not over, or its end was not told'
    if work is None:
        return OPEN, 'started by a person, not by Forge'
    if b['picked'] is None:
        return WASTED, 'stopped before a Mac took it'
    if b['result'] == 'success' and any(s['name'] == ASK and s['result'] == 'success' for s in json.loads(b['steps'])) and any(s['name'] == STEP and s['result'] == 'skipped' for s in json.loads(b['steps'])):
        return WASTED, 'Forge did not need it, so nothing was built'
    w = db.execute('SELECT * FROM work WHERE id = ? AND project = (SELECT id FROM project WHERE name = ?)', (work, b['project'])).fetchone()
    if w is None:
        return OPEN, 'Forge does not know its work'
    again = any(o['head'] == head and (o['number'], o['attempt']) > (b['number'], b['attempt']) for o in others)
    replaced = 'its work was dropped' if w['dropped'] is not None else 'a newer commit took its place' if w['head'] != head else None
    verdicts = {v['name']: v['passed'] for v in db.execute('SELECT name, passed FROM verdict WHERE work = ? AND head = ?', (work, head))}
    if b['result'] == 'success':
        merged = db.execute("SELECT 1 FROM effect WHERE work = ? AND kind = 'merge' AND state = 'done' AND json_extract(data, '$.head') = ?", (work, head)).fetchone()
        if merged and not again:
            return USED, 'merged'
        if verdicts.get('simulator') == 0:
            return USED, 'the inspector with the iPhone sent it back'
        if again:
            return WASTED, 'passed, and was built again'
        if replaced or not all(verdicts.values()):
            return WASTED, 'passed, but its commit was refused, replaced or behind the main branch'
        return OPEN, 'passed, and its work goes on'
    if b['result'] == 'cancelled':
        return WASTED, 'stopped: ' + ('it was built again' if again else replaced or 'the reason is not known')
    if again:
        return WASTED, 'failed by the Mac, and was built again'
    if verdicts.get('mac') == 0 or db.execute("SELECT 1 FROM public WHERE work = ? AND head = ? AND state = 'failed'", (work, head)).fetchone():
        return USED, 'its failure went back to the builder'
    return (WASTED, 'failed, but its commit was refused or dropped already') if replaced or not all(verdicts.values()) else (OPEN, 'failed, and its work goes on')


def day_of(text=None):
    """The day in UTC -> (its name, from, to)."""
    name = text or time.strftime('%Y-%m-%d', time.gmtime())
    begin = calendar.timegm(time.strptime(name, '%Y-%m-%d'))
    return name, begin, begin + 86400


def count(built, db, begin, end):
    """{project: what its builds of this time took}. A build over midnight counts on both days, each with its part."""
    phones = {(p['project'], p['number'], p['attempt']): p for p in built.execute('SELECT * FROM phone')}
    everything, out = defaultdict(list), {}
    for b in built.execute('SELECT * FROM build ORDER BY project, number, attempt'):
        everything[b['project']].append(b)
    for project, all_ in everything.items():
        one = dict(builds=[], parts=defaultdict(float), waits=defaultdict(float), use=defaultdict(lambda: [0, 0.0]), complete=0, open=[])
        for b in all_:
            pieces = [(what, max(a, begin), min(z, end)) for what, a, z in parts(b, phones.get((project, b['number'], b['attempt'])))]
            pieces = [(what, z - a) for what, a, z in pieces if z > a]
            if b['ended'] is None and begin <= (b['picked'] or b['asked'] or 0) < end:
                one['open'].append(b)
            if not pieces:
                continue
            took = defaultdict(float)
            for what, seconds in pieces:
                took[what] += seconds
                one['waits' if what in WAITS else 'parts'][what] += seconds
            use, held = became(b, all_, db), sum(v for k, v in took.items() if k not in WAITS)
            one['use'][use][0] += 1
            one['use'][use][1] += held
            one['complete'] += b['picked'] is None or b['asked'] is not None and not {UNKNOWN, HELD} & set(took)
            one['builds'].append(dict(build=b, took=took, held=held, use=use))
        if one['builds'] or one['open']:
            out[project] = one
    return out


def words(name, found, each=False):
    m = lambda seconds: f'{seconds / 60:8.1f}'
    total = sum(sum(p['parts'].values()) for p in found.values())
    lines = [f'The Mac on {name} (UTC): {total / 60:.1f} minutes held by builds. Waiting is not in it, and it says nothing about the processors.']
    if not found:
        return lines + ['No build is written down for this day.']
    known = sum(n for p in found.values() for (use, _), (_, n) in p['use'].items() if use != OPEN)
    lines.append(f'For {known / total:.0%} of it the use is known.' if total else 'No build held it.')
    for project, p in found.items():
        lines += ['', f'{project}: {sum(p["parts"].values()) / 60:.1f} minutes, {len(p["builds"])} builds, {p["complete"]} of them with all their times']
        lines += ['  by part'] + [f'  {m(p["parts"][k])}  {k}' for k in PARTS if k in p['parts']]
        lines += ['  by use'] + [f'  {m(n)}  {use}: {why} ({count})' for (use, why), (count, n) in sorted(p['use'].items(), key=lambda x: ((USED, WASTED, OPEN).index(x[0][0]), -x[1][1]))]
        lines += ['  waiting'] + [f'  {m(p["waits"][k])}  {k}' for k in WAITS if k in p['waits']]
        lines += [f'  build {x["build"]["number"]} waited {x["took"][FOR_OTHERS] / 60:.0f} minutes for other accounts of the Mac' for x in p['builds'] if x['took'][FOR_OTHERS] > LONG]
        if p['open']:
            lines.append(f'  not counted, because their end is not known: {len(p["open"])} ({", ".join(str(b["number"]) + (" ended" if b["status"] == "completed" else " runs" if b["picked"] or b["status"] == "in_progress" else " waits") for b in p["open"])})')
        for x in p['builds'] if each else ():
            b = x['build']
            at = lambda t: time.strftime('%H:%M', time.gmtime(t)) if t is not None else '  ?  '
            lines.append(f'  {b["number"]}.{b["attempt"]} {b["head"][:9]} {"work " + str(b["work"]) if b["work"] else b["branch"] or "?"}: asked {at(b["asked"])}, began {at(b["picked"])}, ended {at(b["ended"])}, '
                         f'{b["result"] or "?"}, {x["held"] / 60:.1f} minutes, {x["use"][0]}: {x["use"][1]}')
    return lines
