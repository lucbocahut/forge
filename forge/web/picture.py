"""One picture of the whole shop, read from the engine's store. It changes nothing.

Always complete, so a page that opens halfway, or that missed something, is right after the next one.
Everything here is a fact from the store or follows from it; how it looks is the page's business.
"""
from datetime import date
import json
import re
import time

from forge.engine import Engine
from forge.engine.findings import rates
from forge.engine.reports import EXTRA, reasons
from forge.machines import power

ROOM = {'waiting': 0, 'workshop': 1, 'inspection': 2, 'dock': 3}
TRADE = {'manager': 'Manager', 'builder': 'Builder', 'watch': 'Night and day watch', 'test': 'Test runner', 'code': 'Code inspector', 'tryout': 'Tester',
         'privacy': 'Privacy inspector', 'security': 'Security inspector', 'simulator': 'iPhone tester', 'mac': 'Mac builder'}
DOES = {'test': 'runs the tests', 'code': 'reads the code', 'tryout': 'tries it out', 'privacy': 'checks privacy', 'security': 'checks security', 'simulator': 'tries it in the simulator', 'mac': 'builds it on the Mac'}
ACCESS = {'manager': 'Can plan work and ask you, not change code', 'builder': 'Can change code, in a copy of their own', 'watch': 'Can read logs, not code', 'test': 'Runs the tests on a copy, and decides nothing else',
          'code': 'Can read code, not change it', 'tryout': 'Can use a test copy, not the code', 'privacy': 'Can read code, not change it', 'security': 'Can read code, and attack a test copy',
          'simulator': 'Can use the app in the simulator, not the code', 'mac': 'Reads what GitHub built on the Mac, and changes nothing'}
SHIPS = {'merge': 'Merging is shipping. Nothing else runs.', 'script': 'Forge runs the release and looks whether it works. If not, the old version comes back and a repair is made.',
         'iphone': 'Forge makes an iPhone build of what was merged. If it does not work, the old version comes back and a repair is made.'}
BOSSES = ('Maud', 'Otis', 'Pip', 'Nell', 'Gus', 'Ada', 'Rolf', 'Bea')
FAILED = ('lost', 'quiet', 'late', 'failed')
ENOUGH = 20          # cases, before a share of them says anything


def called(name):
    """atlas, or someone/atlas: Atlas"""
    name = name.split('/')[-1]
    return name[:1].upper() + name[1:]


def shown(name, manages=None):
    """What a person calls an agent. The engine knows a manager by its project, and the two test runners by number."""
    if name.startswith('Manager of '):
        return BOSSES[manages - 1] if manages and manages <= len(BOSSES) else 'The manager'
    return {'tests 1': 'Tick', 'tests 2': 'Tock'}.get(name) or called(name)


def listed(names):
    names = list(names)
    return names[0] if len(names) == 1 else ', '.join(names[:-1]) + ' and ' + names[-1] if names else ''


def some(n, one, many=None):
    return f'{n} {one if n == 1 else many or one + "s"}'


def long(minutes):
    m = int(minutes)
    return f'{m} min' if m < 60 else f'{m // 60} h' + (f' {m % 60} min' if m % 60 else '')


def clock(t):
    return time.strftime('%H:%M', time.localtime(t))


def gb(mb):
    return round(mb / 1024, 1) if mb % 1024 else mb // 1024


def take(db):
    db.db.execute('BEGIN')         # one moment; whatever the engine's own questions would write is undone
    try:
        return Picture(db).all()
    finally:
        db.db.execute('ROLLBACK')


