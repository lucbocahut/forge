"""Decides what happens next. `report` takes in one fact, `step` decides; both work only on the store and the time they are given.

What must happen outside is never sent from here. It stands in the store, and `commands` lists it, the same each time it
is asked, until a report says that it happened. So a crash, a lost message or a repeated one changes nothing.
"""
import json

from forge.machines import allocate, power

from .reports import DROP, STOP, TRY, Reports, reasons

QUIET, DAY = 600, 86400
TRIES = 4            # failures of one job before somebody decides
SOONEST = 60         # when a second message came within the last minute, let the burst end first
SYNC = 1800          # ask GitHub for everything this often, whatever it reported
JUMP = 600           # a longer gap between two calls means the engine was off or the clock moved
RELEASE_TIME = 7200
CLEAN, FULL = .85, allocate.FULL
MINUTES = {'manage': 15, 'scan': 20, 'check': 60, 'ready': 30, 'mac': 160}       # mac: an hour of waiting and 100 minutes of building
PATIENCE = 3600      # so long the manager of a stuck job waits for what the Mac says about its last commit
LINE = 6 * 3600      # so long the others wait for the one that was brought up to date

RULES = {
    'gone': 'a session whose container is gone ends, and the work goes on from its last saved point',
    'quiet': 'no progress for ten minutes: stop and start again',
    'late': 'a session that goes round in circles ends at its time limit',
    'other': 'after a second failure another agent takes over, on the other model if there is one',
    'four': 'after four failures it stops, and somebody decides',
    'advice': 'after four failures the manager decides first; only when it is stuck again the person is asked',
    'patience': 'the manager decides about a stuck job when the Mac has answered too, or after an hour',
    'blocked': 'a builder that says what it lacks did not fail: the manager hears it and says how to go on',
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
    'cannot': 'an inspector that cannot do its check is not asked again and again: the manager hears why',
    'line': 'the main branch moved: only the next to merge is brought up to date and built again',
    'scarce': 'an agent that holds what only one can use takes other work only when nobody waits for it',
    'ready': 'installed packages are made once for each lock file of the main branch',
    'leftover': 'the pull request of dropped work is closed, unless somebody else added to it',
    'close': 'signs of a break-in: close and stop first, then call the person',
    'default': 'a day without an answer: the advice is followed, if it can be undone',
    'withdraw': 'a question that no longer matters disappears',
    'one cause': 'one cause, one question',
    'aging': 'what waits long moves up, and after a day it goes before everything but repairs',
    'nobody': 'work that no agent can do becomes a question',
    'signed out': 'a model or machine that only the person can bring back becomes a question',
    'alone': 'a message the manager cannot answer does not hold up the others',
    'helpless': 'a manager, or the tests of the main branch, that keeps failing becomes a question',
}
UNBLOCKED = "NOT EXISTS (SELECT 1 FROM event e WHERE e.project = s.project AND e.key = 'blocked:' || s.id)"          # of a session s
REPLACED = '''SELECT o.id FROM work_issue x JOIN work_issue y ON y.project = x.project AND y.number = x.number JOIN work o ON o.id = y.work WHERE x.work = ?1 AND o.id <> ?1 AND o.dropped IS NOT NULL'''
ENDED = {'lost': 'its container was gone', 'quiet': 'it made no progress for ten minutes', 'late': 'it ran out of time'}
SMALLER = {'text': 'Make it smaller', 'then': 'The manager cuts it into smaller jobs.', 'do': 'split'}


