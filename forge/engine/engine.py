"""Decides what happens next. `report` takes in one fact, `step` decides; both work only on the store and the time they are given.

What must happen outside is never sent from here. It stands in the store, and `commands` lists it, the same each time it
is asked, until a report says that it happened. So a crash, a lost message or a repeated one changes nothing.
"""
import json

from forge.machines import allocate, power

from .reports import DROP, MOST, STOP, TRIES, TRY, Reports, mac_said, reasons

QUIET, DAY = 600, 86400
BRIEF = 10           # seconds: a shorter wait is not kept
KEPT = ('manage', 'build', 'check')      # the turns that a job may wait for
SOONEST = 60         # when a second message came within the last minute, let the burst end first
SYNC = 1800          # ask GitHub for everything this often, whatever it reported
JUMP = 600           # a longer gap between two calls means the engine was off or the clock moved
RELEASE_TIME = 7200
CLEAN, FULL = .85, allocate.FULL
MINUTES = {'manage': 15, 'scan': 20, 'check': 60, 'ready': 30, 'mac': 160}       # mac: an hour of waiting and 100 minutes of building
PATIENCE = 3600      # so long a failure waits for the manager, then the job goes on by itself
RECEIPT = 120        # so long the tests of a new main version wait for the receipt of a merge
PASSED = 1800        # an answer about a commit may come so much later than that of the next one in line
DEAF = 900           # after so long without listening, a commit's time to be answered begins anew
PLACE = 1800         # so long a builder waits behind Mac checks, then it has the Mac for the next TURN seconds
TURN = 1200
LONG = 2 * 3600      # a builder waits so long for the Mac: the manager hears of it
LINE = 6 * 3600      # so long the others wait for the one that was brought up to date

RULES = {
    'gone': 'a session whose container is gone ends, and the work goes on from its last saved point',
    'quiet': 'no progress for ten minutes: stop and start again',
    'late': 'a session that goes round in circles ends at its time limit',
    'other': 'after a second failure another agent takes over, on the other model if there is one',
    'each': 'the manager hears of every failure of a job at once, and says how it goes on',
    'often': 'after eight failures the person decides',
    'progress': 'when a part of an issue is merged, the failures of its dropped jobs before that no longer count',
    'unheard': 'a failure that the manager does not answer goes on by itself',
    'sound': 'a commit that passed its tests is never put aside: whoever comes next goes on from it',
    'rerun': 'a failed test runs once more on the same commit',
    'main': 'the main branch is broken: one repair first, and nobody is sent back for it',
    'sync': 'ask GitHub regularly for everything that was missed',
    'wanted': 'an issue was closed: its work stops',
    'circle': 'work that would wait for itself is refused when planned',
    'first': 'what is broken for users goes first',
    'pause': 'it may pause one ordinary builder, to be made or to be checked',
    'back': 'a release fails: the old version comes back',
    'repair': 'and a repair is made before the next release',
    'thrice': 'three failed releases in a row: ask before trying again',
    'down': 'the old version does not come back either: stop releasing and call the person',
    'flood': 'a scan opens at most five issues, and one that sums up the rest',
    'keep': 'the last fifth of the daily minutes is for repairs',
    'clean': 'a disk fills up: remove the copies of finished work',
    'mac': 'a build fails because of the Mac: once more, then the manager, then the person; never the builder',
    'beside': 'what the Mac says is read while the other checks run, and a failure sends the work back at once',
    'overdue': 'a commit the Mac says nothing about is reported when its own time is over and later ones were answered, without the place on the Mac',
    'heard': 'the place on the Mac goes to a commit the Mac has answered about, not to one that GitHub still builds',
    'receipt': 'the main branch moved while a merge was under way: no tests of it and of the merged work begin before it is known whether that merge did it',
    'cannot': 'an inspector that cannot do its check is not asked again and again: the manager hears why',
    'overrule': 'a finding that the manager overrules is taken back: the same commit is inspected again, and no builder is sent',
    'line': 'the main branch moved: only the next to merge is brought up to date and built again',
    'scarce': 'an agent that holds what only one can use takes other work only when nobody waits for it',
    'way': 'a check goes before a builder that wants to try something on the Mac',
    'turn': 'after half an hour behind checks that builder has the Mac for twenty minutes',
    'place': 'a builder that waits long or often for the Mac is a matter for the manager',
    'ready': 'installed packages are made once for each lock file of the main branch',
    'leftover': 'the pull request of dropped work is closed, unless somebody else added to it',
    'whole': 'before an issue is closed the manager says whether everything it asks for is there',
    'close': 'signs of a break-in: close and stop first, then call the person',
    'soon': 'the advice about a job that failed too often can be undone, so it is followed after an hour and not after a day',
    'twice': 'after two such decisions about one issue without a merge the next one waits for a day',
    'back': 'what was decided without the person can still be taken back',
    'default': 'a day without an answer: the advice is followed, if it can be undone',
    'withdraw': 'a question that no longer matters disappears',
    'one cause': 'one cause, one question',
    'aging': 'what waits long moves up, and after a day it goes before everything but repairs',
    'nobody': 'work that no agent can do becomes a question',
    'signed out': 'a model or machine that only the person can bring back becomes a question',
    'alone': 'a message the manager cannot answer does not hold up the others',
    'helpless': 'a manager, or the tests of the main branch, that keeps failing becomes a question',
}
REPLACED = '''SELECT o.id FROM work_issue x JOIN work_issue y ON y.project = x.project AND y.number = x.number JOIN work o ON o.id = y.work WHERE x.work = ?1 AND o.id <> ?1 AND o.dropped IS NOT NULL'''
ENDED = {'lost': 'its container was gone', 'quiet': 'it made no progress for ten minutes', 'late': 'it ran out of time'}
SMALLER = {'text': 'Make it smaller', 'then': 'The manager cuts it into smaller jobs.', 'do': 'split'}


def long(seconds):
    minutes = round(seconds / 60)
    return 'a day' if minutes >= 1440 else 'an hour' if 55 <= minutes <= 65 else f'{minutes} minutes' if minutes < 120 else f'{round(minutes / 60)} hours'


def bare(data):
    """The machine, model or thing it is about. Which of several busy agents it is says nothing."""
    return json.dumps({k: v for k, v in json.loads(data).items() if k != 'agent'}, sort_keys=True)