class Picture:
    def __init__(self, db):
        self.db = db
        self.t = db.setting('time', 0.0)
        self.shift = db.setting('clock', self.t) - self.t      # the engine's own time never leaps; the wall clock may
        self.running = db.setting('mode', 'stopped') == 'running'
        self.engine = Engine(db)
        self.engine.look()
        self.rooms()
        self.agents = {a['id']: {**a, 'name': shown(a['name'], a['manages']), 'send': a['name']} for a in self.engine.agents}
        self.projects = {p['id']: p for p in db.all('SELECT * FROM project ORDER BY rank, id')}
        self.manager = {a['manages']: a for a in self.agents.values() if a['role'] == 'manager'}
        self.on = {s['agent']: s for s in db.all('SELECT * FROM session WHERE ended_at IS NULL')}
        self.by_work = {s['work']: s for s in self.on.values() if s['work']}

    def rooms(self):
        """The machines, what they offer, and what is booked on them."""
        db = self.db
        self.machines = {m['id']: {**dict(m), 'memory': m['room'], 'free': m['room'] - m['booked_mb'], 'xcode': 'xcode' in json.loads(m['offers'])}
                         for m in db.all('SELECT m.*, r.size_mb AS room, r.booked_mb FROM machine m JOIN room r ON r.machine = m.id ORDER BY m.id')}
        self.rates = rates(db)
        self.booked = {s['agent']: s['memory_mb'] for s in db.all('SELECT agent, memory_mb FROM session WHERE released_at IS NULL')}
        self.why = {r['work']: r for r in db.all('SELECT * FROM waiting WHERE work IS NOT NULL')}
        self.sure = {r['name']: r['sure'] for r in db.all('SELECT name, sure FROM model')}

    def places(self, a):
        """The machines where this agent can work."""
        return [self.machines[m] for m in self.engine.places[a['id']]]

    def at(self, t):
        return clock(t + self.shift)

    def boss(self, project):
        a = self.manager.get(project)
        return a['name'] if a else 'The manager'

    def alive(self, project):
        return self.running and self.projects[project]['state'] == 'on'

    def all(self):
        self.asked()
        self.waiting()
        jobs = self.jobs()
        agents = [self.agent(a) for a in self.agents.values()]
        return {'time': self.at(self.t), 'running': self.running, 'jobs': jobs, 'agents': agents, 'projects': [self.project(p, jobs) for p in self.projects.values()],
                'shipped': self.shipped(), 'questions': self.questions, 'settled': self.settled(), 'log': self.log(), 'mac': self.mac(agents)}

    # ---- questions

    def asked(self):
        db = self.db
        self.questions, self.ask, self.ask_issue = [], {}, {}
        for q in db.all('SELECT * FROM inbox'):
            p, data = self.projects.get(q['project']), json.loads(q['data'])
            works = [r[0] for r in db.all('SELECT work FROM question_work WHERE question = ?', q['id'])]
            self.questions.append({'id': q['id'], 'project': p and f'p{p["id"]}', 'from': self.boss(q['project']) if p and q['kind'] == 'manager' else 'Forge', 'text': q['text'], 'why': q['why'], 'quiet': self.when(q),
                                   'options': [{'text': o['text'], 'then': o.get('then', '')} for o in json.loads(q['options'])], 'advice': q['advice'], 'own': q['kind'] == 'manager', 'rings': bool(q['rings']),
                                   'job': f'w{works[0]}' if works else f'i{q["project"]}-{data["number"]}' if q['kind'] == 'manager' else None})
            for w in works:
                self.ask.setdefault(w, q)
            if q['kind'] == 'manager' and not works:
                self.ask_issue[(q['project'], data['number'])] = q

    def when(self, q):
        """What happens without an answer, with the time of day."""
        days = q['default_at'] and (date.fromtimestamp(q['default_at'] + self.shift) - date.fromtimestamp(self.t + self.shift)).days
        at = q['default_at'] and f'{"At" if not days else "Tomorrow at" if days == 1 else f"In {days} days at"} {self.at(q["default_at"])}'
        return re.sub(r'\bAfter (a day|an hour|\d+ (minutes|hours))\b', at, q['quiet'], count=1) if at else q['quiet']

    def settled(self):
        """What was decided without the person, until they say that it is fine, change it, or a week is over."""
        out = []
        for q in self.db.all('''SELECT * FROM question WHERE how = 'default' AND kind IN ('stuck', 'nobody', 'mac') AND ended_at > ? AND json_extract(data, '$.fine') IS NULL AND json_extract(data, '$.later') IS NULL ORDER BY ended_at DESC''', self.t - 7 * 86400):
            options, p = json.loads(q['options']), self.projects.get(q['project'])
            out.append({'id': q['id'], 'project': p and f'p{p["id"]}', 'at': self.at(q['ended_at']), 'text': q['text'], 'did': options[q['choice']]['text'], 'choice': q['choice'],
                        'back': [{'choice': n, 'text': o['text'], 'then': o.get('then', '')} for n, o in enumerate(options) if n != q['choice']]})
        return out

    # ---- who does what next

    def waiting(self):
        """The engine's own list of what could start, shared out over who would take it."""
        self.queue, self.turn = {i: [] for i in self.agents}, {}
        busy = set(self.on)
        for _, task, p, w, about, _, agents, goes_on in self.engine.turns():
            who = min(agents, key=lambda a: len(self.queue[a['id']]) + (a['id'] in busy)) if agents else None
            if w is not None:
                self.turn[w['id']] = {'task': task, 'about': about, 'agent': who and who['id'], 'ahead': len(self.queue[who['id']]) if who else 0}
                if who:
                    self.queue[who['id']].append(w['id'])

    def away(self, a):
        """Why this agent cannot work now, in words, or nothing."""
        places = self.places(a)
        if not any(m['up'] for m in places):
            return f'{called(self.machine_name(places[0]))} is off' if places else 'No machine has what it needs'
        if a['model'] and a['state'] == 'signed out':
            return f'{called(a["model"])} needs you to sign in'
        if a['model'] and a['state'] == 'limit' and self.t < a['until']:
            return f'{called(a["model"])} is used up' + (f' until {self.at(a["until"])}' if self.sure[a['model']] else '')
        return ''

    def machine_name(self, m):
        return 'the Mac' if m['xcode'] else 'the Linux part of the Mac' if m['inside'] else 'the server'

    def waits(self, w):
        """The engine's own reason why this turn has not started, in plain words. Nothing when it only waits for its agent."""
        r = self.why.get(w['id'])
        if not r or r['code'] == 'at work':
            return ''
        x = json.loads(r['data'])
        machine = next((self.machine_name(m) for m in self.machines.values() if m['name'] == x.get('machine')), 'its machine')
        agent, model, thing = self.agents.get(x.get('agent'), {}).get('name', 'an agent'), called(x.get('model', '')), x.get('thing', '')
        if r['code'] == 'in use':
            return 'Waits for ' + {'browser': 'a browser', 'workshop': 'the Mac'}.get(thing, called(thing))
        if r['code'] in ('no room', 'room kept'):
            return 'Waits for memory'
        return 'Waits: ' + {'machine off': f'{machine} is off', 'used up': f'{model} is used up' + (f' until {self.at(r["until"])}' if r['until'] and self.sure.get(x.get('model')) else ''),
                            'signed out': f'{model} needs you to sign in', 'disk full': f'the disk of {machine} is full', 'too large': f'{agent} needs more memory than {machine} has',
                            'not connected': f'{model} is not connected', 'not offered': f'no machine has what {agent} needs', 'nobody': 'nobody can do this',
                            'little power': f'{machine} has little power, so big jobs run one at a time', 'very little power': f'the battery of {machine} is nearly empty', 'their build': f'somebody else builds an app on {machine}',
                            'day used up': 'the minutes of this day are used up; the rest is kept for repairs'}[r['code']]

    def nobody(self, w, turn):
        """Nobody can start this turn: say why."""
        crew = self.engine.able(w, turn['about'] if turn['task'] == 'check' else None)
        reasons = [self.away(a) for a in crew if self.away(a)]
        return f'Waits: {reasons[0]}' if reasons else 'No agent can do this yet'

    # ---- jobs

    def jobs(self):
        db = self.db
        self.stage, self.title, out = {}, {}, []
        rows = db.all("""SELECT w.*, g.stage FROM work w JOIN project p ON p.id = w.project JOIN stage g ON g.work = w.id
            WHERE w.dropped IS NULL AND (w.merged IS NULL OR p.ship <> 'merge') AND g.stage <> 'shipped' ORDER BY w.urgent DESC, w.rank, w.id""")
        for w in rows:
            self.title[w['id']] = w['title']
        self.merging = {r['project']: r['work'] for r in db.all("SELECT project, work FROM effect WHERE kind = 'merge' AND state = 'open'")}
        for w in rows:
            out.append(self.job(w))
        # An issue the manager asks about has no work yet, but it does wait for the person.
        for i in db.all('''SELECT i.* FROM issue i WHERE i.open AND i.trusted AND (
                EXISTS (SELECT 1 FROM question q WHERE q.project = i.project AND q.kind = 'manager' AND q.ended_at IS NULL AND json_extract(q.data, '$.number') = i.number)
                OR EXISTS (SELECT 1 FROM event e WHERE e.project = i.project AND e.number = i.number AND e.kind IN ('answer', 'late answer') AND e.handled_at IS NULL))
                AND NOT EXISTS (SELECT 1 FROM work_issue x JOIN work w ON w.id = x.work WHERE x.project = i.project AND x.number = i.number AND w.merged IS NULL AND w.dropped IS NULL)'''):
            q, boss = self.ask_issue.get((i['project'], i['number'])), self.boss(i['project'])
            line = q['text'] if q else f'{boss} reads your answer'
            out.append({'id': f'i{i["project"]}-{i["number"]}', 'project': f'p{i["project"]}', 'title': i['title'], 'why': q['why'] if q else '', 'from': f'Issue {i["number"]}', 'room': 0, 'line': line, 'ask': q and q['id'], 'on': [],
                        'working': False, 'nap': False, 'hurt': False, 'broke': False, 'going': False, 'stops': False, 'still': not self.alive(i['project']), 'worked': '', 'was': None,
                        'steps': [{'state': 'You' if q else 'Now', 'text': line}, {'state': 'Then', 'text': f'{boss} makes a job of it'}]})
        return out

    def job(self, w):
        db, p, s = self.db, self.projects[w['project']], self.by_work.get(w['id'])
        checks, q = json.loads(w['checks']), self.ask.get(w['id'])
        passed = {r[0] for r in db.all('SELECT name FROM verdict WHERE work = ? AND head = ? AND passed', w['id'], w['head'])}
        tested = {r['tip'] for r in db.all("SELECT tip FROM trial WHERE project = ? AND head = ? AND result = 'passed'", p['id'], w['head'])} if w['head'] else set()
        left = [n for n in checks if (p['tip'] not in tested if n == 'test' else n not in passed)]
        # Passed everything once: it stays at the dock while the tests run again on the newest main version.
        again = w['stage'] == 'inspection' and left == ['test'] and bool(tested)
        room = 3 if again else ROOM[w['stage']]
        after = w['after'] and db.row('SELECT id, title, merged FROM work WHERE id = ?', w['after'])
        nap = bool(after and not after['merged'])
        release = db.row('SELECT r.* FROM release r JOIN shipped_in x ON x.release = r.id WHERE x.work = ? ORDER BY r.id DESC LIMIT 1', w['id']) if w['merged'] else None
        going = not q and (self.merging.get(p['id']) == w['id'] or bool(release and release['state'] == 'running'))
        broke = bool(release and release['state'] == 'failed')
        hurt = broke or bool(db.value('SELECT 1 FROM verdict WHERE work = ? AND NOT passed', w['id']) or db.value("SELECT 1 FROM public WHERE work = ? AND state = 'failed' AND json_type(failed) = 'object'", w['id']))
        still = not self.alive(p['id']) and not s
        who = [self.agents.get(s['agent'], {}).get('name', 'An agent that left')] if s else []
        turn = self.turn.get(w['id'])
        held = not q and db.value('SELECT 1 FROM held WHERE work = ?', w['id'])
        repairs = bool(w['repairs']) or hurt
        if q:
            line = q['text']
        elif s:
            line = f'{who[0]} {("repairs it" if repairs else "builds it") if s["task"] == "build" else DOES.get(s["about"], "checks " + s["about"])}'
        elif w['stop'] and not w['merged']:
            line = 'Being stopped'
        elif still:
            line = 'Stopped'
        elif held:
            line = f'{self.boss(p["id"])} looks at it again'
        elif going:
            line = 'Going live' if w['merged'] else 'Being merged'
        elif broke:
            line = 'Waits for the repair of the release'
        elif w['merged']:
            line = 'Next iPhone build' if p['ship'] == 'iphone' else 'Next release'
        elif nap:
            line = f'After {after["title"]}'
        elif room == 3:
            first = self.merging.get(p['id'])
            line = f'After {self.title[first]}' if first in self.title and first != w['id'] else 'The tests run once more' if turn else 'Waits for its turn'
        elif turn and self.waits(w):
            line = self.waits(w)
        elif turn and turn['agent']:
            name, n = self.agents[turn['agent']]['name'], turn['ahead']
            line = f'{name}, after {some(n, "other")}' if n else f'{name}, after {self.doing(turn["agent"])}' if turn['agent'] in self.on else f'{name} takes it next'
        elif turn:
            line = self.nobody(w, turn)
        elif w['stage'] == 'inspection' and self.engine.left(p, w)[:1] == ['mac'] and self.engine.building(w):
            line = 'The Mac builds it'
        else:
            line = 'Waits for the tests of the main version'
        numbers = [r[0] for r in db.all('SELECT number FROM work_issue WHERE work = ? ORDER BY number', w['id'])]
        minutes = db.value('SELECT sum(CASE WHEN ended_at IS NULL THEN (? - started_at) / 60 ELSE minutes END) FROM session WHERE work = ?', self.t, w['id'])
        then = [] if room else [f'{self.who(self.engine.able(w))} builds it']
        then += [f'{self.who(self.engine.able(w, n))} {DOES.get(n, "checks " + n)}' for n in (checks if room < 2 else left) if not (s and s['about'] == n)] if room < 3 else []
        then += ['Forge merges it' + {'merge': '', 'script': ' and releases it', 'iphone': ' for the next iPhone build'}[p['ship']]] if not w['merged'] and not going else []
        return {'id': f'w{w["id"]}', 'project': f'p{p["id"]}', 'title': w['title'], 'why': w['why'], 'from': 'Made by Forge' if w['cause'] else f'Made from issue{"s" if len(numbers) > 1 else ""} {listed(map(str, numbers))}',
                'room': room, 'line': line, 'ask': q and q['id'], 'on': [f'a{s["agent"]}'] if s and s['agent'] in self.agents else [], 'working': bool(s or going) and not q, 'nap': (nap or broke) and not s, 'hurt': hurt, 'broke': broke, 'going': going, 'still': still,
                'stops': not (w['merged'] or w['repairs'] or w['stop'] or going), 'issue': bool(numbers),
                'worked': '' if minutes is None else long(minutes) + self.tried(w) if minutes >= 1 else 'just started', 'was': f'i{p["id"]}-{numbers[0]}' if numbers else None,
                'steps': [{'state': 'Done', 'text': x} for x in self.past(w)[-12:]] + [{'state': 'You' if q else 'Stopped' if still else 'Now', 'text': line}] + [{'state': 'Then', 'text': x} for x in then]}

    def tried(self, w):
        """What its builder did on the Mac before handing in."""
        n = json.loads(self.db.setting(f'tried:{w["id"]}', '{}'))
        return ''.join(f', {some(n[k], one)}' for k, one in (('builds', 'build'), ('tests', 'test run')) if n.get(k)) + (' on the Mac' if any(n.values()) else '')

    def doing(self, agent):
        s = self.on[agent]
        return self.title.get(s['work']) or 'the tests of the main version' if s['work'] or s['task'] == 'check' else 'the logs'

    @staticmethod
    def who(agents):
        names = [a['name'] for a in agents]
        return 'Nobody yet' if not names else names[0] if len(names) == 1 else ' or '.join(names) if len(names) == 2 else 'A builder' if agents[0]['role'] == 'builder' else 'An inspector'

    def past(self, w):
        """What happened to this job, in order."""
        db, out, built, said = self.db, [], 0, reasons(self.db, w['id'])
        for s in db.all('''SELECT s.*, a.name, a.model, t.result, v.passed, v.counts, coalesce(v.finding, json_extract(o.data, '$.finding')) AS finding, o.id AS overruled, json_extract(d.data, '$.text') AS advice, json_extract(p.data, '$.builds') AS screens FROM session s JOIN agent a ON a.id = s.agent LEFT JOIN trial t ON t.session = s.id
                LEFT JOIN verdict v ON v.session = s.id AND v.name <> 'test'
                LEFT JOIN event d ON d.project = s.project AND d.key = 'advice:' || s.id
                LEFT JOIN event p ON p.project = s.project AND p.key = 'seen:' || s.id
                LEFT JOIN event o ON o.project = s.project AND o.key = 'overruled:' || s.work || ':' || s.head || ':' || s.about || ':' || s.id WHERE s.work = ? AND s.ended_at IS NOT NULL ORDER BY s.ended_at''', w['id']):
            n = shown(s['name'])
            if s['ending'] == 'done' and s['task'] == 'build':
                text = f'{n} {"repaired" if built else "built"} it in {long(max(1, s["minutes"]))}'
                built += 1
            elif s['ending'] == 'done' and s['result']:
                text = {'passed': 'The tests passed', 'failed': 'The tests failed', 'conflict': 'It no longer fitted the main version'}[s['result']]
            elif s['ending'] == 'done':
                text = f'{n} could not check it, and it was left out' if s['passed'] and not s['counts'] else f'{n} passed it' if s['passed'] else f'{n} sent it back{", but the manager overruled that" if s["overruled"] else ""}: {s["finding"] or "something is missing"}'
                text += f'. The iPhone showed it {some(sum(n for b in json.loads(s["screens"]).values() for n in b.values()), "screen")}' if s['screens'] else ''
                text += f'. Only advice, nobody repairs it: {s["advice"]}' if s['advice'] else ''
            else:
                text = {'paused': f'{n} made room for something urgent', 'away': f'{n} had to stop: {called(s["model"] or "the machine")} was not there', 'dropped': f'{n} stopped'}.get(s['ending'], f'{n} stopped: {said[s["id"]]}' if s['id'] in said else f'{n} stopped without a result')
            out.append((s['ended_at'], text))
        for q in db.all('SELECT q.* FROM question q JOIN question_work x ON x.question = q.id WHERE x.work = ? AND q.how IS NOT NULL AND q.how <> ?', w['id'], 'withdrawn'):
            out.append((q['ended_at'], f'You wrote: \u201c{q["said"]}\u201d' if q['how'] == 'text' else f'{"You chose" if q["how"] == "answered" else "No answer for a day, so"}: {json.loads(q["options"])[q["choice"]]["text"]}'))
        for r in db.all("SELECT ended_at FROM effect WHERE work = ? AND kind = 'merge' AND state = 'done'", w['id']):
            out.append((r[0], 'Merged'))
        for r in db.all("SELECT r.ended_at FROM release r JOIN shipped_in x ON x.release = r.id WHERE x.work = ? AND r.state = 'failed'", w['id']):
            out.append((r[0], 'The release failed'))
        return [text for _, text in sorted(out, key=lambda x: x[0])]

    # ---- agents and projects

    def agent(self, a):
        s, away = self.on.get(a['id']), self.away(a)
        home = f'p{s["project"]}' if s else f'p{a["manages"]}' if a['manages'] else None
        project = called(self.projects[s['project']]['name']) if s else ''
        title = self.title.get(s['work']) if s and s['work'] else None
        hurt = s and s['work'] and self.db.value('SELECT 1 FROM verdict WHERE work = ? AND NOT passed', s['work'])
        if s and title:
            now = f'{"Repairing" if hurt else "Building"} {title} for {project}.' if s['task'] == 'build' else f'Inspecting {title} for {project}: {DOES.get(s["about"], s["about"])}.'
            now += '' if self.alive(s['project']) else ' Stops after this.'
        elif s:
            now = {'manage': 'Reading new messages and planning the work.', 'scan': f'Reading the {s["about"]} of {project}. If something is wrong, an issue is opened.', 'check': f'Testing the main version of {project}.', 'ready': f'Getting the packages of {project} ready.'}.get(s['task'], '')
        elif away:
            now = away + '.'
        elif self.queue[a['id']]:
            now = 'Starts as soon as there is room.' if self.running else 'Forge is stopped.'
        else:
            now = 'Resting. No waiting job is meant for ' + a['name'] + '.' if a['role'] != 'manager' else ''
        booked, places = self.booked.get(a['id']), self.places(a)
        record = self.record(a) if a['role'] in EXTRA + ('code',) else []
        return {'id': f'a{a["id"]}', 'name': a['name'], 'send': a['send'], 'role': a['role'], 'trade': 'iPhone builder' if a['role'] == 'builder' and 'ios' in a['can'] else TRADE[a['role']], 'project': home, 'job': f'w{s["work"]}' if s and s['work'] else None,
                'task': s and s['task'], 'busy': bool(s), 'away': away, 'now': now, 'queue': [f'w{w}' for w in self.queue[a['id']]], 'gives': self.gives(a, s), 'memory': booked or a['memory_mb'], 'booked': booked is not None, 'xcode': bool(places) and all(m['xcode'] for m in places), 'since': self.at(s['started_at']) if s else '',
                'can': [{'what': 'Model', 'text': called(a['model']) if a['model'] else 'None, a plain program'}, {'what': 'Memory', 'text': f'{gb(a["memory_mb"])} GB at work, none at rest'},
                        {'what': 'Works on', 'text': called(' or '.join(self.machine_name(m) for m in places)) + (', one job at a time' if any(m['xcode'] for m in places) else '') if places else 'No machine has what it needs'},
                        {'what': 'Access', 'text': ACCESS[a['role']]}, *record]}

    def record(self, a):
        """How often this inspector was right. Few cases say nothing, so then only their number is shown."""
        r = self.rates.get(a['id']) or {'checks': 0, 'words': {}}
        judged, few = sum(r['words'].values()), lambda n: f'{n} so far, too few to judge'
        checks = few(r['checks']) if r['checks'] < ENOUGH else f'{r["checks"]}, {long(max(1, r["minutes"]))} each. Sent back {r["back"]}, and {r["overruled"]} of these were overruled'
        found = few(judged) if judged < ENOUGH else f'Of {judged}: ' + ', '.join(f'{n} {word}' for word, n in r['words'].items()) \
            + (f'. The next commit changed the named file for {r["changed"]} of {r["named"]}' if r['named'] else '') + (f'. The Mac built {r["built"]} that it said would not build' if r['built'] else '')
        return [{'what': 'Checks', 'text': checks}, {'what': 'Findings', 'text': found}]

    def gives(self, a, s):
        """Waiting jobs the person may give to this builder. The engine checks it again."""
        if s or a['role'] != 'builder' or not self.running:
            return []
        rows = self.db.all('''SELECT w.* FROM work w JOIN stage g ON g.work = w.id WHERE g.stage = 'waiting' AND w.merged IS NULL AND w.dropped IS NULL
            AND w.id NOT IN (SELECT work FROM held) AND (w.after IS NULL OR EXISTS (SELECT 1 FROM work o WHERE o.id = w.after AND o.merged IS NOT NULL)) ORDER BY w.urgent DESC, w.rank, w.id''')
        return [f'w{w["id"]}' for w in rows if self.projects[w['project']]['state'] == 'on' and w['wish'] != a['id'] and w['id'] not in self.queue[a['id']] and any(x['id'] == a['id'] for x in self.engine.able(w))][:5]

    def project(self, p, jobs):
        db, key, boss = self.db, f'p{p["id"]}', self.manager.get(p['id'])
        mine = [j for j in jobs if j['project'] == key]
        release = db.row('SELECT * FROM release WHERE project = ? ORDER BY id DESC LIMIT 1', p['id'])
        news = db.value('SELECT count(*) FROM event WHERE project = ? AND handled_at IS NULL', p['id'])
        building = [j['title'] for j in mine if j['room'] == 1 and j['on']]
        if p['state'] != 'on' or not self.running:
            busy = sum(1 for j in mine if j['on'])
            says = 'Nothing new starts here' + (f'. {some(busy, "agent finishes", "agents finish")} what is under way.' if busy else ' until you start it again.')
        elif boss and boss['id'] in self.on:
            says = f'I am reading {some(max(1, news), "new message")}.'
        elif release and release['state'] == 'failed':
            says = 'The release failed, and the old version did not come back.' if release['kind'] == 'back' else 'The release failed. The old version is on its way back.'
        elif release and release['kind'] == 'back' and release['state'] == 'succeeded':
            says = 'The last release failed. The old version runs, and a repair comes first.'
        elif building:
            says = f'We are building {listed(building[:3])}.' + (f' {some(n, "job")} still {"waits" if n == 1 else "wait"}.' if (n := sum(1 for j in mine if j['room'] == 0)) else '')
        elif mine:
            says = f'{some(len(mine), "job")} under way.'
        else:
            says = 'Nothing to do. I wake up for new issues.'
        scans = json.loads(p['scans'])
        every = lambda s: 'every day' if s['every'] == 86400 else 'every hour' if s['every'] == 3600 else f'every {long(s["every"] / 60)}'
        return {'id': key, 'name': called(p['name']), 'send': p['name'], 'state': p['state'], 'hidden': bool(db.setting(f'hidden:{p["name"]}', 0)), 'boss': boss and f'a{boss["id"]}', 'manager': boss['name'] if boss else '', 'says': says, 'dark': not mine or not self.alive(p['id']),
                'can': [{'what': 'Ships', 'text': SHIPS[p['ship']]}, {'what': 'Looks for work in', 'text': 'New issues and comments (at once)' + ''.join(f', {s["name"]} ({every(s)})' for s in scans)}]}

    # ---- what happened

    def shipped(self):
        now = time.localtime(self.t + self.shift)
        midnight = self.t - (now.tm_hour * 3600 + now.tm_min * 60 + now.tm_sec)
        return [{'id': f'w{r["id"]}', 'title': r['title'], 'project': f'p{r["project"]}', 'at': self.at(r['at'])} for r in self.db.all('''
            SELECT w.id, w.title, w.project, e.ended_at AS at FROM effect e JOIN work w ON w.id = e.work JOIN project p ON p.id = w.project WHERE e.kind = 'merge' AND e.state = 'done' AND p.ship = 'merge' AND e.ended_at >= ?1
            UNION ALL SELECT w.id, w.title, w.project, r.ended_at FROM release r JOIN shipped_in x ON x.release = r.id JOIN work w ON w.id = x.work WHERE r.state = 'succeeded' AND r.ended_at >= ?1
            ORDER BY 4 DESC, 1 DESC''', midnight)]

    def log(self, last=8):
        """The newest events, each as who and what."""
        db, out = self.db, []
        name = lambda p: called(self.projects[p]['name'])
        for s in db.all('''SELECT s.*, a.name, w.title, t.result, v.passed, v.counts, coalesce(v.finding, json_extract(o.data, '$.finding')) AS finding, o.id AS overruled FROM session s JOIN agent a ON a.id = s.agent LEFT JOIN work w ON w.id = s.work LEFT JOIN trial t ON t.session = s.id
                LEFT JOIN verdict v ON v.session = s.id AND v.name <> 'test'
                LEFT JOIN event o ON o.project = s.project AND o.key = 'overruled:' || s.work || ':' || s.head || ':' || s.about || ':' || s.id WHERE s.id > (SELECT coalesce(max(id), 0) - 60 FROM session) AND s.ended_at IS NOT NULL AND s.work IS NOT NULL'''):
            if s['ending'] in FAILED:
                why = reasons(db, s['work']).get(s['id'])
                did = f'stopped on {s["title"]}: {why}' if why else f'stopped without a result on {s["title"]}. Somebody goes on with it.'
            elif s['ending'] == 'paused':
                did = f'put {s["title"]} aside for something urgent.'
            elif s['ending'] != 'done':
                continue
            elif s['task'] == 'build':
                did = f'finished {s["title"]} in {long(max(1, s["minutes"]))}.'
            elif s['result']:
                did = {'passed': f'ran the tests of {s["title"]}: they pass.', 'failed': f'ran the tests of {s["title"]}: they fail.', 'conflict': f'found that {s["title"]} no longer fits the main version.'}[s['result']]
            else:
                did = f'could not check {s["title"]}, and it was left out.' if s['passed'] and not s['counts'] else f'passed {s["title"]}.' if s['passed'] else f'sent {s["title"]} back{", but the manager overruled that" if s["overruled"] else ""}: {s["finding"] or "something is missing"}.'
            out.append((s['ended_at'], 1, s['id'], shown(s['name']), did))
        made = {}
        for w in db.all('SELECT * FROM work ORDER BY id DESC LIMIT 25'):
            made.setdefault((w['made_at'], w['project'], w['cause'] is None), []).append(w['title'])
        for (at, p, planned), titles in made.items():
            out.append((at, 2, 0, self.boss(p) if planned else 'Forge', f'made {some(len(titles), "job")} for {name(p)}: {listed(titles[::-1][:3])}{" and more" if len(titles) > 3 else ""}.'))
        for r in db.all('SELECT * FROM release ORDER BY id DESC LIMIT 12'):
            if r['state'] == 'running':
                continue
            works = [x[0] for x in db.all('SELECT w.title FROM shipped_in x JOIN work w ON w.id = x.work WHERE x.release = ?', r['id'])]
            did = (f'released {listed(works[:3])}{" and more" if len(works) > 3 else ""} in {name(r["project"])}.' if works else f'released {name(r["project"])}.') if r['kind'] == 'new' else f'brought the old version of {name(r["project"])} back.'
            if r['state'] == 'failed':
                did = f'could not release {name(r["project"])}.' if r['kind'] == 'new' else f'could not bring the old version of {name(r["project"])} back.'
            out.append((r['ended_at'], 3, r['id'], 'Forge', did))
        for h in db.all("SELECT * FROM history WHERE id > (SELECT coalesce(max(id), 0) - 60 FROM history) AND (did LIKE 'Dropped %' OR did LIKE 'You answered%' OR did LIKE 'You took it back%')"):
            out.append((h['at'] - self.shift, 0, h['id'], 'You' if h['did'].startswith('You ') else 'Forge', h['did'][4:] if h['did'].startswith('You ') else h['did'][:1].lower() + h['did'][1:]))
        for q in db.all('SELECT * FROM question ORDER BY id DESC LIMIT 10'):
            out.append((q['asked_at'], 4, q['id'], self.boss(q['project']) if q['kind'] == 'manager' else 'Forge', f'asks you: {q["text"]}'))
        out.sort(key=lambda x: x[:3], reverse=True)
        return [{'at': self.at(t), 'who': who, 'did': did} for t, _, _, who, did in out[:last]]

    # ---- the computer

    def power(self):
        """The battery and the charger, for a computer that says something about them."""
        out = []
        for (kept,) in self.db.all('SELECT power FROM machine WHERE power IS NOT NULL ORDER BY id'):
            state = json.loads(kept)
            if 'on' in state:
                continue
            has, end, gives, uses = power.view(state, self.t), power.warning(state), state['charger_w'], state['used_w']
            if state['battery'] is None and not has['held']:
                continue                                       # nothing that could run out
            known = self.t - state['at'] <= power.STALE
            note = [f'Last heard at {self.at(state["at"])}.'] if not known else []
            if state['battery'] is not None:
                note.append('No charger.' if gives == 0 else f'Charger: {gives:.0f} W.' if gives else 'A charger is connected.')
            if uses and known:
                note.append(f'In use: {uses:.0f} W.')
            if end and known:
                note.append(f'Empty at about {self.at(end["empty_at"])}.')
            if has['held']:
                note.append('The processors are held back. What fails now is done again later.')
            if has['theirs_until'] and has['theirs_until'] > self.t:
                note.append(f'Somebody else builds an app and there is not enough for two, so Forge waits with its own until {self.at(has["theirs_until"])} at most.')
            note.append({'enough': '', 'little': 'One heavy job at a time.', 'very little': f'Nothing new begins before {power.CLEARLY[2]:.0%}.', 'empty': f'Everybody stopped, and their work is kept. It goes on at {power.CLEARLY[2]:.0%}.'}[has['level']])
            out.append({'name': 'Power', 'state': {'enough': 'Enough', 'little': 'Little', 'very little': 'Very little', 'empty': 'Nearly empty'}[has['level']], 'full': state['battery'], 'note': ' '.join(filter(None, note))})
        return out

    def mac(self, agents):
        """What takes up room: memory by who holds it, the models, the disk, and what only one agent can use at a time."""
        machines = list(self.machines.values())
        total = sum(m['memory'] for m in machines)
        tiles = []
        for m in self.db.all('SELECT * FROM model ORDER BY name'):
            back, users = m['state'] == 'ok' or (m['state'] == 'limit' and self.t >= m['until']), sum(1 for s in self.on.values() if self.agents.get(s['agent'], {}).get('model') == m['name'])
            used = m['used'] if m['state'] == 'ok' else None if back or m['state'] == 'signed out' else 1       # from before the limit began anew, it says nothing
            note = 'Its agents wait until you sign in.' if m['state'] == 'signed out' else some(users, 'agent uses', 'agents use') + f' it now. Limit used: {"not known" if used is None else f"{used:.0%}"}.' if back \
                else f'It works again at {self.at(m["until"])}.' if m['sure'] else f'When it works again: not known. Forge tries at {self.at(m["until"])}.'
            tiles.append({'name': called(m['name']), 'state': 'Works' if back else 'Used up' if m['state'] == 'limit' else 'Signed out', 'full': used, 'note': note})
        for m in machines:
            if m['xcode']:
                users, nexts = [a for a in agents if a['booked'] and a['xcode']], [a for a in agents if not a['booked'] and a['xcode'] and a['queue']]
                tiles.append({'name': 'Xcode', 'state': 'Off' if not m['up'] else 'In use' if users else 'Free', 'full': int(bool(users)),
                              'note': (f'By {users[0]["name"]}. ' if users else 'Nobody builds for iPhone now. ') + (f'{nexts[0]["name"]} is next.' if nexts else 'One job at a time.')})
        tiles += self.power()
        disk = max(m['disk'] for m in machines)
        tiles.append({'name': 'Disk', 'state': f'{round(disk * 100)}% used', 'full': disk, 'note': 'Copies of finished work are cleaned up by themselves.'})
        shared = max((m['free'] for m in machines if not m['xcode']), default=0)
        free = sum(m['free'] for m in machines)
        return {'name': 'This Mac' if any(m['xcode'] for m in machines) else 'This machine', 'total': total, 'used': total - free, 'free': sum(m['free'] for m in machines if not m['xcode']), 'forXcode': sum(m['free'] for m in machines if m['xcode']),
                'fits': [a['name'] for a in agents if not a['busy'] and not a['booked'] and not a['away'] and a['role'] != 'manager' and not a['xcode'] and a['memory'] <= shared], 'kept': sum(m['fixed_mb'] for m in machines), 'tiles': tiles}