class Engine(Reports):
    def __init__(self, store, without=()):
        self.db, self.without, self.read = store, frozenset(without), None
        self.t = store.setting('time', 0.0)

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
        if last != now:
            self.db.set('clock', now)
            self.db.set('time', self.t)

    def note(self, did, project=None, work=None):
        self.db.add('history', at=self.db.setting('clock', self.t), project=project, work=work, did=did)

    # ---- one step

    def step(self, now):
        with self.db.together():
            self.tick(now)
            if self.db.setting('mode', 'stopped') == 'running':
                self.read = None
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
            for r in db.all('''SELECT s.id, s.fence, s.task, s.about, s.work, s.head, s.tip, s.reason, s.memory_mb, m.processors, w.title, w.why, a.name AS agent, a.model, m.name AS machine, p.name AS project, c.fence AS continues
                    FROM session s JOIN agent a ON a.id = s.agent JOIN machine m ON m.id = s.machine JOIN project p ON p.id = s.project LEFT JOIN session c ON c.id = s.continues LEFT JOIN work w ON w.id = s.work
                    WHERE s.ended_at IS NULL AND s.seen IS NULL AND p.state = 'on' AND NOT s.on_mac ORDER BY +s.id'''):
                row = dict(r)
                row['limits'] = allocate.limits(row.pop('memory_mb'), row.pop('processors'))
                row['events'] = [{**dict(e), **({'data': json.dumps(self.state(e['work']))} if e['kind'] == 'tries' else {})} for e in db.all('SELECT id, kind, work, number, data FROM event WHERE session = ? ORDER BY id', row.pop('id'))]
                row['issues'] = [dict(i, trusted=bool(i['trusted'])) for i in db.all('''SELECT i.number, i.title, i.trusted FROM work_issue x JOIN issue i ON i.project = x.project AND i.number = x.number
                    WHERE x.work = ? ORDER BY i.number''', row['work'])]
                row['findings'] = self.findings({'id': row['work']})
                out.append(dict(do='start', **row))
        behind = db.setting('clock', 0) - db.setting('time', 0)
        for r in db.all('''SELECT s.fence, s.work, s.head, w.built_on AS base, s.ended_at IS NOT NULL AS over, m.name AS machine, p.name AS project,
                (SELECT max(ended_at) FROM effect WHERE work = s.work AND kind IN ('publish', 'update', 'again')) AS since
                FROM session s JOIN machine m ON m.id = s.machine JOIN project p ON p.id = s.project JOIN work w ON w.id = s.work WHERE s.released_at IS NULL AND s.on_mac'''):
            out.append(dict(r, do='look', over=bool(r['over']), since=r['since'] + behind))       # over: only say when nothing of it is building any more
        for p in self.projects() if running and self.rule('beside') else ():      # GitHub builds while the other checks run: a failure need not wait for its turn
            for w in self.works(p, 'inspection', 'workshop') if 'mac' in p['checks'] else ():
                if w['head'] and (not w['held'] if w['stage'] == 'inspection' else self.rests(w)) and 'mac' in json.loads(w['checks']) and not db.value("SELECT 1 FROM verdict WHERE work = ? AND head = ? AND name = 'mac'", w['id'], w['head']) \
                        and not (w['stage'] == 'workshop' and self.mac_said(w)) and not db.value('SELECT 1 FROM session WHERE work = ? AND ended_at IS NULL AND on_mac', w['id']) and not self.builds_again(w):
                    since = db.value("SELECT max(ended_at) FROM effect WHERE work = ? AND kind IN ('publish', 'update', 'again')", w['id'])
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
        live = {s['id']: s for s in self.db.all('SELECT * FROM session WHERE ended_at IS NULL AND NOT on_mac')}
        stop = allocate.to_pause(self.facts, [{'id': i, 'machine': names[s['machine']]} for i, s in live.items()])
        for i in stop:
            self.end(live[i], 'paused')
        if stop:
            self.note('The battery is nearly empty, so everybody stopped. Their work is kept and goes on when there is power.')

    def builds_again(self, w):
        return self.db.value("SELECT 1 FROM effect WHERE work = ? AND kind = 'again' AND state = 'open'", w['id'])

    def slowed(self, p, w):
        """These tests failed because the computer was held back, and it still is: they wait."""
        last = self.db.value("SELECT ending FROM session WHERE project = ? AND work IS ? AND task = 'check' AND about = 'test' ORDER BY id DESC LIMIT 1", p['id'], w and w['id'])
        return last == 'away' and self.held()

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
        """Unfinished work of one project with its stage; read again only after something was written."""
        if self.read != self.db.db.total_changes:
            self.open = self.db.all('SELECT w.*, g.stage, w.id IN (SELECT work FROM held) AS held FROM work w JOIN stage g ON g.work = w.id WHERE w.merged IS NULL AND w.dropped IS NULL')
            self.read = self.db.db.total_changes
        return [w for w in self.open if w['project'] == p['id'] and w['stage'] in stages]

    def repair(self, p, repairs, cause, title, why, release=None):
        if not self.db.value('SELECT 1 FROM work WHERE cause = ?', cause):
            work = self.db.add('work', project=p['id'], title=title, why=why, cause=cause, repairs=repairs, release=release, urgent=1,
                               checks=json.loads(p['checks']), minutes_limit=240, made_at=self.t)
            self.note(f'{title}: {why}', p['id'], work)

    def projects(self):
        return self.db.all("SELECT * FROM project WHERE state = 'on' ORDER BY rank, id")

    # ---- failures of one job

    def build_failures(self, w):
        ended = self.db.value("SELECT count(*) FROM session WHERE work = ? AND id > ? AND task = 'build' AND ending IN ('lost', 'quiet', 'late', 'failed')", w['id'], w['fresh_from'])
        if ended:
            ended -= self.db.value(f"SELECT count(*) FROM session s WHERE work = ? AND id > ? AND task = 'build' AND ending = 'failed' AND NOT {UNBLOCKED}", w['id'], w['fresh_from'])
        return ended + self.db.value('''SELECT count(*) FROM (SELECT head FROM verdict WHERE work = ?1 AND session > ?2 AND NOT passed AND counts
                UNION SELECT head FROM public WHERE work = ?1 AND after > ?2 AND state = 'failed')''', w['id'], w['fresh_from']) \
            + self.db.value("SELECT count(*) FROM effect WHERE work = ? AND kind = 'publish' AND state = 'refused' AND (SELECT id FROM session WHERE fence = json_extract(data, '$.session')) > ?", w['id'], w['fresh_from'])

    def blocks(self, w):
        """How often a builder lacked something: in these tries, and in the earlier work that this one replaces."""
        return self.db.value(f'''SELECT count(*) FROM session s WHERE (work = ?1 AND id > ?2 OR work IN ({REPLACED})) AND task = 'build' AND ending = 'failed' AND NOT {UNBLOCKED}''', w['id'], w['fresh_from'])

    def check_failures(self, w):
        return self.db.all("SELECT agent FROM session WHERE work = ? AND id > ? AND task = 'check' AND head IS ? AND ending IN ('lost', 'quiet', 'late', 'failed')", w['id'], w['fresh_from'], w['head'])

    def trouble(self):
        for e in self.db.all("SELECT e.project, count(*) AS n FROM event e JOIN project p ON p.id = e.project WHERE p.state = 'on' AND e.handled_at IS NULL AND e.tries >= ? GROUP BY e.project", TRIES):
            if self.rule('helpless'):
                self.ask(f'helpless:manage:{e["project"]}', 'helpless', e['project'], f'The manager found no answer to {e["n"]} of its messages.', f'It failed {TRIES} times. Everything else goes on.',
                         [TRY, {'text': 'Leave it', 'then': 'Nothing is done about it. The issue stays open.', 'do': 'leave'}], 0, 'After a day the manager tries again.')
        for w in self.db.all('''SELECT w.* FROM work w JOIN project p ON p.id = w.project WHERE p.state = 'on' AND w.merged IS NULL AND w.dropped IS NULL
                AND w.id NOT IN (SELECT work FROM held)'''):
            if self.open_session(w['id']):
                continue
            last = self.db.row('SELECT id, ending FROM session WHERE work = ? ORDER BY id DESC LIMIT 1', w['id'])
            if not last:                   # nothing tried yet, so nothing failed
                self.nobody(w)
                continue
            refused = [r[0] for r in self.db.all("SELECT ended_at FROM effect WHERE work = ? AND kind IN ('merge', 'update') AND state = 'refused' AND json_extract(data, '$.head') = ? AND json_extract(data, '$.tip') = (SELECT tip FROM project WHERE id = ?)",
                                                 w['id'], w['head'], w['project'])]
            if len(refused) >= TRIES:              # those before the manager's decision do not count again
                decided = self.db.value("SELECT max(handled_at) FROM event WHERE project = ? AND work = ? AND kind = 'tries'", w['project'], w['id']) or 0
                refused = [t for t in refused if t > decided]
            if self.rule('four') and (self.build_failures(w) >= TRIES or last['ending'] == 'failed' and last['id'] > w['fresh_from'] and self.blocks(w) >= TRIES or len(self.check_failures(w)) >= TRIES or len(refused) >= TRIES):
                self.stuck(w)
            else:
                self.nobody(w)

    def nobody(self, w):
        for task, name, need in self.lacks(w) if self.rule('nobody') else ():
            self.ask(f'nobody:{w["project"]}:{need}', 'nobody', w['project'], f'No agent can do this: {need}.', 'The job waits for an agent that can.',
                     [SMALLER, DROP] if self.numbers(w) else [TRY, DROP], 0, 'After a day the manager looks for another way.', works=[w['id']], data={'task': task, 'name': name})

    def numbers(self, w):
        return [r[0] for r in self.db.all('SELECT number FROM work_issue WHERE work = ? ORDER BY number', w['id'])]

    def stuck(self, w):
        if self.rule('advice') and not self.heard(w):
            return self.wake(w['project'], 'tries', self.turn(w), work=w['id'])      # `state` says the rest when somebody reads it
        if w['repairs']:
            options, advice, quiet = [{**TRY, 'text': 'Start again from zero'}, STOP], 0, 'After a day it starts again from zero.'
        else:
            before = self.db.value('''SELECT count(*) FROM question q JOIN question_work x ON x.question = q.id JOIN work_issue i ON i.work = x.work
                WHERE q.kind = 'stuck' AND q.how <> 'withdrawn' AND (i.project, i.number) IN (SELECT project, number FROM work_issue WHERE work = ?)''', w['id'])
            options, advice = [SMALLER, DROP], int(before > 0)
            quiet = 'After a day it is dropped; the issue stays open.' if advice else 'After a day the manager makes it smaller.'
        text, why = f'"{w["title"]}" failed {TRIES} times.', 'The manager already tried another way. That did not help.'
        if self.blocks(w) >= TRIES:
            names = self.db.value("SELECT group_concat(json_extract(m.value, '$.name'), '; ') FROM json_each((SELECT data FROM event WHERE work = ? AND kind = 'blocked' ORDER BY id DESC LIMIT 1), '$.missing') m", w['id'])
            text, why = f'"{w["title"]}" cannot go on: its builders lack something.', (f'Missing: {names}. ' if names else '') + why
        self.ask(f'stuck:{w["id"]}', 'stuck', w['project'], text, why, options, advice, quiet, works=[w['id']])

    def turn(self, w):
        """The manager has one turn, and another one after each answer of the person."""
        return f'tries:{w["id"]}:' + str(self.db.value("SELECT count(*) FROM question q JOIN question_work x ON x.question = q.id WHERE x.work = ? AND q.kind = 'stuck' AND q.how IN ('answered', 'default')", w['id']))

    def heard(self, w):
        """Whether the manager had its turn: for this work, or for earlier work that this one replaces. So it cannot cut a job into pieces for ever."""
        return self.db.value(f"SELECT 1 FROM event WHERE project = ?2 AND key = ?3 OR kind = 'tries' AND work IN ({REPLACED})", w['id'], w['project'], self.turn(w))

    def state(self, work):
        """What the manager must know about a stuck job, as it is now. Until its session runs the Mac may still add an answer; the machine keeps the first command it takes."""
        w = self.db.row('SELECT * FROM work WHERE id = ?', work)
        return {'tries': self.tries(w), 'findings': self.findings(w, w['fresh_from'], 3000), 'commit': w['head'], 'may_be_dropped': not w['repairs'],
                **({'mac_build': self.mac_said(w) or 'not known'} if w['head'] and 'mac' in json.loads(w['checks']) else {})}

    def mac_said(self, w):
        """'passed' or 'failed' for the last commit, or None."""
        got = self.db.value("SELECT passed FROM verdict WHERE work = ? AND head = ? AND name = 'mac'", w['id'], w['head'])
        return ('failed', 'passed')[got] if got is not None else self.db.value("SELECT state FROM public WHERE work = ? AND head = ? AND json_type(failed) = 'object'", w['id'], w['head'])

    def early(self, p):
        """Events that wait a little: the job was sent back, and what the Mac says about the same commit is still to come."""
        rows = self.db.all('''SELECT e.id AS event, w.* FROM event e JOIN work w ON w.id = e.work WHERE e.project = ? AND e.handled_at IS NULL AND e.kind = 'tries' AND e.at > ?
            AND w.merged IS NULL AND w.dropped IS NULL''', p['id'], self.t - PATIENCE) if self.rule('patience') and 'mac' in p['checks'] else ()
        return [w['event'] for w in rows if 'mac' in json.loads(w['checks']) and self.db.value('SELECT 1 FROM verdict WHERE work = ? AND head = ? AND NOT passed', w['id'], w['head']) and not self.mac_said(w) and self.rests(w)]

    def tries(self, w):
        """Who tried since the last fresh start, and how each try ended."""
        said = reasons(self.db, w['id'])
        return [{'by': s['name'], 'did': s['about'] or s['task'], 'commit': s['made'], 'ended': said.get(s['id']) or ENDED.get(s['ending']) or ('it handed in a commit' if s['made'] else 'GitHub did not take its result')} for s in self.db.all(
            '''SELECT s.*, a.name FROM session s JOIN agent a ON a.id = s.agent WHERE s.work = ? AND s.id > ? AND s.ended_at IS NOT NULL
               AND (s.ending IN ('lost', 'quiet', 'late', 'failed') OR s.task = 'build' AND s.ending = 'done') ORDER BY s.id''', w['id'], w['fresh_from'])]

    def findings(self, w, since=-1, most=12000):
        """Everything that was sent back: which commit, by which check, and why."""
        out = [dict(f) for f in self.db.all('SELECT v.head AS "commit", v.name AS "check", substr(v.finding, 1, ?) AS finding FROM verdict v WHERE v.work = ? AND v.session > ? AND NOT v.passed ORDER BY v.session', most, w['id'], since)]
        for f in self.db.all("SELECT * FROM public WHERE work = ? AND after > ? AND state = 'failed' ORDER BY after", w['id'], since):
            failed = json.loads(f['failed'])
            out.append({'commit': f['head'], 'check': 'mac', 'finding': failed['mac'][:most]} if isinstance(failed, dict) else {'commit': f['head'], 'check': 'public', 'finding': 'These checks on GitHub failed: ' + ', '.join(failed)})
        return out

    # ---- questions for the person

    def ask(self, cause, kind, project, text, why, options, advice, quiet, works=(), rings=False, final=False, waits=False, data=None):
        """One cause, one question. `waits`: no answer is assumed."""
        if not self.rule('one cause') and works:
            cause = f'{cause}:{works[0]}'
        q = self.db.value('SELECT id FROM question WHERE cause = ? AND ended_at IS NULL', cause)
        if q is None:
            q = self.db.add('question', project=project, kind=kind, cause=cause, text=text, why=why, options=options, advice=advice, quiet=quiet, rings=int(rings),
                            final=int(final), default_at=None if waits or final or not self.rule('default') else self.t + DAY, data=data or {}, asked_at=self.t)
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
            if q['kind'] == 'stuck' and self.rule('advice'):
                works = [w for w in works if self.heard(w)]            # an earlier version asked the person first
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
        if q['kind'] == 'manager':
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
        self.note(f'{"No answer for a day, so I followed the advice" if how == "default" else "You answered"}: {q["text"]} {option["text"]}.', q['project'])
        works = db.all('SELECT w.* FROM question_work x JOIN work w ON w.id = x.work WHERE x.question = ? AND w.merged IS NULL AND w.dropped IS NULL', q['id'])
        data, do = json.loads(q['data']), option.get('do')
        if q['kind'] == 'manager':
            self.wake(q['project'], 'answer', f'answer:{q["id"]}', number=data['number'], data={'question': q['id'], 'how': how, 'choice': choice, 'text': option['text']})
        elif do in ('split', 'again', 'drop'):
            for w in works:
                why = {'split': 'it is made smaller', 'again': 'it starts again', 'drop': 'you chose to'}[do]
                if not self.drop(w, why):              # a merge is on its way: as soon as that is answered
                    db.write('UPDATE work SET stop = ? WHERE id = ?', why, w['id'])
                for n in self.numbers(w) if do != 'drop' else ():
                    self.wake(q['project'], do, f'{do}:{q["id"]}:{w["id"]}:{n}', number=n, data={'was': w['title'], 'others': [r[0] for r in db.all('''SELECT o.title FROM work o JOIN work_issue x ON x.work = o.id
                        WHERE x.project = ? AND x.number = ? AND o.id <> ? AND o.dropped IS NULL ORDER BY o.id''', w['project'], n, w['id'])]})      # these parts stay: only the dropped one is planned again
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
        elif do == 'signed in':
            db.write("UPDATE model SET state = 'ok', until = NULL, since = ? WHERE name = ?", self.t, data['model'])
        elif do in ('new', 'back'):
            self.release(db.row('SELECT * FROM project WHERE id = ?', q['project']), do)
        elif do == 'open':
            db.write("UPDATE project SET state = 'on' WHERE id = ?", q['project'])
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
            for i in db.all('''SELECT number, version FROM issue i WHERE project = ? AND open AND trusted
                    AND EXISTS (SELECT 1 FROM work_issue x JOIN stage g ON g.work = x.work WHERE x.project = i.project AND x.number = i.number AND g.stage = 'shipped')
                    AND NOT EXISTS (SELECT 1 FROM work_issue x JOIN stage g ON g.work = x.work WHERE x.project = i.project AND x.number = i.number AND g.stage NOT IN ('shipped', 'dropped'))
                    AND NOT EXISTS (SELECT 1 FROM event e WHERE e.project = i.project AND e.number = i.number AND e.handled_at IS NULL)
                    AND NOT EXISTS (SELECT 1 FROM question q WHERE q.project = i.project AND q.kind = 'manager' AND q.ended_at IS NULL AND json_extract(q.data, '$.number') = i.number)''', p['id']):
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
        """Best first, and whether it goes on where the last one stopped. A sent-back job returns to its builder; after the second failure somebody else takes over."""
        able = self.here(self.able(w))
        past = self.db.all(f"SELECT s.id, s.agent, s.ending, a.model, NOT {UNBLOCKED} AS blocked FROM session s JOIN agent a ON a.id = s.agent WHERE s.work = ? AND s.id > ? AND s.task = 'build' ORDER BY s.id DESC", w['id'], w['fresh_from'])
        wish = [a for a in able if a['id'] == w['wish']]
        if wish and w['wish_by'] == 'person':
            return wish, bool(past)
        used, second = {r['agent'] for r in past}, past and self.build_failures(w) >= 2 and self.rule('other')
        if past and past[0]['blocked']:                # the manager just said how to go on, and perhaps with whom
            lacked = {r['agent'] for r in past if r['blocked']}
            return sorted(able, key=lambda a: (a['id'] != w['wish'], a['id'] in lacked, a['id'] in used)), not second
        if second:
            last = past[0]
            for tier in ([a for a in able if a['model'] != last['model'] and a['id'] not in used], [a for a in able if a['id'] not in used], [a for a in able if a['id'] != last['agent']]):
                if tier:
                    return tier, False
            return able, False
        first = past[0]['agent'] if past else w['wish']
        return sorted(able, key=lambda a: (a['id'] != first, bool(past) and a['model'] != past[0]['model'])), bool(past)

    def from_last(self, w, goes_on):
        """Whether the next builder begins at the last commit. Only one that failed its tests is put aside, when somebody else takes over."""
        if goes_on or not w['head']:
            return goes_on
        if not w['repairs'] and not self.db.value("SELECT 1 FROM session WHERE work = ? AND id > ? AND task = 'build'", w['id'], w['fresh_from']):
            return True                    # the manager gave it new tries
        return self.rule('sound') and self.db.value("SELECT 1 FROM trial WHERE project = ? AND head = ? AND result = 'passed'", w['project'], w['head']) \
            and not self.db.value("SELECT 1 FROM verdict WHERE work = ? AND head = ? AND name = 'test' AND NOT passed", w['id'], w['head'])

    def rests(self, w):
        """It was sent back and nobody repairs it yet, so what the Mac says about the same commit still reaches the next builder."""
        return w['strange'] is None and not self.open_session(w['id']) and not self.db.value("SELECT 1 FROM public WHERE work = ? AND head = ? AND state = 'failed'", w['id'], w['head']) \
            and not self.db.value("SELECT 1 FROM effect WHERE work = ? AND kind IN ('publish', 'update', 'again') AND state = 'open'", w['id'])

    def turns(self):
        """Every job that could start now, the most important first: (order, task, project, work, about, head, agents, goes on)."""
        db, out = self.db, []
        for p in self.projects():
            asked = {r[0] for r in db.all("SELECT cause FROM question WHERE project = ? AND kind = 'helpless' AND ended_at IS NULL", p['id'])}
            waiting = db.row('SELECT min(at) AS first, max(at) AS last, count(CASE WHEN at > ? - 60 THEN 1 END) AS n FROM event WHERE project = ? AND handled_at IS NULL AND tries < ? AND id NOT IN (SELECT value FROM json_each(?))',
                             self.t, p['id'], TRIES if self.rule('alone') else 9e9, json.dumps(self.early(p)))
            if waiting['first'] is not None and (waiting['n'] == 1 or self.t - waiting['last'] >= SOONEST or self.t - waiting['first'] >= 5 * SOONEST) and self.again(p, 'manage', asked):
                out.append(((0, p['rank'], 0, waiting['first']), 'manage', p, None, '', None, [a for a in self.agents if a['manages'] == p['id']], False))
            for scan in json.loads(p['scans']):
                last = db.row("SELECT * FROM session WHERE project = ? AND about = ? AND task = 'scan' ORDER BY id DESC LIMIT 1", p['id'], scan['name'])
                if not last or (last['ended_at'] is not None and self.t - last['started_at'] >= (scan['every'] if last['ending'] == 'done' else min(3600, scan['every']))):
                    out.append(((1, p['rank'], 0, self.t), 'scan', p, None, scan['name'], None, self.here(self.crew(p['id'], 'watch')), False))
            out += self.packages(p)
            main, ask_main, retest = self.trials(p['id'], '', p['tip']), not self.checked(p), []
            for w in self.works(p, 'waiting', 'workshop', 'inspection'):
                if w['held'] or self.open_session(w['id']) or (w['after'] and not db.value('SELECT merged FROM work WHERE id = ?', w['after'])):
                    continue
                since = db.value('SELECT max(ended_at) FROM session WHERE work = ?', w['id']) or w['made_at']
                up = int((self.t - w['made_at']) // DAY) if self.rule('aging') else 0
                begun = w['stage'] != 'waiting' or up          # to finish is worth more than to begin, but nobody waits for ever
                order = (0 if w['urgent'] and self.rule('first') else 1 if begun else 2, p['rank'] - up, w['rank'], since, w['id'])
                if w['stage'] != 'inspection':
                    agents, goes_on = self.builders(w)
                    out.append((order, 'build', p, w, '', w['head'] if self.from_last(w, goes_on) else None, agents, goes_on))
                    continue
                failed = {r['agent'] for r in self.check_failures(w)}
                left = self.left(p, w)
                if not left or not set(left) - {'mac', 'simulator'} and w['built_on'] != p['tip'] and 'mac' in json.loads(w['checks']):
                    continue                       # `updates` brings it up to date when it is next
                if left[0] == 'mac' and self.builds_again(w) or left[0] == 'test' and self.slowed(p, w):
                    continue
                if left[0] == 'test':
                    if self.trials(p['id'], w['head'], p['tip']) == 'failed':
                        ask_main = True            # the same tests on the main branch alone tell whose fault it is
                        continue
                    if main == 'failed' and w['repairs'] != 'main':
                        continue
                agents = sorted(self.here(self.able(w, left[0])), key=lambda a: a['id'] in failed)
                turn = (order, 'check', p, w, left[0], w['head'], agents, False)
                (retest if left == ['test'] and db.value('SELECT 1 FROM trial WHERE project = ? AND head = ? AND result = ?', p['id'], w['head'], 'passed') else out).append(turn)
            out += sorted(retest, key=lambda t: t[0])[:1]          # only the next to merge is tested again on the new main version
            if main is None and (ask_main or db.value("SELECT 1 FROM work WHERE project = ? AND repairs = 'main' AND merged IS NULL AND dropped IS NULL", p['id'])) and not self.slowed(p, None) and self.again(p, 'check', asked):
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
        wanted = {x for t in turns for x in self.scarce(t)} if self.rule('scarce') else set()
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
                    continue
            if got['answer'] == 'grant' or not r['options']:
                why, about_what, until = ('day used up' if t[6] else 'nobody'), '{}', None
            no_room = old['no_room_since'] if old and old['no_room_since'] is not None else self.t if got.get('no_room') else None      # until it starts: a busy agent in between changes nothing
            if not old:
                db.add('waiting', turn=r['id'], project=p['id'], work=w and w['id'], task=task, about=about, since=self.t, no_room_since=no_room, code=why, data=about_what, until=until)
            elif (old['code'], old['data'], old['until'], old['no_room_since']) != (why, about_what, until, no_room):
                db.write('UPDATE waiting SET code = ?, data = ?, until = ?, no_room_since = ? WHERE turn = ?', why, about_what, until, no_room, r['id'])
            if w and w['urgent'] and r['options'] and self.rule('pause'):
                self.pause(r, bookings, ask)
        for key in before:
            db.write('DELETE FROM waiting WHERE turn = ?', key)

    def scarce(self, turn):
        """What only one agent at a time can use, and everybody who could take this turn needs. Such as Xcode."""
        alone = {x for m in self.machines.values() for x, n in json.loads(m['offers']).items() if n == 1}
        return set.intersection(*(alone & set(a['needs']) for a in turn[6])) if turn[6] else set()

    def look(self):
        db = self.db
        self.agents = [{**dict(a), 'can': set(json.loads(a['can'])), 'needs': json.loads(a['needs'])} for a in db.all('SELECT a.*, o.state, o.until FROM agent a LEFT JOIN model o ON o.name = a.model WHERE a.active ORDER BY a.id')]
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
        s = db.add('session', agent=a['id'], machine=machine, memory_mb=a['memory_mb'], model=a['model'], project=p['id'], work=w and w['id'], task=task, about=about, head=head, tip=p['tip'], continues=last and last['id'],
                   reason='repair' if w and w['repairs'] else task, fence=f'pending:{a["id"]}', started_at=self.t, progress_at=self.t, deadline=self.t + limit * 60)
        db.write('UPDATE session SET fence = ? WHERE id = ?', f's{s}', s)
        if task == 'manage':
            early = set(self.early(p))
            open_ = [e for e in db.all('SELECT id, tries FROM event WHERE project = ? AND handled_at IS NULL ORDER BY id', p['id']) if e['id'] not in early]
            some = [e['id'] for e in open_ if e['tries'] < 2 or not self.rule('alone')]
            if not some:                   # one it cannot answer must not hold up the others: one at a time
                some = [min((e for e in open_ if e['tries'] < TRIES), key=lambda e: (e['tries'], e['id']))['id']]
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