class Engine(Reports):
    def __init__(self, store, without=()):
        self.db, self.without, self.read, self.seen = store, frozenset(without), None, None
        self.shops = [r[0] for r in store.all("SELECT a.id FROM agent a, json_each(a.needs) n WHERE a.active AND n.value = 'workshop'")]       # builders that try things on the Mac
        self.t, self.asked = store.setting('time', 0.0), (None, {})

    def rule(self, name):
        assert name in RULES
        return name not in self.without

    # ---- time and notes

    def tick(self, now):
        """The engine's own time never goes back and never leaps, so no limit runs out because the engine was off or the clock moved."""
        last, self.t = self.db.setting('clock'), self.db.setting('time', now)
        if last is not None:
            gap = now - last
            self.t += gap if 0 <= gap <= JUMP else SOONEST if gap > JUMP else 0
            if gap > JUMP:
                self.db.add('waited', turn='program', code='program off', data={'seconds': round(gap - SOONEST)}, since=self.t - SOONEST, until=self.t)
        if last != now:
            self.db.set('clock', now)
            self.db.set('time', self.t)

    def note(self, did, project=None, work=None, code=None):
        self.db.add('history', at=self.db.setting('clock', self.t), project=project, work=work, did=did, code=code)

    # ---- why something waits, kept for good

    def waits_for(self, turn, code, data='{}', project=None, work=None):
        """From now on this turn waits for this reason."""
        self.goes_on(turn)
        self.db.write('INSERT INTO waited (turn, project, work, code, data, since) VALUES (?, ?, ?, ?, ?, ?)', turn, project, work, code, bare(data), self.t)

    def goes_on(self, turn):
        """It no longer waits for that. What lasted only seconds is not kept."""
        if not self.db.write('DELETE FROM waited WHERE turn = ? AND until IS NULL AND since > ?', turn, self.t - BRIEF).rowcount:
            self.db.write('UPDATE waited SET until = ? WHERE turn = ? AND until IS NULL', self.t, turn)

    def resting(self):
        """Jobs that have no turn now: for each its reason."""
        old, new = json.loads(self.db.setting('resting', '{}')), {str(k): v for k, v in sorted(self.rest.items())}
        if new == old:
            return
        for w in sorted(old.keys() - new.keys(), key=int):
            self.goes_on(f'rest:{w}')
        for w, code in new.items():
            if old.get(w) != code:
                self.waits_for(f'rest:{w}', code, work=int(w), project=self.db.value('SELECT project FROM work WHERE id = ?', int(w)))
        self.db.set('resting', json.dumps(new))

    def turned(self, on, by, project=None):
        """Forge or one project was switched on or off."""
        turn, what = (f'project:{project}', 'project') if project else ('forge', 'forge')
        if on:
            self.goes_on(turn)
        elif not self.db.value('SELECT 1 FROM waited WHERE turn = ? AND until IS NULL', turn):
            self.waits_for(turn, f'{what} off', project=project)
        name = self.db.value('SELECT name FROM project WHERE id = ?', project) if project else 'Forge'
        self.note(f'{name} was switched {"on" if on else "off"} {by}.', project, code=f'{what} {"on" if on else "off"}')

    # ---- one step

    def step(self, now):
        with self.db.together():
            self.tick(now)
            if self.db.setting('mode', 'stopped') == 'running':
                self.read, self.seen, self.asked = None, None, (None, {})       # another thread may have written since
                self.sessions()
                self.look()
                self.empty()
                self.unwanted()
                self.judge()
                self.questions()
                self.trouble()             # after them: a question that went away may leave work that failed too often
                self.releases()
                self.merges()
                self.updates()
                self.unheard()
                self.share()
                self.outside()
                self.start()
        return self.commands()

    def commands(self):
        """Everything that should be happening outside and is not reported yet. Asking again is harmless: each has its own key."""
        db, running = self.db, self.db.setting('mode', 'stopped') == 'running'
        out = [dict(do='stop', **r) for r in db.all('''SELECT s.fence, m.name AS machine FROM session s JOIN machine m ON m.id = s.machine
            WHERE s.released_at IS NULL AND s.ended_at IS NOT NULL AND NOT s.on_mac''')]
        for r in db.all('''SELECT e.key, e.kind, e.data, p.name AS project, e.work FROM effect e LEFT JOIN project p ON p.id = e.project
                WHERE e.state = 'open' AND (e.kind IN ('lock', 'unlock') OR (? AND (p.id IS NULL OR p.state = 'on'))) ORDER BY e.id''', running):
            if r['kind'] == 'again' and self.held():
                continue                   # it would only fail the same way: later, when the processors are free again
            out.append({**json.loads(r['data']), 'do': r['kind'], 'key': r['key'], 'project': r['project'], 'work': r['work']})
        if running:
            out += [dict(do='release', **r) for r in db.all('''SELECT r.id AS release, r.kind, r.target, p.name AS project FROM release r JOIN project p ON p.id = r.project
                WHERE r.state = 'running' AND p.state = 'on' ''')]
            for r in db.all('''SELECT s.id, s.fence, s.task, s.about, s.work, s.head, s.tip, s.reason, s.memory_mb, m.processors, w.title, w.why, a.name AS agent, a.model, m.name AS machine, p.name AS project, p.id AS project_id, c.fence AS continues
                    FROM session s JOIN agent a ON a.id = s.agent JOIN machine m ON m.id = s.machine JOIN project p ON p.id = s.project LEFT JOIN session c ON c.id = s.continues LEFT JOIN work w ON w.id = s.work
                    WHERE s.ended_at IS NULL AND s.seen IS NULL AND p.state = 'on' AND NOT s.on_mac ORDER BY +s.id'''):
                row = dict(r)
                project = row.pop('project_id')
                row['limits'] = allocate.limits(row.pop('memory_mb'), row.pop('processors'))
                row['events'] = [{**dict(e), **({'data': json.dumps(self.state(e))} if e['kind'] == 'failed' else {})} for e in db.all('SELECT id, kind, work, number, data FROM event WHERE session = ? ORDER BY id', row.pop('id'))]
                row['issues'] = [dict(i, trusted=bool(i['trusted'])) for i in db.all('''SELECT i.number, i.title, i.trusted FROM work_issue x JOIN issue i ON i.project = x.project AND i.number = x.number
                    WHERE x.work = ? ORDER BY i.number''', row['work'])]
                row['findings'] = self.findings({'id': row['work']})
                row['overruled'] = [o for o in self.overruled({'id': row['work'], 'project': project}) if o['check'] == row['about']] if row['task'] == 'check' and row['work'] else []
                out.append(dict(do='start', **row))
        behind = db.setting('clock', 0) - db.setting('time', 0)
        for r in db.all('''SELECT s.fence, s.work, s.head, w.built_on AS base, s.ended_at IS NOT NULL AS over, m.name AS machine, p.name AS project,
                (SELECT max(ended_at) FROM effect WHERE work = s.work AND kind IN ('publish', 'update', 'again')) AS since
                FROM session s JOIN machine m ON m.id = s.machine JOIN project p ON p.id = s.project JOIN work w ON w.id = s.work WHERE s.released_at IS NULL AND s.on_mac'''):
            out.append(dict(r, do='look', over=bool(r['over']), since=r['since'] + behind))       # over: only say when nothing of it is building any more
        for p in self.projects() if running and self.rule('beside') else ():      # GitHub builds while the other checks run: a failure need not wait for its turn
            for w in self.works(p, 'inspection', 'workshop') if 'mac' in p['checks'] else ():
                if w['head'] and (not w['held'] if w['stage'] == 'inspection' else self.rests(w)) and 'mac' in json.loads(w['checks']) and not db.value("SELECT 1 FROM verdict WHERE work = ? AND head = ? AND name = 'mac'", w['id'], w['head']) \
                        and not (w['stage'] == 'workshop' and mac_said(self.db, w['id'], w['head'])) and not db.value('SELECT 1 FROM session WHERE work = ? AND ended_at IS NULL AND on_mac', w['id']) and not self.builds_again(w):
                    since = self.asked_at(w['id'])
                    out.append(dict(do='look', fence=f'mac:{w["id"]}:{w["head"]}', work=w['id'], head=w['head'], base=w['built_on'], since=since + behind, over=False, machine=None, project=p['name']))
        return out

    # ---- sessions

    def sessions(self):
        """A silent machine says nothing about its agents: only what it reports about them counts against them."""
        self.db.write('UPDATE machine SET heard_at = ? WHERE heard_at IS NULL', self.t)
        for m in self.db.all('SELECT * FROM machine WHERE up AND heard_at < ?', self.t - QUIET):
            self.db.write('UPDATE machine SET up = 0, down_at = ? WHERE id = ?', self.t, m['id'])
        for s in self.db.all('SELECT s.*, m.heard_at, m.up FROM session s JOIN machine m ON m.id = s.machine WHERE s.ended_at IS NULL AND NOT s.on_mac'):
            if (not s['up'] and self.rule('gone')) or (s['seen'] is None and self.t - s['progress_at'] > QUIET):
                self.end(s, 'away')        # the machine's trouble, not the work's
            elif s['heard_at'] - s['progress_at'] > QUIET and self.rule('quiet'):
                self.end(s, 'quiet')
            elif self.t > s['deadline'] and self.rule('late'):
                self.end(s, 'late')
        for s in self.db.all('SELECT * FROM session WHERE released_at IS NULL AND deadline < ? AND on_mac', self.t):     # GitHub's own limit has passed too, so its place is free
            if s['ended_at'] is None:
                self.end(s, 'late')
                self.mac_trouble(s, 'Nobody could say what became of the build.')
            self.db.write('UPDATE session SET released_at = ? WHERE id = ?', self.t, s['id'])

    def end(self, s, ending):
        """A session ends once. Events its manager did not answer are read again."""
        if ending in ('quiet', 'late') and self.held(s['started_at']):
            ending = 'away'                # the computer was too slow, not the agent
        self.db.write('UPDATE session SET ended_at = ?, ending = ?, minutes = ? WHERE id = ? AND ended_at IS NULL',
                      self.t, ending, (self.t - s['started_at']) / 60, s['id'])
        if ending == 'done' and s['on_mac']:
            self.db.write('UPDATE session SET released_at = ? WHERE id = ?', self.t, s['id'])       # an answer means the build is over
        if s['task'] == 'manage' and ending != 'done':
            self.db.write('UPDATE event SET session = NULL, tries = tries + ? WHERE session = ? AND handled_at IS NULL', int(ending in ('lost', 'quiet', 'late', 'failed')), s['id'])

    # ---- power: the rules are in forge/machines/power.py

    def held(self, since=None):
        """Whether a computer holds its processors back, now or at some moment after `since`."""
        states = [json.loads(r[0]) for r in self.db.all('SELECT power FROM machine WHERE power IS NOT NULL')]
        return any(power.held_since(s, since) if since is not None else power.view(s, self.t)['held'] for s in states if 'on' not in s)

    def empty(self):
        """Nearly empty: everything stops while its work can still be kept, and goes on by itself when there is power again."""
        names = {m['id']: m['name'] for m in self.machines.values()}
        live = self.db.all('SELECT id, machine FROM session WHERE ended_at IS NULL AND NOT on_mac')
        stop = allocate.to_pause(self.facts, [{'id': s['id'], 'machine': names[s['machine']]} for s in live])
        for i in stop:
            self.end(self.db.row('SELECT * FROM session WHERE id = ?', i), 'paused')
        if stop:
            self.note('The battery is nearly empty, so everybody stopped. Their work is kept and goes on when there is power.')

    def builds_again(self, w):
        return self.db.value("SELECT 1 FROM effect WHERE work = ? AND kind = 'again' AND state = 'open'", w['id'])

    def asked_at(self, work):
        """Since when GitHub has its commit to build; read again only after something was written."""
        if self.asked[0] != self.db.db.total_changes:
            self.asked = self.db.db.total_changes, {}
        if work not in self.asked[1]:
            self.asked[1][work] = self.db.value("SELECT max(ended_at) FROM effect WHERE work = ? AND kind IN ('publish', 'update', 'again')", work)
        return self.asked[1][work]

    def building(self, w):
        """GitHub builds in its own order, so a commit takes the place on the Mac only when its answer is there: then for a moment, and its inspector follows at once."""
        if not (self.rule('heard') and self.rule('beside')) or not any(self.machines[i]['up'] for a in self.crew(w['project'], 'mac') for i in self.places[a['id']]):
            return False
        since = self.asked_at(w['id'])
        if since is None or self.db.value('SELECT 1 FROM event WHERE project = ? AND key = ?', w['project'], f'mac said:{w["head"]}:{since}'):
            return False
        if self.rule('overdue'):
            return True                    # `unheard` tells somebody when it takes too long
        lately = self.t - MINUTES['mac'] * 60
        return since > lately or bool(self.db.value("SELECT 1 FROM event WHERE kind = 'mac said' AND at > ? LIMIT 1", lately))

    def unsure(self, p):
        """The work whose merge is under way, when the main branch has moved and nobody knows yet whether that merge did it. Most often it did, and then main and this work are tested already.
        Others go on: they need tests on the new version in any case."""
        e = self.db.row("SELECT id, work, data FROM effect WHERE project = ? AND kind = 'merge' AND state = 'open'", p['id']) if self.rule('receipt') else None
        if not e or json.loads(e['data'])['tip'] == p['tip']:
            return None
        effect, at = json.loads(self.db.setting(f'moved:{p["id"]}', '[0, 0]'))
        return e['work'] if effect == e['id'] and self.t - at < RECEIPT else None

    def unheard(self):
        """Each commit has its own time to be answered: as long as a build may last. After that it was passed over if a commit that came later has its answer for half an hour;
        until then it may still stand in line behind others, also behind commits that were replaced, about which nobody asks. If the Mac says nothing at all for twice as long, there is no line.
        Time in which nobody could listen does not count: Forge or the project was off, or the Mac was."""
        for p in self.projects() if self.rule('overdue') else ():
            if 'mac' not in p['checks']:
                continue
            start, last = json.loads(self.db.setting(f'listens:{p["id"]}', '[0, 0]'))
            if 0 <= self.t - last < DEAF / 2:
                continue                   # every eight minutes is enough
            works = [w for w in self.works(p, 'inspection') if not w['held'] and 'mac' in json.loads(w['checks']) and not self.builds_again(w) and self.building(w)]
            if not works:
                continue
            if self.t - last > DEAF:
                start = self.t
            self.db.set(f'listens:{p["id"]}', json.dumps([start, self.t]))
            for w in works:
                since, limit, silent = self.asked_at(w['id']), self.t - MINUTES['mac'] * 60, self.t - 2 * MINUTES['mac'] * 60
                key = f'silent:{w["id"]}:{since}'
                if max(since, start) > limit or self.db.value('SELECT 1 FROM event WHERE project = ? AND key = ?', p['id'], f'machine:{key}') \
                        or not self.db.value("SELECT 1 FROM event WHERE kind = 'mac said' AND at BETWEEN ? AND ? AND json_extract(data, '$.since') > ? LIMIT 1", since, self.t - PASSED, since) \
                        and (max(since, start) > silent or self.db.value("SELECT 1 FROM event WHERE kind = 'mac said' AND at > ? LIMIT 1", silent)) \
                        or self.db.value("SELECT 1 FROM verdict WHERE work = ? AND head = ? AND name = 'mac'", w['id'], w['head']):
                    continue
                other = self.db.value("SELECT max(at) FROM event WHERE kind = 'mac said'")
                more = 'It has said nothing about any commit in that time.' if other is None or other < since else f'It answered about another commit {(self.t - other) / 60:.0f} minutes ago, so perhaps only this project cannot be read.'
                self.mac_trouble({'id': key, 'project': p['id'], 'work': w['id'], 'head': w['head']}, f'No answer from the Mac about this commit for {(self.t - since) / 60:.0f} minutes. {more}')

    def slowed(self, p, w):
        """These tests failed because the computer was held back, and it still is: they wait."""
        last = self.db.value("SELECT ending FROM session WHERE project = ? AND work IS ? AND task = 'check' AND about = 'test' ORDER BY id DESC LIMIT 1", p['id'], w and w['id'])
        return last == 'away' and self.held()

    # ---- a builder's workshop on the Mac. Only the workshop ends when others need the place, not the builder's session

    def workshop(self, project, what):
        """May a builder of this project have a workshop on the Mac now? `what`: 'new' or 'open', one that is there already. None: yes. Otherwise why not, in a sentence.
        It changes nothing, so any thread may ask with a store of its own."""
        db, t = self.db, self.db.setting('time', 0)
        m = db.row('''SELECT m.* FROM project p JOIN allowed l ON l.project = p.id JOIN agent a ON a.id = l.agent JOIN machine m ON m.id = a.machine WHERE p.name = ? AND p.state = 'on' AND a.role = 'mac' AND a.active''', project)
        if not m or db.setting('mode', 'stopped') != 'running':
            return 'Forge does not build this project on the Mac now.'
        if not m['up']:
            return 'The Mac cannot be reached.'
        has = power.view(json.loads(m['power'] or 'null'), t) or {'level': 'enough', 'theirs_until': None}
        if has['level'] == 'empty' or what == 'new' and has['level'] == 'very little':
            return 'The battery of the Mac is low.'
        if what == 'new' and has['theirs_until'] is not None and t < has['theirs_until']:
            return 'Somebody else builds an app on the Mac.'
        if self.rule('way') and json.loads(db.setting('mac', '{}')).get('until', 0) <= t and self.mac_checks(t):
            return 'The Mac is needed for a check.'
        return None

    def mac_checks(self, t):
        """Whether the Mac still owes an answer about a commit in inspection. One that was sent back is no reason to wait, and a build that nobody hears of is not waited for longer than it may last."""
        return bool(self.db.value("""SELECT 1 FROM session WHERE task = 'check' AND about = 'simulator' AND ended_at IS NULL UNION ALL
            SELECT 1 FROM (SELECT w.id, w.head, (SELECT max(ended_at) FROM effect WHERE work = w.id AND kind IN ('publish', 'update', 'again')) AS since FROM work w JOIN project p ON p.id = w.project JOIN stage g ON g.work = w.id
                WHERE w.merged IS NULL AND w.dropped IS NULL AND p.state = 'on' AND g.stage = 'inspection' AND w.id NOT IN (SELECT work FROM held)
                AND EXISTS (SELECT 1 FROM json_each(w.checks) WHERE value = 'mac') AND NOT EXISTS (SELECT 1 FROM verdict v WHERE v.work = w.id AND v.head = w.head AND v.name = 'mac')) x
            WHERE x.since > ?1 AND NOT EXISTS (SELECT 1 FROM session WHERE work = x.id AND head = x.head AND on_mac AND ended_at >= x.since)
                AND NOT EXISTS (SELECT 1 FROM event WHERE work = x.id AND kind = 'mac said' AND json_extract(data, '$.head') = x.head AND at >= x.since) LIMIT 1""", t - MINUTES['mac'] * 60))

    def waits(self, w):
        """The builder's session that ended only because the Mac was not free, when nobody went on since."""
        return self.shops and self.db.row("""SELECT s.*, e.at AS waits_since FROM session s JOIN event e ON e.project = s.project AND e.key = 'waits:' || s.id WHERE s.id = (SELECT max(id) FROM session WHERE work = ?)""", w['id'])

    def share(self):
        """Many checks in a row must not keep a builder from the Mac for ever. Written down only when something changes: `behind` since when it is behind checks, `free` since when not, `waited` before that, `until` its turn."""
        old = json.loads(self.db.setting('mac', '{}'))
        wants = any(self.db.value('SELECT 1 FROM session WHERE agent = ? AND ended_at IS NULL', a) for a in self.shops) or self.shops and self.db.value("""SELECT 1 FROM work w JOIN event e
            ON e.project = w.project AND e.key = 'waits:' || (SELECT max(id) FROM session WHERE work = w.id) WHERE w.merged IS NULL AND w.dropped IS NULL LIMIT 1""")
        new = dict(old) if wants and self.rule('turn') else {}
        if new.get('until', self.t + 1) <= self.t:
            new = {}                       # its turn is over
        if wants and 'until' not in new and self.rule('turn'):
            if self.mac_checks(self.t):
                new.pop('free', None)
                new.setdefault('behind', self.t)
                if new.get('waited', 0) + self.t - new['behind'] >= PLACE:
                    new = {'until': self.t + TURN}
            elif 'behind' in new:
                new = {'waited': new.get('waited', 0) + self.t - new['behind'], 'free': self.t}
            elif 'free' in new and self.t - new['free'] >= TURN:
                new = {}
        if new != old:
            self.db.set('mac', json.dumps(new))

    def open_session(self, work):
        return self.db.row('SELECT * FROM session WHERE work = ? AND ended_at IS NULL', work)

    # ---- work that is no longer wanted

    def unwanted(self):
        for w in self.db.all('SELECT * FROM work WHERE stop IS NOT NULL AND merged IS NULL AND dropped IS NULL'):
            self.drop(w, w['stop'])
        if not self.rule('wanted'):
            return
        for w in self.db.all('''SELECT w.* FROM work w WHERE w.merged IS NULL AND w.dropped IS NULL AND EXISTS (SELECT 1 FROM work_issue WHERE work = w.id)
                AND NOT EXISTS (SELECT 1 FROM work_issue x JOIN issue i ON i.project = x.project AND i.number = x.number WHERE x.work = w.id AND i.open AND i.trusted)'''):
            still = self.db.value('SELECT 1 FROM work_issue x JOIN issue i ON i.project = x.project AND i.number = x.number WHERE x.work = ? AND i.open', w['id'])
            self.drop(w, 'Forge may not work on its issue any more' if still else 'its issue was closed')

    def drop(self, w, why):
        if w['merged'] or w['dropped'] or self.db.value("SELECT 1 FROM effect WHERE work = ? AND kind = 'merge' AND state = 'open'", w['id']):
            return False                   # a merge on its way may already have happened: wait for its answer
        s = self.open_session(w['id'])
        if s:
            self.end(s, 'dropped')
        self.db.write('UPDATE work SET dropped = ?, cause = NULL WHERE id = ?', why, w['id'])          # a repair may be needed again
        for d in self.db.all('SELECT * FROM work WHERE after = ? AND merged IS NULL AND dropped IS NULL', w['id']):
            self.db.write('UPDATE work SET after = NULL WHERE id = ?', d['id'])
            self.wake(d['project'], 'freed', f'freed:{d["id"]}:{w["id"]}', work=d['id'], data={'dropped': w['title'], 'why': why})
        self.note(f'Dropped "{w["title"]}": {why}.', w['project'], w['id'])
        return True

    def wake(self, project, kind, key, work=None, number=None, data=None):
        if not self.db.value('SELECT 1 FROM event WHERE project = ? AND key = ?', project, key):
            self.db.add('event', project=project, kind=kind, key=key, work=work, number=number, data=data or {}, at=self.t)

    # ---- tests, and whose fault a failed one is

    def trials(self, project, head, tip):
        """'passed', 'failed' (for good), 'conflict', or None while another run is needed."""
        got = [r[0] for r in self.db.all('SELECT result FROM trial WHERE project = ? AND head = ? AND tip = ?', project, head, tip)]
        if 'passed' in got:
            return 'passed'
        if 'conflict' in got:
            return 'conflict'
        return 'failed' if got.count('failed') >= (2 if self.rule('rerun') else 1) else None

    def judge(self):
        for p in self.projects():
            main = self.trials(p['id'], '', p['tip'])
            repair = self.db.row("SELECT * FROM work WHERE project = ? AND repairs = 'main' AND merged IS NULL AND dropped IS NULL", p['id'])
            if main == 'failed' and not repair and self.rule('main'):
                self.repair(p, 'main', f'main:{p["id"]}:{p["tip"]}', 'Repair the main version', 'Its tests fail, so nothing else can go on.')
            if main == 'passed' and repair:
                self.drop(repair, 'the main version works again')
            for w in self.works(p, 'inspection'):
                got = self.trials(p['id'], w['head'], p['tip'])
                if got in (None, 'passed') or self.open_session(w['id']) or self.db.value("SELECT 1 FROM verdict WHERE work = ? AND head = ? AND name = 'test'", w['id'], w['head']):
                    continue
                if got == 'conflict' or main == 'passed' or w['repairs'] == 'main' or not self.rule('main'):
                    last = self.db.value('SELECT max(session) FROM trial WHERE project = ? AND head = ? AND tip = ?', p['id'], w['head'], p['tip'])
                    self.db.add('verdict', work=w['id'], head=w['head'], name='test', passed=0, counts=int(got != 'conflict'), session=last,
                                finding='no longer fits the main version' if got == 'conflict' else 'the tests fail')

    def works(self, p, *stages):
        """Unfinished work of one project with its stage, in any of these stages or in all; read again only after something was written."""
        if self.read != self.db.db.total_changes:
            self.open = self.db.all('SELECT w.*, g.stage, w.id IN (SELECT work FROM held) AS held FROM work w JOIN stage g ON g.work = w.id WHERE w.merged IS NULL AND w.dropped IS NULL')
            self.read = self.db.db.total_changes
        return [w for w in self.open if w['project'] == p['id'] and (not stages or w['stage'] in stages)]

    def repair(self, p, repairs, cause, title, why, release=None):
        if not self.db.value('SELECT 1 FROM work WHERE cause = ?', cause):
            work = self.db.add('work', project=p['id'], title=title, why=why, cause=cause, repairs=repairs, release=release, urgent=1,
                               checks=json.loads(p['checks']), minutes_limit=240, made_at=self.t)
            self.note(f'{title}: {why}', p['id'], work)

    def projects(self):
        if self.seen != self.db.db.total_changes:              # as in `works`
            self.on = self.db.all("SELECT * FROM project WHERE state = 'on' ORDER BY rank, id")
            self.seen = self.db.db.total_changes
        return self.on

    # ---- failures of one job

    def failures(self, w):
        """Everything that stopped this job since its last fresh start, the oldest first. `builder`: it says something about the last builder, and not only about a machine or the main branch."""
        db, found, heads = self.db, [], {}
        since = db.all('SELECT id, task, about, ending, on_mac FROM session WHERE work = ? AND id > ? ORDER BY id', w['id'], w['fresh_from'])
        if not since:
            return []                      # nothing tried yet, so nothing failed
        for s in since:
            if s['ending'] not in ('lost', 'quiet', 'late', 'failed') or s['on_mac']:
                continue
            cause = 'machine' if s['ending'] == 'lost' else 'check not done' if s['task'] == 'check' else 'no result'
            if s['ending'] == 'failed':
                cause = db.value("SELECT json_extract(data, '$.cause') FROM event WHERE project = ? AND key = ?", w['project'], f'failed:{w["id"]}:s{s["id"]}') or cause
            found.append({'at': s['id'], 'id': f's{s["id"]}', 'cause': cause, 'check': s['about'], 'builder': s['task'] == 'build' and cause != 'lacks something'})
        waits = db.all("SELECT s.id, e.at FROM session s JOIN event e ON e.project = s.project AND e.key = 'waits:' || s.id WHERE s.work = ? AND s.id > ? ORDER BY s.id", w['id'], w['fresh_from']) if self.shops and self.rule('place') else ()
        for n, s in enumerate(waits, 1):
            f = {'at': s['id'], 'id': f'm{s["id"]}', 'cause': 'machine', 'check': '', 'builder': False, 'why': f'The builder waited for the Mac {n} times.' if n > 1 else 'The builder waits for the Mac for a long time.'}
            if n % TRIES == 0 or s['id'] == since[-1]['id'] and self.t - s['at'] >= LONG or self.event_of(w, f):
                found.append(f)
        back = [dict(v) for v in db.all("SELECT head, name, counts, session AS at FROM verdict WHERE work = ? AND NOT passed", w['id']) if v['at'] > w['fresh_from']]
        back += [{'head': v['head'], 'name': 'mac' if v['failed'].startswith('{') else 'test', 'counts': 1, 'at': v['after']} for v in db.all("SELECT * FROM public WHERE work = ? AND state = 'failed'", w['id']) if v['after'] > w['fresh_from']]
        gone = [o['head'] for o in self.overruled(w)] if back else ()
        for v in sorted(back, key=lambda v: v['at']):
            v['cause'] = 'conflict' if not v['counts'] else {'test': 'tests', 'mac': 'mac build'}.get(v['name'], 'finding')
            one = heads.setdefault(v['head'], {'at': v['at'], 'id': v['head'] + (f':{gone.count(v["head"])}' if v['head'] in gone else ''), 'cause': v['cause'], 'check': '', 'builder': False})
            if v['cause'] not in one['cause']:
                one['cause'] += ' and ' + v['cause']
            one['builder'] = one['cause'] != 'conflict'
        found += heads.values()
        if not db.value("SELECT 1 FROM effect WHERE work = ? AND kind IN ('publish', 'merge', 'update') AND state = 'refused'", w['id']):
            return sorted(found, key=lambda f: f['at'])
        for e in db.all("""SELECT e.id, s.id AS at FROM effect e JOIN session s ON s.fence = json_extract(e.data, '$.session') WHERE e.work = ? AND e.kind = 'publish' AND e.state = 'refused' AND s.id > ?""", w['id'], w['fresh_from']):
            found.append({'at': e['at'], 'id': f'e{e["id"]}', 'cause': 'GitHub', 'check': '', 'builder': True})
        for e in db.all("""SELECT min(e.id) AS id, count(*) AS n, (SELECT max(id) FROM session WHERE work = ?1 AND started_at <= max(e.ended_at)) AS at FROM effect e WHERE work = ?1 AND kind IN ('merge', 'update') AND state = 'refused'
                GROUP BY json_extract(data, '$.head'), json_extract(data, '$.tip') HAVING count(*) >= ?2 AND at > ?3""", w['id'], TRIES, w['fresh_from']):
            found.append({'at': e['at'], 'id': f'e{e["id"]}:{e["n"] // TRIES}', 'cause': 'GitHub', 'check': '', 'builder': False})      # once is no news: the reason is often on its way
        return sorted(found, key=lambda f: f['at'])

    def event_of(self, w, f):
        return self.db.row('SELECT e.*, s.ending FROM event e LEFT JOIN session s ON s.id = e.session WHERE e.project = ? AND e.key = ?', w['project'], f'failed:{w["id"]}:{f["id"]}')

    def tell(self, w, f, **more):
        """The manager hears of one failure. What it must know besides is computed when its session starts."""
        if f['check']:
            more = {'check': f['check'], 'may_be_left_out': f['cause'] == 'check not done' and self.rule('cannot') and self.may_go(w, f['check']), **more}
        if 'why' in f:
            more = {'why': f['why'], **more}
        self.wake(w['project'], 'failed', f'failed:{w["id"]}:{f["id"]}', work=w['id'], data={'cause': f['cause'], **more})

    def too_often(self, w):
        """How often the manager decided, for this work and those that it replaces, since the owner last changed their issues. So a job cannot be cut into pieces for ever, and cutting it is a try too.
        A merge of another part is progress, and the count begins again; only what this work itself needed always counts, and twice as much for the whole issue.
        The main branch moves without its fault, so that counts only when it never ends. Each answer of the person allows four more, for all pieces together."""
        merged = self.db.value("""SELECT max(coalesce((SELECT ended_at FROM effect WHERE work = m.id AND kind = 'merge' AND state = 'done'), (SELECT max(ended_at) FROM session WHERE work = m.id))) FROM work m
            WHERE m.merged IS NOT NULL AND m.id IN (SELECT y.work FROM work_issue x JOIN work_issue y ON y.project = x.project AND y.number = x.number WHERE x.work = ?)""", w['id']) if self.rule('progress') else None
        n = self.db.row(f"""SELECT count(*) AS every, coalesce(sum(json_extract(data, '$.cause') <> 'conflict' AND work = ?1), 0) AS own,
            coalesce(sum(json_extract(data, '$.cause') <> 'conflict' AND at > ?3), 0) + count(DISTINCT CASE WHEN work <> ?1 AND at > ?3 THEN work END) AS lately FROM event
            WHERE kind = 'failed' AND work IN (SELECT ?1 UNION {REPLACED}) AND at > coalesce((SELECT max(v.at) FROM event v JOIN work_issue i ON i.project = v.project AND i.number = v.number WHERE i.work = ?1 AND v.kind = 'issue'), -1)
            AND (work <> ?1 OR at >= coalesce((SELECT max(started_at) FROM session WHERE id = ?2), -1))""", w['id'], w['fresh_from'], -1 if merged is None else merged)
        fault = max(n['own'], n['lately'])
        return fault >= MOST and fault >= MOST + TRIES * self.answered(w) or n['every'] >= 2 * MOST

    def asks(self, w, failed):
        """Whether the person decides now: the manager heard of the newest failure too, it decided too often already, and nobody tried again since."""
        if not failed or not self.rule('often'):
            return False
        if not self.rule('each'):
            return len(failed) >= MOST
        e = self.event_of(w, failed[-1])
        return bool(e) and not self.db.value('SELECT 1 FROM session WHERE work = ? AND id > ? AND started_at >= ?', w['id'], failed[-1]['at'], e['handled_at'] or self.t) and self.too_often(w)

    def check_failures(self, w):
        return self.db.all("SELECT agent FROM session WHERE work = ? AND id > ? AND task = 'check' AND head IS ? AND ending IN ('lost', 'quiet', 'late', 'failed')", w['id'], w['fresh_from'], w['head'])

    def trouble(self):
        for e in self.db.all("SELECT e.project, count(*) AS n FROM event e JOIN project p ON p.id = e.project WHERE p.state = 'on' AND e.handled_at IS NULL AND e.tries >= ? GROUP BY e.project", TRIES):
            if self.rule('helpless'):
                self.ask(f'helpless:manage:{e["project"]}', 'helpless', e['project'], f'The manager found no answer to {e["n"]} of its messages.', f'It failed {TRIES} times. Everything else goes on.',
                         [TRY, {'text': 'Leave it', 'then': 'Nothing is done about it. The issue stays open.', 'do': 'leave'}], 0, 'After a day the manager tries again.')
        self.db.write("UPDATE event SET handled_at = ? WHERE handled_at IS NULL AND session IS NULL AND kind IN ('tries', 'blocked', 'cannot')", self.t)      # of an earlier version: it is told anew below
        for e in self.db.all("SELECT * FROM event WHERE kind = 'failed' AND handled_at IS NULL AND session IS NULL AND (tries >= 2 OR at <= ?)", self.t - PATIENCE) if self.rule('unheard') else ():
            self.db.write('UPDATE event SET handled_at = ? WHERE id = ?', self.t, e['id'])
            self.note('The manager did not say how it goes on, so it goes on by itself.', e['project'], e['work'])
        for w in [w for p in self.projects() for w in self.works(p) if not w['held'] and not self.open_session(w['id'])]:
            failed = self.failures(w)
            if self.asks(w, failed):
                self.stuck(w, failed)
            elif failed and self.rule('each') and not self.event_of(w, failed[-1]):
                self.tell(w, failed[-1])
            else:
                self.nobody(w)

    def nobody(self, w):
        for task, name, need in self.lacks(w) if self.rule('nobody') else ():
            rests = task == 'build' and self.db.value("SELECT 1 FROM event WHERE work = ? AND kind = 'failed' AND json_extract(data, '$.lacks') IS NOT NULL", w['id'])        # the manager tried and says so: no more tries
            self.ask(f'nobody:{w["project"]}:{need}', 'nobody', w['project'], f'No agent can do this: {need}.', 'The job waits for an agent that can.', [SMALLER, DROP] if self.numbers(w) else [TRY, DROP], 0,
                     'The job rests until an agent can do it.' if rests else 'After a day the manager looks for another way.', works=[w['id']], waits=bool(rests), data={'task': task, 'name': name})

    def numbers(self, w):
        return [r[0] for r in self.db.all('SELECT number FROM work_issue WHERE work = ? ORDER BY number', w['id'])]

    def stuck(self, w, failed):
        if w['repairs']:
            options, advice, quiet = [{**TRY, 'text': 'Start again from zero'}, STOP], 0, 'After a day it starts again from zero.'
        else:
            before = self.answered(w)
            options, advice = [SMALLER, DROP], int(before > 0)
            quiet = 'After a day it is dropped; the issue stays open.' if advice else 'After a day the manager makes it smaller.'
        text, why = f'"{w["title"]}" failed again and again.', 'The manager tried other ways, and they did not help.'
        said = (self.event_of(w, failed[-1]) or {'data': '{}'})['data']
        if said := json.loads(said).get('because'):
            why = f'The manager says: {said}'
        if failed[-1]['cause'] == 'lacks something':
            names = self.db.value("SELECT group_concat(json_extract(m.value, '$.name'), '; ') FROM json_each((SELECT data FROM event WHERE project = ? AND key = ?), '$.missing') m", w['project'], f'failed:{w["id"]}:{failed[-1]["id"]}')
            text, why = f'"{w["title"]}" cannot go on: its builders lack something.', (f'Missing: {names}. ' if names else '') + why
        numbers = self.numbers(w)          # one question for all pieces of an issue
        self.ask(f'stuck:{w["project"]}:{numbers[0]}' if numbers else f'stuck:{w["id"]}', 'stuck', w['project'], text, why, options, advice, quiet, works=[w['id']],
                 after=self.db.setting('advice_minutes', 60) * 60 if self.rule('soon') and (self.followed(w) < 2 or not self.rule('twice')) else DAY)

    def followed(self, w):
        """How often the advice was followed for this work or its issues since something of them was merged. What the person took back does not count."""
        return self.db.value('''WITH near AS (SELECT ?1 AS work UNION SELECT o.work FROM work_issue i JOIN work_issue o ON o.project = i.project AND o.number = i.number WHERE i.work = ?1)
            SELECT count(DISTINCT q.id) FROM question q JOIN question_work x ON x.question = q.id WHERE q.kind = 'stuck' AND q.how = 'default' AND json_extract(q.data, '$.later') IS NULL AND x.work IN near
                AND q.ended_at > coalesce((SELECT max(ended_at) FROM effect WHERE kind = 'merge' AND state = 'done' AND work IN near), -1)''', w['id'])

    def answered(self, w):
        """How often the person already decided about a job for the same issues."""
        return self.db.value('''SELECT count(DISTINCT q.id) FROM question q JOIN question_work x ON x.question = q.id JOIN work_issue i ON i.work = x.work
            WHERE q.kind = 'stuck' AND q.how IN ('answered', 'default') AND (i.project, i.number) IN (SELECT project, number FROM work_issue WHERE work = ?)''', w['id'])

    def state(self, e):
        """What the manager must know about a job that failed, as it is now. Until its session runs the Mac may still add an answer; the machine keeps the first command it takes."""
        w = self.db.row('SELECT * FROM work WHERE id = ?', e['work'])
        return {**json.loads(e['data']), 'tries': self.tries(w), 'findings': self.findings(w, w['fresh_from'], 3000), 'commit': w['head'], 'may_be_overruled': self.may_be_overruled(w), 'may_be_dropped': not w['repairs'], 'owner_is_next': self.too_often(w),
                **({'mac_build': mac_said(self.db, w['id'], w['head']) or 'not known'} if w['head'] and 'mac' in json.loads(w['checks']) else {})}

    def tries(self, w):
        """Who tried since the last fresh start, and how each try ended."""
        said = reasons(self.db, w['id'])
        return [{'by': s['name'], 'did': s['about'] or s['task'], 'commit': s['made'], 'ended': said.get(s['id']) or ENDED.get(s['ending']) or ('it handed in a commit' if s['made'] else 'GitHub did not take its result')} for s in self.db.all(
            '''SELECT s.*, a.name FROM session s JOIN agent a ON a.id = s.agent WHERE s.work = ? AND s.id > ? AND s.ended_at IS NOT NULL
               AND (s.ending IN ('lost', 'quiet', 'late', 'failed') OR s.task = 'build' AND s.ending = 'done') ORDER BY s.id''', w['id'], w['fresh_from'])]

    def overruled(self, w):
        """The findings that the manager took back: {check, head, finding, why}."""
        return [json.loads(r[0]) for r in self.db.all('SELECT data FROM event WHERE project = ? AND key > ? AND key < ? ORDER BY id', w['project'], f'overruled:{w["id"]}:', f'overruled:{w["id"]};')]

    def may_be_overruled(self, w):
        """Checks that sent back this commit and that the manager may overrule: only an agent's opinion, never about security, and not more than twice for each check of a work."""
        found = [r[0] for r in self.db.all("SELECT name FROM verdict WHERE work = ? AND head = ? AND NOT passed AND counts AND name NOT IN ('test', 'mac', 'security')", w['id'], w['head'])] if self.rule('overrule') else []
        before = [o['check'] for o in self.overruled(w)] if found else []
        return [n for n in found if before.count(n) < 2]

    def findings(self, w, since=-1, most=12000):
        """Everything that was sent back: which commit, by which check, and why."""
        out = [dict(f) for f in self.db.all('SELECT v.head AS "commit", v.name AS "check", substr(v.finding, 1, ?) AS finding FROM verdict v WHERE v.work = ? AND v.session > ? AND NOT v.passed ORDER BY v.session', most, w['id'], since)]
        for f in self.db.all("SELECT * FROM public WHERE work = ? AND after > ? AND state = 'failed' ORDER BY after", w['id'], since):
            failed = json.loads(f['failed'])
            out.append({'commit': f['head'], 'check': 'mac', 'finding': failed['mac'][:most]} if isinstance(failed, dict) else {'commit': f['head'], 'check': 'public', 'finding': 'These checks on GitHub failed: ' + ', '.join(failed)})
        return out

    # ---- questions for the person

    def ask(self, cause, kind, project, text, why, options, advice, quiet, works=(), rings=False, final=False, waits=False, data=None, after=DAY):
        """One cause, one question. `waits`: no answer is assumed. `after`: so many seconds until the advice is followed."""
        if not self.rule('one cause') and works:
            cause = f'{cause}:{works[0]}'
        q = self.db.value('SELECT id FROM question WHERE cause = ? AND ended_at IS NULL', cause)
        if q is None:
            quiet = quiet.replace('After a day', f'After {long(after)}')
            q = self.db.add('question', project=project, kind=kind, cause=cause, text=text, why=why, options=options, advice=advice, quiet=quiet, rings=int(rings),
                            final=int(final), default_at=None if waits or final or not self.rule('default') else self.t + after, data=data or {}, asked_at=self.t)
        for w in works:
            self.db.write('INSERT OR IGNORE INTO question_work VALUES (?, ?)', q, w)
        return q

    def asked_lately(self, cause):
        """'Not now' holds for a day."""
        return self.db.value('SELECT 1 FROM question WHERE cause = ?1 AND how IS NOT \'withdrawn\' AND coalesce(ended_at, ?2) > ?2 - 86400', cause, self.t)

    def questions(self):
        for q in self.db.all('SELECT * FROM question WHERE ended_at IS NULL'):
            if self.rule('withdraw') and not self.matters(q):
                self.db.write("UPDATE question SET ended_at = ?, how = 'withdrawn' WHERE id = ?", self.t, q['id'])
            elif q['default_at'] is not None and self.t >= q['default_at']:
                self.settle(q, 'default', q['advice'])

    def matters(self, q):
        db, data = self.db, json.loads(q['data'])
        if q['kind'] in ('stuck', 'nobody', 'strange', 'mac'):
            works = db.all('SELECT w.* FROM question_work x JOIN work w ON w.id = x.work WHERE x.question = ? AND w.merged IS NULL AND w.dropped IS NULL', q['id'])
            if q['kind'] == 'stuck':
                works = [w for w in works if self.asks(w, self.failures(w))]       # an earlier version asked sooner
            if q['kind'] == 'mac':             # the answer came after all
                works = [w for w in works if not db.value("SELECT 1 FROM event WHERE work = ? AND kind = 'mac said' AND at > ? AND json_extract(data, '$.head') = ?", w['id'], q['asked_at'], w['head'])]
            return any((q['kind'] not in ('stuck', 'mac') or w['strange'] is None) if q['kind'] != 'nobody' else any(name == data['name'] for _, name, _ in self.lacks(w)) for w in works)
        if q['kind'] == 'github':
            return db.value('SELECT synced_at FROM project WHERE id = ?', data['project']) <= q['asked_at']
        if q['kind'] == 'signed out':
            return db.value('SELECT state FROM model WHERE name = ?', data['model']) == 'signed out'
        if q['kind'] == 'machine' and 'charger_w' in data:
            state = json.loads(db.value('SELECT power FROM machine WHERE id = ?', data['machine']) or 'null')
            return bool(state) and state.get('charger_w') == data['charger_w'] and bool(state['sinks'] or state['level'] != 'enough')
        if q['kind'] == 'machine':
            return bool(db.value('SELECT 1 FROM machine WHERE id = ? AND (NOT up OR disk >= ?)', data['machine'], FULL))
        if q['kind'] in ('manager', 'missing'):
            return bool(db.value('SELECT 1 FROM issue WHERE project = ? AND number = ? AND open AND trusted', q['project'], data['number']))
        if q['kind'] == 'down':
            return db.value('SELECT state FROM release WHERE project = ? ORDER BY id DESC LIMIT 1', q['project']) == 'failed'
        if q['kind'] == 'break-in':
            return db.value('SELECT state FROM project WHERE id = ?', q['project']) == 'stopped'
        if q['cause'].startswith('helpless:manage'):
            return bool(db.value('SELECT 1 FROM event WHERE project = ? AND handled_at IS NULL AND tries >= ?', q['project'], TRIES))
        return db.value('SELECT state FROM project WHERE id = ?', q['project']) == 'on'

    def settle(self, q, how, choice):
        db, option = self.db, json.loads(q['options'])[choice]
        db.write('UPDATE question SET ended_at = ?, how = ?, choice = ? WHERE id = ?', self.t, how, choice, q['id'])
        self.note(f'{f"No answer for {long(self.t - q["asked_at"])}, so I followed the advice" if how == "default" else "You answered"}: {q["text"]} {option["text"]}.', q['project'])
        works = db.all('SELECT w.* FROM question_work x JOIN work w ON w.id = x.work WHERE x.question = ? AND w.merged IS NULL AND w.dropped IS NULL', q['id'])
        self.follow(q, option, how, choice, works)

    def take_back(self, q, choice):
        """The person sees what was decided without them and wants the other thing. What was merged meanwhile stays."""
        db, option = self.db, json.loads(q['options'])[choice]
        db.write('UPDATE question SET data = json_set(data, ?, ?) WHERE id = ?', '$.later', choice, q['id'])       # a question ends once, so what it was stays
        self.note(f'You took it back: {q["text"]} {option["text"]}.', q['project'])
        for e in db.all("SELECT * FROM event WHERE project = ? AND handled_at IS NULL AND (key LIKE 'split:' || ? || ':%' OR key LIKE 'again:' || ? || ':%')", q['project'], q['id'], q['id']):
            s = e['session'] and db.row('SELECT * FROM session WHERE id = ? AND ended_at IS NULL', e['session'])
            if s:
                self.end(s, 'dropped')         # it plans what nobody wants any more
            db.write('UPDATE event SET handled_at = ? WHERE id = ?', self.t, e['id'])
        works = db.all('SELECT w.* FROM question_work x JOIN work w ON w.id = x.work WHERE x.question = ? AND w.merged IS NULL', q['id'])
        numbers = {(w['project'], n) for w in works for n in self.numbers(w)}
        new = [w for w in db.all('SELECT * FROM work WHERE made_at >= ? AND merged IS NULL AND dropped IS NULL', q['ended_at']) if numbers & {(w['project'], n) for n in self.numbers(w)}]
        self.follow(q, option, 'answered', choice, works + [w for w in new if w['id'] not in {x['id'] for x in works}])

    def follow(self, q, option, how, choice, works):
        db, data, do = self.db, json.loads(q['data']), option.get('do')
        if q['kind'] == 'manager':
            self.wake(q['project'], 'answer', f'answer:{q["id"]}', number=data['number'], data={'question': q['id'], 'how': how, 'choice': choice, 'text': option['text']})
        elif do in ('split', 'again', 'drop'):
            for w in works:
                why = {'split': 'it is made smaller', 'again': 'it starts again', 'drop': 'you chose to'}[do]
                if not w['dropped'] and not self.drop(w, why):              # a merge is on its way: as soon as that is answered
                    db.write('UPDATE work SET stop = ? WHERE id = ?', why, w['id'])
                for n in self.numbers(w) if do != 'drop' else ():
                    self.wake(q['project'], do, f'{do}:{q["id"]}:{w["id"]}:{n}', number=n, data={'was': w['title'], 'others': [r[0] for r in db.all('''SELECT o.title FROM work o JOIN work_issue x ON x.work = o.id
                        WHERE x.project = ? AND x.number = ? AND o.id <> ? AND o.dropped IS NULL ORDER BY o.id''', w['project'], n, w['id'])]})      # these parts stay: only the dropped one is planned again
        elif do == 'more':
            self.wake(q['project'], 'missing', f'missing:{q["id"]}', number=data['number'], data={'missing': data['missing']})
        elif do == 'try':
            last = db.value('SELECT coalesce(max(id), 0) FROM session')
            for w in works:
                db.write('UPDATE work SET fresh_from = ? WHERE id = ?', last, w['id'])
                if q['kind'] == 'mac':
                    self.build_again(w, f'again:question:{q["id"]}:{w["id"]}')
            if q['kind'] == 'helpless':
                db.write('UPDATE event SET tries = 0 WHERE project = ? AND handled_at IS NULL AND tries >= ?', q['project'], TRIES)
        elif do == 'leave':
            db.write('UPDATE event SET handled_at = ? WHERE project = ? AND handled_at IS NULL AND tries >= ?', self.t, q['project'], TRIES)
        elif do == 'stop':
            db.write("UPDATE project SET state = 'stopped' WHERE id = ?", q['project'])
            self.turned(False, 'as an answer', q['project'])
        elif do == 'signed in':
            db.write("UPDATE model SET state = 'ok', until = NULL, since = ? WHERE name = ?", self.t, data['model'])
            self.model_is(data['model'], 'ok')
        elif do in ('new', 'back'):
            self.release(db.row('SELECT * FROM project WHERE id = ?', q['project']), do)
        elif do == 'open':
            db.write("UPDATE project SET state = 'on' WHERE id = ?", q['project'])
            self.turned(True, 'as an answer', q['project'])
            db.add('effect', key=f'unlock:{q["id"]}', project=q['project'], kind='unlock', data={}, made_at=self.t)

    # ---- releases

    def releases(self):
        for p in self.projects():
            if p['ship'] == 'merge':
                continue
            last = self.db.row('SELECT * FROM release WHERE project = ? ORDER BY id DESC LIMIT 1', p['id'])
            if last and last['state'] == 'running':
                if self.t <= last['deadline']:
                    continue
                self.db.write("UPDATE release SET state = 'failed', ended_at = ? WHERE id = ?", self.t, last['id'])
                last = self.db.row('SELECT * FROM release WHERE id = ?', last['id'])
            ready = self.repaired(p)       # the repair starts at once, also while the old version is on its way back
            if last and last['state'] == 'failed' and p['live']:
                if last['kind'] == 'new' and self.rule('back'):
                    self.release(p, 'back')
                elif self.rule('down'):
                    self.ask(f'down:{p["id"]}:{last["id"]}', 'down', p['id'], f'{p["name"]} does not work for its users.', 'The release failed and the old version did not come back.',
                             [{'text': 'Try the old version again', 'then': 'Forge puts it back once more.', 'do': 'back'}, {'text': 'Release the newest version', 'then': 'Forge releases what is on the main branch.', 'do': 'new'}],
                             0, 'Releases stay stopped. After a day Forge tries once more.', rings=True)
                continue
            if ready and self.checked(p) and self.waiting(p):
                self.release(p, 'new')

    def waiting(self, p):
        return self.db.all('''SELECT id FROM work w WHERE project = ? AND merged IS NOT NULL
            AND NOT EXISTS (SELECT 1 FROM shipped_in x JOIN release r ON r.id = x.release WHERE x.work = w.id AND r.state = 'succeeded')''', p['id'])

    def release(self, p, kind):
        r = self.db.add('release', project=p['id'], kind=kind, target=p['tip'] if kind == 'new' else p['live'], started_at=self.t, deadline=self.t + RELEASE_TIME)
        if kind == 'new':
            for w in self.waiting(p):
                self.db.add('shipped_in', work=w['id'], release=r)

    def repaired(self, p):
        """After a failed release the next one waits for its repair."""
        failed = self.db.all("SELECT id FROM release WHERE project = ? AND kind = 'new' AND id > coalesce((SELECT max(id) FROM release WHERE project = ? AND kind = 'new' AND state = 'succeeded'), 0) ORDER BY id DESC", p['id'], p['id'])
        if not failed or not self.rule('repair'):
            return True
        last = failed[0]['id']
        work = self.db.row('SELECT * FROM work WHERE release = ? AND dropped IS NULL', last)
        if work:
            return bool(work['merged'])
        if self.db.value("SELECT 1 FROM work WHERE project = ? AND repairs = 'release' AND merged IS NULL AND dropped IS NULL", p['id']):
            return False
        if len(failed) % 3 == 0 and self.rule('thrice'):
            cause = f'releases:{p["id"]}:{last}'
            if not self.db.value("SELECT 1 FROM question WHERE cause = ? AND how IN ('answered', 'default')", cause):      # a withdrawn one is asked again
                self.ask(cause, 'releases', p['id'], f'{len(failed)} releases of {p["name"]} failed in a row.', 'The repairs so far did not help.',
                         [{**TRY, 'text': 'Try one more repair'}, STOP], 0, 'After a day Forge tries one more repair.')
                return False
        self.repair(p, 'release', f'release:{last}', 'Repair the failed release', 'The newest version did not start.', last)
        return False

    def checked(self, p):
        """The main branch as it is now was tested: as the result of a merge, or by itself."""
        return self.db.value('''SELECT 1 FROM work w JOIN effect e ON e.work = w.id AND e.kind = 'merge' AND e.state = 'done'
            WHERE w.project = ? AND w.merged = ? AND w.merged_on = json_extract(e.data, '$.tip')''', p['id'], p['tip']) or self.trials(p['id'], '', p['tip']) == 'passed'

    # ---- merging

    def merges(self):
        for p in self.projects():
            if self.db.value("SELECT 1 FROM effect WHERE project = ? AND kind = 'merge' AND state = 'open'", p['id']):
                continue
            first = self.in_line(p)
            w = min((w for w in self.works(p, 'dock') if not w['held'] and not self.refused_lately(w, p) and (not first or w['id'] == first or w['urgent'])), key=lambda w: (-w['urgent'], w['rank'], w['id']), default=None)
            if w:
                n = self.db.value("SELECT count(*) FROM effect WHERE work = ? AND kind = 'merge'", w['id'])
                self.db.add('effect', key=f'merge:{w["id"]}:{n}', project=p['id'], work=w['id'], kind='merge', data={'head': w['head'], 'tip': p['tip']}, made_at=self.t)

    def in_line(self, p):
        """The one that was brought up to date and is being checked again. If another were merged now, all of that would be for nothing."""
        if 'mac' not in json.loads(p['checks']) or not self.rule('line'):
            return None
        return next((w['id'] for w in self.works(p, 'inspection', 'dock') if not w['held'] and w['built_on'] == p['tip'] and self.db.value(
            "SELECT 1 FROM effect WHERE work = ? AND kind = 'update' AND state = 'done' AND json_extract(data, '$.tip') = ? AND ended_at > ?", w['id'], p['tip'], self.t - LINE)), None)

    def updates(self):
        """A Mac build says something about one commit alone. So when the main branch moved, the next to merge gets a new commit on top of it."""
        for p in self.projects():
            if 'mac' not in json.loads(p['checks']) or self.db.value("SELECT 1 FROM effect WHERE project = ? AND kind IN ('merge', 'update') AND state = 'open'", p['id']):
                continue
            able = [w for w in self.works(p, 'inspection') if not w['held'] and w['built_on'] != p['tip'] and not self.open_session(w['id'])
                    and not set(self.left(p, w)) - {'mac', 'simulator'} and not self.refused_lately(w, p, 'update')]
            able.sort(key=lambda w: (-w['urgent'], w['rank'], w['id']))
            for w in able[:1] if able and (able[0]['urgent'] or not self.in_line(p)) else ():
                n = self.db.value("SELECT count(*) FROM effect WHERE work = ? AND kind = 'update'", w['id'])
                self.db.add('effect', key=f'update:{w["id"]}:{n}', project=p['id'], work=w['id'], kind='update', data={'head': w['head'], 'tip': p['tip']}, made_at=self.t)

    def left(self, p, w):
        """The checks that this commit still needs, the longest last. The iPhone tester uses the app that the Mac build made."""
        names = sorted(json.loads(w['checks']), key=lambda n: (n == 'simulator', n == 'mac'))
        return [n for n in names if n == 'test' and self.trials(p['id'], w['head'], p['tip']) != 'passed'
                or n != 'test' and not self.db.value('SELECT 1 FROM verdict WHERE work = ? AND head = ? AND name = ?', w['id'], w['head'], n)]

    def refused_lately(self, w, p, kind='merge'):
        """Asking again at once gets the same answer; the reason is often on its way as a fact."""
        no = self.db.row("SELECT count(*) AS n, max(ended_at) AS last FROM effect WHERE work = ? AND kind = ? AND state = 'refused' AND json_extract(data, '$.head') = ? AND json_extract(data, '$.tip') = ?",
                         w['id'], kind, w['head'], p['tip'])
        return no['n'] and self.t - no['last'] < 60 * 4 ** (no['n'] - 1)

    # ---- the rest of the outside world

    def outside(self):
        db = self.db
        for p in self.projects():
            if self.rule('sync') and self.t - p['synced_at'] > SYNC and not db.value("SELECT 1 FROM effect WHERE project = ? AND kind = 'sync' AND state = 'open'", p['id']):
                db.add('effect', key=f'sync:{p["id"]}:{db.value("SELECT coalesce(max(id), 0) + 1 FROM effect")}', project=p['id'], kind='sync', data={}, made_at=self.t)
            for i in db.all('''SELECT number, version, (SELECT max(work) FROM work_issue x WHERE x.project = i.project AND x.number = i.number) AS last,
                    EXISTS (SELECT 1 FROM work_issue x JOIN stage g ON g.work = x.work WHERE x.project = i.project AND x.number = i.number AND g.stage = 'dock') AS dock FROM issue i WHERE project = ? AND open AND trusted
                    AND NOT EXISTS (SELECT 1 FROM work_issue x JOIN work w ON w.id = x.work WHERE x.project = i.project AND x.number = i.number AND w.merged IS NULL AND w.dropped IS NULL)
                    AND EXISTS (SELECT 1 FROM work_issue x JOIN work w ON w.id = x.work WHERE x.project = i.project AND x.number = i.number AND w.merged IS NOT NULL)
                    AND NOT EXISTS (SELECT 1 FROM event e WHERE e.project = i.project AND e.number = i.number AND e.handled_at IS NULL)
                    AND NOT EXISTS (SELECT 1 FROM question q WHERE q.project = i.project AND q.kind IN ('manager', 'missing') AND q.ended_at IS NULL AND json_extract(q.data, '$.number') = i.number)''', p['id']):
                key = f'merged:{i["number"]}:{i["last"]}'
                asked = db.row('SELECT s.ending FROM event e LEFT JOIN session s ON s.id = e.session WHERE e.project = ? AND e.key = ?', p['id'], key)
                if self.rule('whole') and not asked:       # at once, so that a missing part is not planned only after a release
                    self.wake(p['id'], 'merged', key, number=i['number'], data={'merged': self.merged(p, i['number'])})
                elif not i['dock'] and (not self.rule('whole') or asked['ending'] == 'done'):
                    db.write('INSERT OR IGNORE INTO effect (key, project, kind, data, made_at) VALUES (?, ?, ?, ?, ?)',
                             f'close:{p["id"]}:{i["number"]}:{i["version"]}', p['id'], 'close', json.dumps({'number': i['number'], 'version': i['version']}), self.t)
            for w in db.all('''SELECT id, dropped FROM work w WHERE project = ? AND dropped IS NOT NULL AND strange IS NULL
                    AND EXISTS (SELECT 1 FROM effect WHERE work = w.id AND kind = 'publish' AND state = 'done')
                    AND NOT EXISTS (SELECT 1 FROM effect WHERE work = w.id AND (kind = 'close' OR state = 'open'))''', p['id']) if self.rule('leftover') else ():
                why = 'the owner chose to give it up' if w['dropped'] == 'you chose to' else w['dropped']
                db.add('effect', key=f'close:work:{w["id"]}', project=p['id'], work=w['id'], kind='close', made_at=self.t, data={'text': f'Forge closes this pull request: {why}. The branch stays.'})
        for m in db.all('SELECT * FROM machine'):
            if self.rule('clean') and m['up'] and m['disk'] >= CLEAN and not db.value("SELECT 1 FROM effect WHERE kind = 'clean' AND state = 'open' AND json_extract(data, '$.machine') = ?", m['name']):
                works = [r[0] for r in db.all('''SELECT DISTINCT w.id FROM work w JOIN session s ON s.work = w.id WHERE s.machine = ? AND (w.merged IS NOT NULL OR w.dropped IS NOT NULL)
                    AND NOT EXISTS (SELECT 1 FROM session o WHERE o.work = w.id AND o.released_at IS NULL)
                    AND NOT EXISTS (SELECT 1 FROM effect o WHERE o.work = w.id AND o.kind = 'publish' AND o.state = 'open')
                    AND w.id NOT IN (SELECT j.value FROM effect e, json_each(e.data, '$.works') j WHERE e.kind = 'clean' AND json_extract(e.data, '$.machine') = ?)''', m['id'], m['name'])]
                if works:
                    db.add('effect', key=f'clean:{m["id"]}:{db.value("SELECT coalesce(max(id), 0) + 1 FROM effect")}', kind='clean', made_at=self.t, data={'machine': m['name'], 'works': works,
                        'results': [r[0] for r in db.all("SELECT fence FROM session WHERE machine = ? AND task = 'build' AND work IN (SELECT value FROM json_each(?)) ORDER BY id", m['id'], json.dumps(works))]})      # GitHub answered or nobody asked: these may go too
            if self.rule('signed out') and (m['down_at'] is not None and self.t - m['down_at'] > DAY / 2 or m['up'] and m['disk'] >= FULL):
                cause, what = (f'machine:{m["id"]}:{m["down_at"]}', 'is off') if not m['up'] else (f'disk:{m["id"]}', 'has no room left on its disk')
                if not self.asked_lately(cause):
                    self.ask(cause, 'machine', None, f'The machine {m["name"]} {what}.', 'Work that needs it waits.' if not m['up'] else 'Only unfinished work is left on it, and that is never removed.',
                             [{'text': 'I will take care of it', 'then': 'Work goes on by itself afterwards.'}, {'text': 'Leave it', 'then': 'That work keeps waiting.'}], 0, 'That work waits. The rest goes on.', waits=True, data={'machine': m['id']})
            self.weak(m)
        for m in db.all("SELECT * FROM model WHERE state = 'signed out'"):
            cause = f'signed out:{m["name"]}:{m["since"]}'
            if self.rule('signed out') and not self.asked_lately(cause):
                self.ask(cause, 'signed out', None, f'{m["name"]} needs you to sign in again.', 'Its agents wait. The others go on.',
                         [{'text': 'I signed in', 'then': 'Its agents go on.', 'do': 'signed in'}, {'text': 'Not now', 'then': 'Its agents wait until you do.'}], 0, 'Its agents wait. The others go on.', waits=True, data={'model': m['name']})

    def merged(self, p, number):
        """What was built for one issue, in the words of its manager and of its builder."""
        return [{'work': w['id'], 'title': w['title'], 'why': w['why'][:1500], 'changes': (w['did'] or '')[:1500]} for w in self.db.all('''SELECT w.id, w.title, w.why,
            (SELECT json_extract(e.data, '$.text') FROM effect e WHERE e.work = w.id AND e.kind = 'publish' AND e.state = 'done' ORDER BY e.id DESC LIMIT 1) AS did
            FROM work w JOIN work_issue x ON x.work = w.id WHERE x.project = ? AND x.number = ? AND w.merged IS NOT NULL ORDER BY w.id DESC LIMIT 12''', p['id'], number)]

    def weak(self, m):
        """The battery sinks although everything looks connected. Said once for each charger, a day long, also when the question went away in between."""
        state = json.loads(m['power'] or 'null')
        found = state and 'on' not in state and self.t - state['at'] <= power.STALE and power.warning(state)
        if not found:
            return
        gives, uses, hours = found['charger_w'], found['used_w'], (found['empty_at'] - self.t) / 3600
        cause = f'power:{m["id"]}:{gives}'
        if self.db.value('SELECT 1 FROM question WHERE cause = ?1 AND coalesce(ended_at, ?2) > ?2 - 86400', cause, self.t):
            return
        text = 'The computer is not connected to power.' if gives == 0 else f'The charger gives {gives:.0f} W and the work needs about {uses:.0f}.' if gives and uses and uses > gives else 'The charger gives less than the work needs.'
        lasts = 'less than an hour' if hours < 1 else f'about {hours:.0f} hour' + ('s' if round(hours) != 1 else '')
        self.ask(cause, 'machine', None, f'{text} The battery lasts {lasts}. Please connect {"a charger" if gives == 0 else "a stronger one"}.',
                 'From 30% on Forge does one heavy job at a time, and before the battery is empty everybody stops and keeps their work.',
                 [{'text': 'I will take care of it', 'then': 'Work goes on by itself afterwards.'}, {'text': 'Leave it', 'then': 'Forge does less when the battery gets low.'}], 0, 'Forge does less when the battery gets low.',
                 waits=True, data={'machine': m['id'], 'charger_w': gives})

    # ---- who does what next

    def awake(self, a):
        """This agent could work now, if it had nothing else to do."""
        return any(self.machines[m]['up'] for m in self.places[a['id']]) and (a['model'] is None or a['state'] == 'ok' or (a['state'] == 'limit' and self.t >= a['until']))

    def here(self, agents):
        """Those who are awake; when nobody is, all of them, so that the answer says what is missing."""
        return [a for a in agents if self.awake(a)] or list(agents)

    def crew(self, project, role):
        """Everybody with this role who may work here and for whom there is a machine, switched on or not."""
        return [a for a in self.agents if a['role'] == role and (project, a['id']) in self.may and self.places[a['id']]]

    def able(self, w, name=None):
        """Everybody who may do the next turn of this work, reachable or not."""
        if name is None:
            needs = set(json.loads(w['needs']))
            return [a for a in self.crew(w['project'], 'builder') if needs <= a['can']]
        crew = self.crew(w['project'], name)
        by = self.db.value("SELECT a.model FROM session s JOIN agent a ON a.id = s.agent WHERE s.work = ? AND s.task = 'build' AND s.ending = 'done' ORDER BY s.id DESC LIMIT 1", w['id'])
        return [a for a in crew if a['model'] != by] or crew if name != 'test' else crew

    def lacks(self, w):
        out = [] if self.able(w) else [('build', '', ', '.join(json.loads(w['needs'])) or 'building')]
        return out + [('check', n, f'the {n} check') for n in json.loads(w['checks']) if not self.crew(w['project'], n)]

    def builders(self, w):
        """Best first, and whether it goes on where the last one stopped. After a failure the manager says who. If it did not, a job returns to its builder, and after the second failure somebody else takes over."""
        able = self.here(self.able(w))
        past = self.db.all("SELECT s.id, s.agent, a.model FROM session s JOIN agent a ON a.id = s.agent WHERE s.work = ? AND s.id > ? AND s.task = 'build' ORDER BY s.id DESC", w['id'], w['fresh_from'])
        wish = [a for a in able if a['id'] == w['wish']]
        if wish and w['wish_by'] == 'person':
            return wish, bool(past)
        if not past:
            return sorted(able, key=lambda a: a['id'] != w['wish']), False
        failed, last, used = self.failures(w), past[0], {r['agent'] for r in past}
        lacked = {r['agent'] for r in past if any(f['id'] == f's{r["id"]}' and f['cause'] == 'lacks something' for f in failed)}
        second = sum(f['builder'] for f in failed) >= 2 and self.rule('other')
        if wish and self.decided(w, failed):
            return sorted(able, key=lambda a: (a['id'] != w['wish'], a['id'] in lacked, a['id'] in used)), w['wish'] == last['agent'] or not second
        if last['agent'] in lacked:
            return sorted(able, key=lambda a: (a['id'] in lacked, a['id'] in used)), not second
        if second:
            others = [a for a in able if a['id'] != last['agent']] or able
            return sorted(others, key=lambda a: (a['model'] == last['model'], a['id'] in used)), False
        return sorted(able, key=lambda a: (a['id'] != last['agent'], a['model'] != last['model'])), True

    def decided(self, w, failed):
        """Whether the manager said how it goes on after the newest failure."""
        e = failed and self.event_of(w, failed[-1])
        return bool(e) and e['handled_at'] is not None and e['ending'] == 'done'

    def from_last(self, w, goes_on):
        """Whether the next builder begins at the last commit. Only one that failed its tests is put aside, when somebody else takes over."""
        if goes_on or not w['head']:
            return goes_on
        if self.decided(w, self.failures(w)) or not w['repairs'] and not self.db.value("SELECT 1 FROM session WHERE work = ? AND id > ? AND task = 'build'", w['id'], w['fresh_from']):
            return True                    # the manager gave it new tries
        return self.rule('sound') and self.db.value("SELECT 1 FROM trial WHERE project = ? AND head = ? AND result = 'passed'", w['project'], w['head']) \
            and not self.db.value("SELECT 1 FROM verdict WHERE work = ? AND head = ? AND name = 'test' AND NOT passed", w['id'], w['head'])

    def rests(self, w):
        """It was sent back and nobody repairs it yet, so what the Mac says about the same commit still reaches the next builder."""
        return w['strange'] is None and not self.open_session(w['id']) and not self.db.value("SELECT 1 FROM public WHERE work = ? AND head = ? AND state = 'failed'", w['id'], w['head']) \
            and not self.db.value("SELECT 1 FROM effect WHERE work = ? AND kind IN ('publish', 'update', 'again') AND state = 'open'", w['id'])

    def turns(self):
        """Every job that could start now, the most important first: (order, task, project, work, about, head, agents, goes on)."""
        db, out, self.kept, self.soon, self.rest = self.db, [], {}, [], {}
        for p in self.projects():
            asked = {r[0] for r in db.all("SELECT cause FROM question WHERE project = ? AND kind = 'helpless' AND ended_at IS NULL", p['id'])}
            waiting = db.row('''SELECT min(at) AS first, max(at) AS last, count(CASE WHEN at > ? - 60 THEN 1 END) AS n, max(kind = 'failed' AND json_extract(data, '$.cause') IS NOT 'machine') AS urgent FROM event WHERE project = ? AND handled_at IS NULL AND tries < ?''',
                             self.t, p['id'], TRIES if self.rule('alone') else 9e9)
            if waiting['first'] is not None and (waiting['n'] == 1 or waiting['urgent'] or self.t - waiting['last'] >= SOONEST or self.t - waiting['first'] >= 5 * SOONEST) and self.again(p, 'manage', asked):
                out.append(((0, p['rank'], 0, waiting['first']), 'manage', p, None, '', None, [a for a in self.agents if a['manages'] == p['id']], False))
            for scan in json.loads(p['scans']):
                last = db.row("SELECT * FROM session WHERE project = ? AND about = ? AND task = 'scan' ORDER BY id DESC LIMIT 1", p['id'], scan['name'])
                if not last or (last['ended_at'] is not None and self.t - last['started_at'] >= (scan['every'] if last['ending'] == 'done' else min(3600, scan['every']))):
                    out.append(((1, p['rank'], 0, self.t), 'scan', p, None, scan['name'], None, self.here(self.crew(p['id'], 'watch')), False))
            out += self.packages(p)
            main, unsure, retest = self.trials(p['id'], '', p['tip']), self.unsure(p), []
            ask_main = not unsure and not self.checked(p)
            for w in self.works(p):
                if w['held'] or self.open_session(w['id']):
                    if w['strange'] is not None:
                        self.rest[w['id']] = 'strange branch'
                    continue
                if w['stage'] == 'dock':
                    self.rest[w['id']] = 'in line'         # `merges` takes one after the other
                    continue
                if w['after'] and not db.value('SELECT merged FROM work WHERE id = ?', w['after']):
                    self.rest[w['id']] = 'earlier job'
                    continue
                since = db.value('SELECT max(ended_at) FROM session WHERE work = ?', w['id']) or w['made_at']
                up = int((self.t - w['made_at']) // DAY) if self.rule('aging') else 0
                begun = w['stage'] != 'waiting' or up          # to finish is worth more than to begin, but nobody waits for ever
                order = (0 if w['urgent'] and self.rule('first') else 1 if begun else 2, p['rank'] - up, w['rank'], since, w['id'])
                if w['stage'] != 'inspection':
                    agents, goes_on = self.builders(w)
                    if (last := self.waits(w)) and not (w['wish'] not in (None, last['agent']) and self.decided(w, self.failures(w))):      # the same agent goes on with its files, once the Mac is free
                        self.kept[w['id']] = why = self.workshop(p['name'], 'new')
                        first = db.value('''SELECT min(e.at) FROM event e WHERE e.work = ?1 AND e.kind = 'waits' AND e.at > coalesce((SELECT max(ended_at) FROM session WHERE work = ?1 AND task = 'build' AND ending = 'done'), -1)''', w['id'])
                        order = (*order[:3], first, w['id'])          # who waits longest goes first, however often it tried
                        same = [a for a in agents if a['id'] == last['agent']] or agents
                        out.append((order, 'build', p, w, '', last['head'], [] if why else same, True))
                        continue
                    out.append((order, 'build', p, w, '', w['head'] if self.from_last(w, goes_on) else None, agents, goes_on))
                    continue
                left = self.left(p, w)
                if not left or not set(left) - {'mac', 'simulator'} and w['built_on'] != p['tip'] and 'mac' in json.loads(w['checks']):
                    self.rest[w['id']] = 'in line'
                    continue                       # `updates` brings it up to date when it is next
                if left[0] == 'mac' and (self.builds_again(w) or self.building(w)) or left[0] == 'test' and (unsure == w['id'] or self.slowed(p, w)):
                    self.rest[w['id']] = 'mac builds' if left[0] == 'mac' else 'in line' if unsure == w['id'] else 'computer held back'
                    if left[0] == 'mac':
                        self.soon.append(self.crew(p['id'], 'mac'))      # its place is needed at any moment
                    continue
                if left[0] == 'test':
                    if self.trials(p['id'], w['head'], p['tip']) == 'failed':
                        ask_main = True            # the same tests on the main branch alone tell whose fault it is
                        self.rest[w['id']] = 'main is tested'
                        continue
                    if main == 'failed' and w['repairs'] != 'main':
                        self.rest[w['id']] = 'main is broken'
                        continue
                failed = {r['agent'] for r in self.check_failures(w)}
                agents = sorted(self.here(self.able(w, left[0])), key=lambda a: a['id'] in failed)
                turn = (order, 'check', p, w, left[0], w['head'], agents, False)
                (retest if left == ['test'] and db.value('SELECT 1 FROM trial WHERE project = ? AND head = ? AND result = ?', p['id'], w['head'], 'passed') else out).append(turn)
            retest.sort(key=lambda t: t[0])
            self.rest.update({t[3]['id']: 'in line' for t in retest[1:]})
            out += retest[:1]                                      # only the next to merge is tested again on the new main version
            if main is None and not unsure and (ask_main or db.value("SELECT 1 FROM work WHERE project = ? AND repairs = 'main' AND merged IS NULL AND dropped IS NULL", p['id'])) and not self.slowed(p, None) and self.again(p, 'check', asked):
                out.append(((0, p['rank'], 0, self.t), 'check', p, None, 'test', '', self.here(self.crew(p['id'], 'test')), False))
        return sorted(out, key=lambda t: t[0])

    def packages(self, p):
        """Install once what the main version needs, on each machine that runs its tests. Nobody waits for it: until it is there, everyone installs alone."""
        if not p['lock'] or p['lock_tip'] != p['tip'] or not self.rule('ready') or self.db.value("SELECT 1 FROM session WHERE project = ? AND task = 'ready' AND ended_at IS NULL", p['id']):
            return []
        crew = self.crew(p['id'], 'test')
        for m in sorted({m for a in crew for m in self.places[a['id']] if self.machines[m]['up']}):
            past = self.db.all("SELECT about, ending, ended_at FROM session WHERE project = ? AND machine = ? AND task = 'ready' ORDER BY id DESC LIMIT ?", p['id'], m, TRIES)
            if any(s['about'] == p['lock'] and s['ending'] == 'done' for s in past[:1]):
                continue
            bad = [s for s in past if s['about'] == p['lock'] and s['ending'] in ('lost', 'quiet', 'late', 'failed')]
            if len(bad) < TRIES and (not bad or self.t - bad[0]['ended_at'] >= 60 * 4 ** len(bad)):
                return [((1, p['rank'], 0, self.t), 'ready', p, None, p['lock'], None, [{**a, 'machine': m} for a in crew if m in self.places[a['id']]], False)]
        return []

    def again(self, p, task, asked):
        """Work of the project itself, not of one job: wait longer after each failure, and ask after the fourth."""
        db, cause = self.db, f'helpless:{task}:{p["id"]}'
        if cause in asked or db.value('SELECT 1 FROM session WHERE project = ? AND task = ? AND work IS NULL AND ended_at IS NULL', p['id'], task):
            return False
        bad = db.row('''SELECT count(*) AS n, max(ended_at) AS last FROM session WHERE project = ?1 AND task = ?2 AND work IS NULL AND ending IN ('lost', 'quiet', 'late', 'failed')
            AND id > coalesce((SELECT max(id) FROM session WHERE project = ?1 AND task = ?2 AND work IS NULL AND ending = 'done'), 0)
            AND ended_at > coalesce((SELECT max(ended_at) FROM question WHERE cause = ?3), -1)''', p['id'], task, cause)
        if task == 'check' and bad['n'] >= TRIES and self.rule('helpless'):
            self.ask(cause, 'helpless', p['id'], 'The tests of the main version do not run.', 'They stopped four times without a result.', [TRY, STOP], 0, 'After a day Forge tries again.')
            return False
        return not bad['n'] or self.t - bad['last'] >= min(3600, 60 * 4 ** min(bad['n'], 4))

    def start(self):
        """Hands the turns to the resource engine in their order, and writes down who starts where and why the others wait."""
        db = self.db
        turns = self.turns()
        self.resting()
        before = {r['turn']: r for r in db.all('SELECT * FROM waiting')}
        if not turns and not before:
            return
        names = {m['id']: m['name'] for m in self.machines.values()}
        ids = {m['name']: m['id'] for m in self.machines.values()}
        bookings = [{'id': s['id'], 'agent': s['agent'], 'machine': names[s['machine']], 'memory_mb': s['memory_mb'], 'needs': json.loads(s['needs']), 'since': s['started_at'], 's': s} for s in db.all(
            """SELECT s.id, s.agent, s.machine, s.memory_mb, s.started_at, s.ended_at, s.task, s.project, s.work, a.needs FROM session s JOIN agent a ON a.id = s.agent WHERE s.released_at IS NULL""")]
        models = [dict(m) for m in db.all('SELECT name, state, until FROM model')]
        requests, by = [], {}
        budget = db.setting('day_minutes')
        used = 0 if budget is None else db.value("""SELECT coalesce(sum(CASE WHEN s.ended_at IS NULL THEN max((?1 - s.started_at) / 60, CASE s.task WHEN 'build' THEN 40 ELSE 10 END) ELSE s.minutes END), 0)
            FROM session s JOIN agent a ON a.id = s.agent WHERE a.model IS NOT NULL AND s.started_at > ?1 - 86400""", self.t)
        spent = lambda t: budget is not None and used >= budget * (1 if t[0][0] == 0 or t[1] == 'manage' or not self.rule('keep') else .8)     # only its manager can tell that something is urgent
        wanted = {x for crew in [t[6] for t in turns] + self.soon for x in self.scarce(crew)} if self.rule('scarce') else set()
        for t in turns:
            order, task, p, w, about, head, agents, goes_on = t
            agents = [a for a in agents if not wanted & set(a['needs'])] or agents
            key = f'{task}:{w["id"] if w else p["name"]}:{about}'
            old = before.get(key)
            by[key] = t
            requests.append({'id': key, 'writes': task == 'build', 'no_room_since': old and old['no_room_since'],
                             'options': [{'agent': a['id'], 'memory_mb': a['memory_mb'], 'needs': a['needs'], 'model': a['model'], 'machine': names[a['machine']] if a['machine'] else None}
                                         for a in agents if a['model'] is None or not spent(t)]})
        ask = lambda bookings, requests: allocate.decide(self.t, self.facts, bookings, models, requests)
        for r, got in zip(requests, ask(bookings, requests)):
            t, old = by[r['id']], before.pop(r['id'], None)
            order, task, p, w, about, head, agents, goes_on = t
            why, about_what, until = got.get('code'), json.dumps(got.get('about') or {}, sort_keys=True), got.get('until')
            if got['answer'] == 'grant':
                a = next(a for a in agents if a['id'] == got['agent'])
                if a['model'] is None or not spent(t):
                    self.begin(a, ids[got['machine']], task, p, w, about, head, goes_on)
                    used += (40 if task == 'build' else 10) if a['model'] else 0     # what it will probably take
                    if old:
                        db.write('DELETE FROM waiting WHERE turn = ?', r['id'])
                        self.goes_on(r['id'])
                    continue
            if got['answer'] == 'grant' or not r['options']:
                why, about_what, until = ('day used up' if t[6] else 'nobody'), '{}', None
                if w and self.kept.get(w['id']):
                    why, about_what = 'in use', json.dumps({'thing': 'workshop'})
            no_room = old['no_room_since'] if old and old['no_room_since'] is not None else self.t if got.get('no_room') else None      # until it starts: a busy agent in between changes nothing
            if task in KEPT and (not old or (old['code'], bare(old['data'])) != (why, bare(about_what))):
                self.waits_for(r['id'], why, about_what, p['id'], w and w['id'])
            if not old:
                db.add('waiting', turn=r['id'], project=p['id'], work=w and w['id'], task=task, about=about, since=self.t, no_room_since=no_room, code=why, data=about_what, until=until)
            elif (old['code'], old['data'], old['until'], old['no_room_since']) != (why, about_what, until, no_room):
                db.write('UPDATE waiting SET code = ?, data = ?, until = ?, no_room_since = ? WHERE turn = ?', why, about_what, until, no_room, r['id'])
            if w and w['urgent'] and r['options'] and self.rule('pause'):
                self.pause(r, bookings, ask)
        for key in before:
            db.write('DELETE FROM waiting WHERE turn = ?', key)
            self.goes_on(key)

    def scarce(self, crew):
        """What only one agent at a time can use, and everybody who could take a turn needs. Such as Xcode."""
        alone = {x for m in self.machines.values() for x, n in json.loads(m['offers']).items() if n == 1}
        return set.intersection(*(alone & set(a['needs']) for a in crew)) if crew else set()

    def look(self):
        db = self.db
        self.agents = [{**dict(a), 'can': set(json.loads(a['can'])), 'needs': json.loads(a['needs'])} for a in db.all('SELECT a.*, o.state, o.until FROM agent a LEFT JOIN model o ON o.name = a.model WHERE a.active ORDER BY a.id')]
        self.shops = [a['id'] for a in self.agents if 'workshop' in a['needs']]
        self.may = {tuple(r) for r in db.all('SELECT project, agent FROM allowed')}
        self.machines = {m['id']: m for m in db.all('SELECT * FROM machine')}
        self.facts = [{'name': m['name'], 'size_mb': m['size_mb'], 'fixed_mb': m['fixed_mb'], 'inside': self.machines[m['inside']]['name'] if m['inside'] else None, 'up': bool(m['up']),
                       'processors': m['processors'], 'disk': m['disk'], 'offers': json.loads(m['offers']), **self.powers(m)} for m in self.machines.values()]
        offers = {i: json.loads(m['offers']) for i, m in self.machines.items()}
        room = {m['name']: allocate.capacity(m, self.facts) for m in self.facts}
        self.places = {a['id']: [i for i, m in self.machines.items() if a['machine'] in (None, i) and set(a['needs']) <= set(offers[i]) and a['memory_mb'] <= room[m['name']]]
                       for a in self.agents}

    def powers(self, m):
        state = json.loads(m['power'] or 'null')
        return {'on': state['on']} if state and 'on' in state else {'power': power.view(state, self.t)}

    def begin(self, a, machine, task, p, w, about, head, goes_on):
        db = self.db
        last = db.row("SELECT id FROM session WHERE work = ? AND task = 'build' AND agent IN (SELECT id FROM agent WHERE model IS ?) ORDER BY id DESC LIMIT 1", w['id'], a['model']) if goes_on else None
        limit = MINUTES['mac'] if task == 'check' and about == 'mac' else MINUTES.get(task) or w['minutes_limit']
        before = task == 'build' and goes_on and self.waits(w)
        tip = before['tip'] if before and before['agent'] == a['id'] else p['tip']         # its kept files fit the version it began with
        s = db.add('session', agent=a['id'], machine=machine, memory_mb=a['memory_mb'], model=a['model'], project=p['id'], work=w and w['id'], task=task, about=about, head=head, tip=tip, continues=last and last['id'],
                   reason='repair' if w and w['repairs'] else task, fence=f'pending:{a["id"]}', started_at=self.t, progress_at=self.t, deadline=self.t + limit * 60)
        db.write('UPDATE session SET fence = ? WHERE id = ?', f's{s}', s)
        if task == 'manage':
            some = [e['id'] for e in db.all('SELECT * FROM event WHERE project = ? AND handled_at IS NULL AND tries < 2', p['id'])] if self.rule('alone') else \
                [e['id'] for e in db.all('SELECT * FROM event WHERE project = ? AND handled_at IS NULL', p['id'])]
            if not some:                   # one it cannot answer must not hold up the others: one at a time
                some = [db.value('SELECT id FROM event WHERE project = ? AND handled_at IS NULL AND tries < ? ORDER BY tries, id LIMIT 1', p['id'], TRIES)]
            for e in some:
                db.write('UPDATE event SET session = ? WHERE id = ?', s, e)

    def pause(self, request, bookings, ask):
        """Ask one ordinary builder to make room, and only when the urgent job can then start."""
        for b in reversed(bookings):
            s = b['s']
            if s['ended_at'] is not None or s['task'] != 'build' or self.db.value('SELECT urgent FROM work WHERE id = ?', s['work']) or not self.open_session(s['work']):
                continue
            live = [x for x in bookings if x is not b] + [{'id': n['id'], 'agent': n['agent'], 'machine': self.machines[n['machine']]['name'], 'memory_mb': n['memory_mb'], 'needs': json.loads(n['needs']), 'since': n['started_at']}
                                                          for n in self.db.all('SELECT s.*, a.needs FROM session s JOIN agent a ON a.id = s.agent WHERE s.released_at IS NULL AND s.id > ?', max(x['id'] for x in bookings))]
            leaving = self.db.value('SELECT 1 FROM session WHERE released_at IS NULL AND ended_at > ? AND machine = ?', self.t - QUIET, s['machine'])
            if not leaving and ask(live, [request])[0]['answer'] == 'grant':
                self.end(s, 'paused')
                self.note('Paused for something that is broken for users.', s['project'], s['work'])
                return
