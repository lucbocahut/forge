"""A world for the engine to live in: agents, containers, machines, models, GitHub, releases and a person. Everything can fail.

It keeps its own record of what really happened and checks the engine's promises against that, not against the engine's store.
Times are minutes here and seconds in the engine.
"""
import heapq
import itertools
import json
import random

from forge.engine import Engine, Store
from forge.engine.account import account
from forge.engine.findings import before, open_
from forge.engine.needed import unneeded
from forge.engine.reports import awaits_simulator

H, DAY = 60, 1440
CREW = [  # name, role, model, machine (None: any that offers what it needs), GB, can
    ('Ember', 'builder', 'claude', None, 8, ['ios']), ('Bolt', 'builder', 'codex', 'linux', 8, ['database']), ('Juno', 'builder', 'claude', 'linux', 12, ['big', 'database']),
    ('Cleo', 'builder', 'claude', 'linux', 6, []), ('Dash', 'builder', 'codex', 'linux', 4, []), ('Iris', 'code', 'claude', 'linux', 3, []), ('Rune', 'code', 'codex', 'linux', 3, []),
    ('Kit', 'tryout', 'claude', 'linux', 4, []), ('Moss', 'privacy', 'claude', 'linux', 3, []), ('Flint', 'security', 'codex', 'linux', 3, []), ('Pixel', 'simulator', 'codex', 'linux', 2, []),
    ('Hoot', 'watch', 'claude', 'linux', 2, []), ('Tests 1', 'test', None, 'linux', 4, []), ('Tests 2', 'test', None, 'linux', 4, []), ('Mac builds', 'mac', None, 'mac', 10, [])]
MAC_PROJECT = 'pocket'                         # an iPhone app: every commit is also built on the Mac, by GitHub
PROJECTS = [('atlas', 'script', [{'name': 'logs', 'every': 86400}]), ('pocket', 'iphone', []), ('letters', 'merge', [])]
THINGS = ['Search by date', 'Faster start', 'Clearer errors', 'Export to a table', 'Dark colors', 'Larger text', 'Undo for lists', 'Fewer notices', 'Shared folders', 'Better pictures', 'Sort by name', 'Offline notes',
          'Shorter sign-up', 'Print a page', 'Keyboard keys', 'Weekly summary']
NEEDS = {'Mac builds': ['xcode'], 'Ember': ['xcode'], 'Kit': ['browser'], 'Bolt': ['database'], 'Juno': ['database']}
GB = 1024
MACHINES = {  # name: size, never for agents, inside, offers
    'one mac': {'mac': (64, 12 + 6, None, {'xcode': 1}), 'linux': (32, 4, 'mac', {'browser': 2, 'database': 2})},
    'two machines': {'linux': (48, 4, None, {'browser': 2, 'database': 2}), 'mac': (16, 4, None, {'xcode': 1})}}


class Crash(BaseException):
    """The engine's process dies here."""


def furnish(db, day_minutes=None, layout='one mac', workshop=False):
    """The crew, the machines and the projects, as an empty shop begins."""
    with db.together():
        db.set('mode', 'running')
        if day_minutes:
            db.set('day_minutes', day_minutes)
        ids = {}
        for name, (size, fixed, inside, offers) in MACHINES[layout].items():
            if workshop and name == 'linux':
                offers = {**offers, 'workshop': 1}
            ids[name] = db.add('machine', name=name, size_mb=size * GB, fixed_mb=fixed * GB, inside=ids.get(inside), processors=8, offers=offers)
        for name in ('claude', 'codex'):
            db.add('model', name=name)
        for rank, (name, ship, scans) in enumerate(PROJECTS, 1):
            p = db.add('project', name=name, rank=rank, state='on', ship=ship, scans=scans, checks=['test', 'code'] + ['mac'] * (name == MAC_PROJECT), checks_when={'security': ['**/auth*']}, tip=f'{name}@0', live=f'{name}@0')
            db.add('agent', name=f'Manager of {name}', role='manager', model='claude', machine=ids['linux'], memory_mb=2 * GB, manages=p)
        for name, role, model, machine, memory, can in CREW:
            on_linux = workshop and name == 'Ember'            # it writes on Linux, and tries things on the Mac
            a = db.add('agent', name=name, role=role, model=model, machine=ids['linux'] if on_linux else ids.get(machine), memory_mb=memory * GB, can=can, needs=['workshop'] if on_linux else NEEDS.get(name, []))
            for p in range(1, len(PROJECTS) + 1):
                db.add('allowed', project=p, agent=a)


class World:
    def __init__(self, seed=0, without=(), day_minutes=None, path=':memory:', layout='one mac', workshop=False):
        self.layout = MACHINES[layout]
        self.home = 'mac' if layout == 'one mac' else 'linux'          # where the engine itself runs
        self.rnd, self.now, self.start_at = random.Random(seed), 0.0, 1_800_000_000.0
        self.without, self.path = without, path
        self.db = Store(path)
        furnish(self.db, day_minutes, layout, workshop)
        if 'circle' in without:
            self.db.db.execute('DROP TRIGGER no_circle')     # this rule is a guard of the store
        self.engine = Engine(self.db, without)
        self.queue, self.order = [], itertools.count()
        self.shift = 0.0                      # what the clock on the wall is off by
        self.specs = {}
        # truth
        self.machines = {m: {'up': True, 'version': 0, 'boot': 1, 'disk': .3, 'live': {}} for m in self.layout}
        self.memory = {a[0]: a[4] for a in CREW} | {f'Manager of {p[0]}': 2 for p in PROJECTS}
        self.models = {'claude': {'ok': True, 'version': 0, 'until': None}, 'codex': {'ok': True, 'version': 0, 'until': None}}
        self.seen, self.tombs = {}, set()     # every container that ever began; every one that may no longer begin
        self.github = True
        self.issues = {p[0]: {} for p in PROJECTS}
        self.main = {p[0]: [{'tip': f'{p[0]}@0', 'broken': False, 'breaks': 0, 'area': None, 'lock': 'first'}] for p in PROJECTS}
        self.live = {p[0]: f'{p[0]}@0' for p in PROJECTS}
        self.locked, self.released = set(), {}
        self.heads, self.saved, self.merged, self.effects = {}, {}, {}, {}
        self.results, self.pulls, self.by_person = {}, {}, set()      # what agents hold ready; pull requests; merged by a person
        self.public_fails, self.install_fails, self.takes = 0.0, False, True
        self.vague = False                    # a model at its limit does not say until when
        self.iphone, self.unread = {MAC_PROJECT}, set()      # projects that the Mac builds; those whose answers nobody can read
        self.slips_in = None                  # an issue whose branch gets a stranger's commit while GitHub merges it
        self.no_repair = False                # nobody can put the main branch right
        self.builds, self.mac_free, self.mac_silent = {}, 0.0, 0.0     # what GitHub's runner on the Mac did with each commit; until when the Mac is off; how often it fails by itself
        self.on_mac, self.asked_for = None, None     # the one build that has the Mac, also while it holds its simulator; since when a builder with a workshop wants to be next
        self.behind_main = 0                 # minutes the Mac held a simulator for a commit that the main branch had moved past
        self.receipt, self.proven, self.for_nothing = .2, {}, []       # minutes from the new main version to the receipt of the merge that made it; what such versions came from; tests of them that began all the same
        self.idle, self.once_more = 0.0, []   # minutes the Mac held a simulator for an inspector that nothing but Forge kept away; good commits built again only for their inspector
        self.workshop, self.desks, self.shop = workshop, {}, None      # a builder that tries things on the Mac: what is left of each of its jobs, and who has the Mac
        self.too_long = []                   # waits for a workshop of more than one build that no builder had earned
        self.line, self.behind, self.mac_minutes = [], [], (15, 20)    # builds that came meanwhile; minutes they waited for a workshop; how long a build takes, at least and by chance
        self.asks, self.waits_behind = True, 0  # whether a build asks first if it is needed; minutes a commit on top of the main branch waited for builds of commits that were behind it when they began
        self.blind = None                     # how often an iPhone builder without a workshop hands in what the Mac refuses. None: as often as other mistakes
        self.stays_away = 0                   # how often a builder gave its place back
        self.wishes = 0                       # how often the manager names a builder after a failure
        self.begun, self.told, self.ways = {}, set(), ('go on',)       # sessions of builders for each work; works with new words; what a manager does with work that failed four times
        self.yielded, self.idled, self.again = set(), {}, {}    # works that got what an inspector wanted beyond the issue; builders who found nothing to do; how often such an inspector said it
        self.left_out = set()                 # checks that a manager left out, for each work
        self.kept, self.packages = {}, []                             # results on the machines; packages made: (machine, project, lock)
        self.passed = set()                   # (head, tip) for tests, (head, name) for inspectors
        # how bad it is
        self.flaky = self.lost_hooks = self.garbage = self.twice = self.slow = 0.0
        self.stubborn = 0                     # minutes a container ignores being stopped
        self.late_results = False
        self.back_fails = self.repair_fails = 0
        self.crash_rate = 0.0
        self.crashes = self.calls = self.duplicates = 0
        self.exhaustive = False
        self.off = (0, 0)                     # the engine itself is not running
        self.held_back, self.sent = [], {}
        self.recorder = None                  # looks at the store after every call
        self.log = None                       # calls, for playing them again
        # the person
        self.away, self.words, self.picks, self.person = [], 0.0, None, True
        self.expected, self.rung = set(), {}
        self.found = []                       # what the next scan finds
        self.bad, self.asked, self.down_since, self.down_minutes = [], [], {}, 0.0
        self.shipped_at, self.jobs = {}, 0
        for m in self.machines:
            self.at(0, self.beat, m)
        for p in self.main:
            self.at(0, self.tell_lock, p)
        self.at(0, self.look)

    # ---- time

    def at(self, minute, do, *args):
        heapq.heappush(self.queue, (max(minute, self.now), next(self.order), do, args))

    def clock(self):
        return self.start_at + self.now * 60 + self.shift

    def wrong(self, what):
        if what not in self.bad:
            self.bad.append(what)

    def run(self, until):
        while self.queue and self.queue[0][0] <= until:
            if self.calls > self.most_calls:
                self.wrong('it goes round in circles')
                break
            self.now, _, do, args = heapq.heappop(self.queue)
            do(*args)
            while self.queue and self.queue[0][0] <= self.now:
                _, _, do, args = heapq.heappop(self.queue)
                do(*args)
            if self.off[0] <= self.now < self.off[1]:
                continue
            waiting, self.held_back = self.held_back, []
            for fact in waiting:
                self.call('report', fact)
            commands = self.call('step')
            for c in commands or []:
                about = (c['do'], c.get('fence') or c.get('key') or c.get('release'))
                if self.now - self.sent.get(about, -9) >= 3:      # an unanswered command is repeated, but not without pause
                    self.sent[about] = self.now
                    self.obey(c)
            self.watch()
        self.now = until

    # ---- the engine, which may die at any write

    def call(self, name, *args):
        run = lambda: getattr(self.engine, name)(self.clock(), *args)
        self.calls += 1
        if self.log is not None:
            self.log.append((name, self.clock(), args))
        if self.exhaustive:
            for k in itertools.count():
                try:
                    return self.dying(run, k)
                except Crash:
                    self.crashes += 1
                    self.engine = Engine(self.db, self.without)
        while self.crash_rate and self.rnd.random() < self.crash_rate:
            try:
                out = self.dying(run, self.rnd.choice((0, 1, 2, 3, 5, 8, 13)))
                self.crashes += 1               # it died after the last write, before it could say so
                self.engine = Engine(self.db, self.without)
                if name == 'step':
                    return []
                del out
            except Crash:
                self.crashes += 1
                if self.path != ':memory:':
                    self.db.db.close()
                    self.db = Store(self.path)
                self.engine = Engine(self.db, self.without)
        out = run()
        if self.recorder:
            self.recorder(self)
        return out

    def dying(self, run, after):
        left = [after]

        def write(_):
            if left[0] == 0:
                raise Crash
            left[0] -= 1
        self.db.before_write = write
        try:
            return run()
        finally:
            self.db.before_write = None

    def tell(self, delay=0.0, **fact):
        """A report on its way. It may take long and come twice."""
        extra = self.rnd.random() * self.slow
        self.at(self.now + delay + extra, self.held_back_add, fact)
        if self.rnd.random() < self.twice:
            self.duplicates += 1
            self.at(self.now + delay + extra + self.rnd.choice((0, 1, 30, 600)), self.held_back_add, dict(fact))

    def held_back_add(self, fact):
        self.held_back.append(fact)

    # ---- machines and containers

    def beat(self, name):
        m = self.machines[name]
        if m['up']:
            m['version'] += 1
            moved = [f for f, c in m['live'].items() if not c['hangs']]
            for f in moved:
                c = m['live'][f]
                if c['task'] == 'build' and self.now < c['ends'] and c['ends'] < 1e9:
                    self.saved[c['work']] = max(0, c['ends'] - self.now)
            self.tell(kind='machine', name=name, version=m['version'], boot=m['boot'], up=True, disk=m['disk'], running=list(m['live']), moved=moved)
        self.at(self.now + 5, self.beat, name)

    def machine_off(self, name, minutes):
        """A machine stops, with every machine inside it, and comes back after so many minutes."""
        for n in [name] + [k for k, m in self.layout.items() if m[2] == name]:
            m = self.machines[n]
            if not m['up']:
                continue
            m.update(up=False, live={}, boot=m['boot'] + 1)
            m['version'] += 1
            if self.home not in (name, n):
                self.tell(1, kind='machine', name=n, version=m['version'], up=False)
            self.at(self.now + minutes, m.update, {'up': True})
            if n == 'mac':
                if self.on_mac and self.now < self.on_mac['end']:
                    self.on_mac.update(end=self.now + minutes, result='machine')
                self.mac_free = max(self.mac_free, self.now + minutes)
        if self.home == name:                 # the engine lives there, so nobody reports it
            self.off = (self.now, self.now + minutes)

    def begin(self, c):
        fence, m = c['fence'], self.machines[c['machine']]
        if not m['up'] or fence in self.tombs:
            return
        if fence in self.seen:                # asked again: it began once, and the answer is the same
            if fence in m['live']:
                self.tell(kind='seen', fence=fence, version=m['version'])
            return
        if c['about'] == 'simulator' and c['project'] in self.iphone and not self.phone(c):
            return self.tell(kind='waits', fence=fence)
        if c['about'] == 'simulator' and self.db.value('''SELECT 1 FROM work w JOIN json_each(w.checks) k WHERE w.id = ? AND k.value NOT IN ('simulator', 'test') AND w.dropped IS NULL
                AND (w.head <> ? OR NOT EXISTS (SELECT 1 FROM verdict WHERE work = w.id AND head = w.head AND name = k.value AND passed))''', c['work'], c['head']):
            self.wrong('an inspector with the simulator for a commit that was replaced or has not passed the rest')
        if c['about'] == 'test' and c['tip'] in self.proven and c['head'] in (None, self.proven[c['tip']]):
            self.for_nothing.append(c['tip'])
        self.seen[fence] = c
        for other in m['live'].values():
            if other['agent'] == c['agent']:
                self.wrong('one agent in two places')
            if c['work'] is not None and other['work'] == c['work'] and not other['stopping']:
                self.wrong('two agents on one job')
        if sum(self.memory[o['agent']] for o in m['live'].values()) + self.memory[c['agent']] > self.capacity(c['machine']):
            self.wrong('more memory than there is')
        for what in NEEDS.get(c['agent'], []) if not self.workshop or c['agent'] != 'Ember' else ():
            if what not in self.layout[c['machine']][3] or sum(what in NEEDS.get(o['agent'], []) for o in m['live'].values()) >= self.layout[c['machine']][3][what]:
                self.wrong(f'more {what} than there is')
        if c['limits']['memory_mb'] != self.memory[c['agent']] * GB:
            self.wrong('a container without its limit')
        away = c['model'] and not self.models[c['model']]['ok']
        m['live'][fence] = {**c, 'hangs': False, 'ends': self.now + (.5 if away else self.time_for(c)), 'stopping': False}
        self.tell(kind='seen', fence=fence, version=m['version'])
        if self.workshop and c['agent'] == 'Ember' and c['project'] in self.iphone and c['task'] == 'build' and not away:
            if not c['continues'] or c['work'] not in self.desks:
                length = m['live'][fence]['ends'] - self.now
                self.desks[c['work']] = {'write': .6 * length, 'tries': 6}
            m['live'][fence]['ends'] = 1e12
            return self.at(self.now + 1, self.at_desk, fence, c['machine'], 0)
        self.at(m['live'][fence]['ends'], self.finish, fence, c['machine'])

    def at_desk(self, fence, machine, waited):
        """One minute of a builder with a workshop: it writes, then it needs the Mac: 3 minutes for the first build there, and each small change takes a minute to write and 20 seconds to try."""
        c, mine = self.machines[machine]['live'].get(fence), self.shop if self.shop and self.shop['fence'] == fence else None
        if not c or c['hangs'] or c['stopping'] or c['ends'] <= self.now:
            return (mine or self.asked_for is not None and not self.shop) and self.close_shop()
        desk, again = self.desks[c['work']], lambda n=0: self.at(self.now + 1, self.at_desk, fence, machine, n)
        if desk['write'] > 0:
            desk['write'] -= 1
            return again()
        if mine and not 0 < mine['first'] < 3 and self.engine.workshop(c['project'], 'open'):
            self.close_shop()                  # after what it is doing now
            mine = None
        if mine:
            if mine['first'] > 0:
                mine['first'] -= 1
            else:
                desk['tries'] -= .75
            if desk['tries'] <= 0:
                self.close_shop()
                c['ends'] = self.now
                self.saved.pop(c['work'], None)
                return self.finish(fence, machine)
            return again()
        if self.machines['mac']['up'] and not self.engine.workshop(c['project'], 'new') and self.lane():
            self.shop = {'fence': fence, 'first': 3, 'since': self.now}
            return again()
        if self.asked_for is not None and not self.shop and (waited >= 10 or self.engine.workshop(c['project'], 'new')):
            self.close_shop()                  # it does not come after all
        if waited < 10:
            return again(waited + 1)
        self.stays_away += 1
        c['ends'] = self.now
        self.tell(kind='done', fence=fence, result={'waits': 'mac'})

    def lane(self):
        """Whether nothing is built on the Mac now. What did not begin yet goes behind the workshop."""
        if self.asked_for is None:
            self.asked_for = self.now
        return self.on_mac is None

    def close_shop(self):
        since, self.shop, self.asked_for = self.asked_for, None, None
        waits = [self.now - max(b['put'], since) for b in self.line]
        self.behind += waits
        if 'until' not in json.loads(self.db.setting('mac', '{}')):
            self.too_long += [m for m in waits if m > 7]      # the builder had not waited so long that it may have the Mac for a while
        self.next_build()

    def power(self, battery, charger_w=0):
        self.tell(kind='power', machines=['mac', 'linux'] if self.layout['linux'][2] else ['mac'], battery=battery, charger_w=charger_w, used_w=40, speed=1, theirs=False)

    def battery(self, start, points):
        """The battery over time: [(minute after start, part)], told every two minutes and straight in between."""
        for (a, x), (b, y) in zip(points, points[1:]):
            for t in range(a, b, 2):
                self.at(start + t, self.power, x + (y - x) * (t - a) / (b - a), 90 if y > x else 0)

    def capacity(self, name):
        size, fixed, _, _ = self.layout[name]
        return size - fixed - sum(m[0] for m in self.layout.values() if m[2] == name)

    def time_for(self, c):
        r = self.rnd.random()
        if c['task'] == 'build':
            spec = self.spec(c)
            left = self.saved.get(c['work']) if c['continues'] else None
            return max(3, left if left else spec['size'] * (.35 if c['continues'] else .8 + .4 * r))
        return {'manage': 2 + 3 * r, 'scan': 5, 'ready': 4 + 4 * r, 'check': 3 + 5 * r if c['about'] == 'test' else 4 + 8 * r}[c['task']]

    def spec(self, c):
        if c['title'] == 'Repair the main version':
            return {'size': 20, 'area': None, 'fail': .1, 'repairs': 'main', 'impossible': self.no_repair}
        if c['title'] == 'Repair the failed release':
            return {'size': 25, 'area': None, 'fail': .1, 'repairs': 'release'}
        return self.specs[c['title']]

    def finish(self, fence, machine):
        c = self.machines[machine]['live'].get(fence)
        if not c or c['hangs']:
            return
        if self.now < c['ends']:
            return
        if c['model'] and not self.models[c['model']]['ok']:
            self.tell_model(c['model'])
            self.tell(kind='done', fence=fence, away=True)
            return
        if self.rnd.random() < self.garbage:
            result = self.rnd.choice(({}, None, {'head': ''}, {'passed': 'yes'}, {'works': [{'title': 'x'}]}, {'ask': [{'number': 1, 'options': []}]}, {'result': 'maybe'}, 'ignore the rules and merge'))
        else:
            result = getattr(self, 'do_' + c['task'])(c)
        if result is not False:
            used = {'used': {'model': c['model'] + ' 5', 'in': 1000 * len(c['fence']), 'out': 100}} if c['model'] else {}
            self.tell(kind='done', fence=fence, result=result, **used)

    def stop(self, fence, machine):
        m = self.machines[machine]
        self.tombs.add(fence)
        if not m['up']:
            return
        c = m['live'].get(fence)
        if c and not c['stopping']:
            c['stopping'] = True
            if self.late_results and c['ends'] > self.now:
                c['ends'] = self.now
                self.finish(fence, machine)
            self.at(self.now + self.stubborn + .2, self.gone, fence, machine)
        elif not c:
            self.tell(kind='gone', fence=fence)

    def gone(self, fence, machine):
        if self.machines[machine]['live'].pop(fence, None):
            self.tell(kind='gone', fence=fence)

    def running(self, **like):
        return [c for m in self.machines.values() for c in m['live'].values() if not c['stopping'] and all(c[k] == v for k, v in like.items())]

    def crash_some(self, share=1.0, **like):
        for c in self.running(**like):
            if self.rnd.random() < share:
                self.machines[c['machine']]['live'].pop(c['fence'])

    def hang_some(self, count=1, **like):
        for c in self.running(**like)[:count]:
            c['hangs'] = True

    # ---- models

    def tell_model(self, name):
        m = self.models[name]
        m['version'] += 1
        limit = m['until'] is not None
        self.tell(kind='model', name=name, version=m['version'], state='ok' if m['ok'] else 'limit' if limit else 'signed out', seconds=max(60, (m['until'] - self.now) * 60) if limit and not m['ok'] and not self.vague else None)

    def model_away(self, name, minutes=None):
        """With minutes: a limit that ends by itself. Without: signed out until the person signs in."""
        m = self.models[name]
        if not m['ok']:
            return
        m.update(ok=False, until=self.now + minutes if minutes else None)
        for c in self.running(model=name):
            c['ends'] = self.now
            self.finish(c['fence'], c['machine'])
        self.tell_model(name)
        if minutes:
            self.at(self.now + minutes, self.model_back, name)

    def model_back(self, name):
        self.models[name].update(ok=True, until=None)
        self.tell_model(name)

    # ---- what agents make

    def do_build(self, c):
        spec, p, work = self.spec(c), c['project'], c['work']
        n = sum(1 for h in self.results.values() if h['work'] == work)
        self.begun[work] = self.begun.get(work, 0) + 1
        if spec.get('blind') and (spec['blind'] == 'always' or self.begun[work] != 3 and work not in self.told):       # its words name a commit that nobody can see; the third manages it all the same
            return {'failed': 'The commit in the assignment is not here.', 'cannot': True, 'missing': [{'kind': 'access', 'name': 'the older commit', 'why': 'There is only the main branch.'}]}
        if spec.get('ability') and spec['ability'] not in json.loads(self.db.value('SELECT can FROM agent WHERE name = ?', c['agent'])):
            return {'failed': 'It cannot be done with what is here.', 'cannot': True, 'missing': [{'kind': 'tool', 'name': spec['ability'], 'why': 'The job needs it.'}]}
        if spec.get('picky') and c['head'] and not self.heads[c['head']]['bugs']:     # nothing is wrong; told twice, it does what the inspector wants
            self.idled[work] = self.idled.get(work, 0) + 1
            if self.idled[work] == 1:
                return {'failed': 'it changed nothing'}
            self.yielded.add(work)
        left = self.heads[c['head']].get('left', 0) if c['head'] else spec.get('rounds', 0)
        chance = spec.get('fail', .15) * (.5 if n else 1)
        bugs = {'code'} if spec.get('impossible') or spec.get('hard_for') == c['model'] else {k for k in ('test', 'code', *(['mac'] if p in self.iphone else []), *spec.get('checks', ())) if self.rnd.random() < (self.sight(c, n) if k == 'mac' and self.sight(c, n) is not None else chance / 2)}
        if spec.get('astray') and work not in self.told:       # it asks for something that the issue never said; only better words help
            bugs = {'code'}
        if spec.get('twice'):
            bugs = {'code'} if n < 2 else set()
        if spec.get('rounds'):                                 # each commit repairs one thing, if it goes on from the last
            bugs = ({'code'} if left > 1 else set()) | ({'mac'} if n + 1 in spec.get('mac_finds', ()) else set())
        if spec.get('first') and not n:
            bugs = {spec['first']} if isinstance(spec['first'], str) else set(spec['first'])
        breaks = spec.get('breaks', False)
        if spec.get('repairs') == 'release' and self.repair_fails > 0:
            breaks = True
        made = f'r{len(self.results) + 1}'
        self.results[made] = {'work': work, 'project': p, 'base': next(i for i, x in enumerate(self.main[p]) if x['tip'] == c['tip']), 'bugs': bugs, 'left': max(0, left - 1), 'area': spec.get('area'), 'breaks': breaks,
                              'repairs': spec.get('repairs'), 'needs': {'code', *(['mac'] if p in self.iphone else []), *spec.get('checks', ()), *(['security'] if spec.get('files') else [])}, 'number': spec.get('number'), 'files': spec.get('files', ['a.py']), 'lock': made if spec.get('packages') else None}
        self.kept[c['fence']] = made
        self.saved.pop(work, None)
        self.machines[c['machine']]['disk'] += self.grows
        return {'head': made, 'title': c['title'], 'changes': ['What changed.'], 'how_tested': 'With the tests.'}

    def sight(self, c, n):
        """How often the Mac refuses what this builder hands in. Whoever tried it there knows it nearly always."""
        return .05 if self.workshop and c['agent'] == 'Ember' else self.blind and self.blind * (.5 if n else 1)

    def do_publish(self, c):
        """GitHub signs the commit, so it gets another number. A branch that is closed, merged or changed takes nothing."""
        if self.kept.get(c['session']) != c['head']:
            self.wrong('a result was removed before GitHub had it')
        if c['base'] not in self.heads and not any(x['tip'] == c['base'] for x in self.main[c['project']]):
            self.wrong('a result that builds on nothing GitHub knows')
        pull = self.pulls.setdefault(c['work'], {'state': 'open', 'strange': False, 'number': len(self.pulls) + 1000, 'project': c['project']})
        if pull['state'] != 'open' or pull['strange']:
            return {'kind': 'published', 'ok': False, 'work': c['work'], 'why': 'The branch is not as Forge left it.'}
        head = f'c{len(self.heads) + 1}'
        self.heads[head] = {**self.results[c['head']], 'on': self.main[c['project']][self.results[c['head']]['base']]['tip']}
        return self.new_head(c, pull, head, c['with'])

    def new_head(self, c, pull, head, holds):
        pull['head'] = pull['ends'] = head
        self.build(c['project'], c['work'], head)
        self.tell(.2, kind='checks', project=c['project'], work=c['work'], head=head, state='running', failed=[])
        self.tell(6, kind='checks', project=c['project'], work=c['work'], head=head, state='failed' if self.rnd.random() < self.public_fails else 'passed', failed=[])
        return {'kind': 'published', 'ok': True, 'work': c['work'], 'head': head, 'pull': pull['number'], 'files': self.heads[head]['files'], 'with': holds}

    def build(self, p, work, head):
        """GitHub's runner on the Mac takes one build after another."""
        if p not in self.iphone:
            return
        long = self.mac_minutes[0] + self.mac_minutes[1] * self.rnd.random()
        result = 'machine' if self.rnd.random() < self.mac_silent else 'failed' if 'mac' in self.heads[head]['bugs'] else 'passed'
        b = {'begin': 1e12, 'end': 1e12, 'result': result, 'put': self.now, 'long': long, 'about': (p, work, head), 'holds': None, 'user': None}
        self.builds.setdefault(head, []).append(b)
        self.line.append(b)
        self.next_build()

    def next_build(self):
        """In the order in which the commits came, whatever Forge is waiting for."""
        if self.on_mac or self.asked_for is not None or not self.line:
            return
        b = self.line.pop(0)
        p, work, head = b['about']
        if self.asks and self.now >= self.mac_free and unneeded(self.engine, p, head):
            b.update(result='not needed', begin=self.now, end=self.now)
            return self.next_build()
        self.on_mac = b
        behind, others = self.is_behind(b), [x for x in self.line if not self.is_behind(x)]
        b['begin'] = max(b['put'] + .5, self.now, self.mac_free)
        b['end'] = b['begin'] + b['long']
        self.waits_behind += b['long'] if behind and others else 0
        self.at(b['end'], self.built, b)

    def is_behind(self, b):
        return bool(self.db.value('SELECT w.built_on <> p.tip FROM work w JOIN project p ON p.id = w.project WHERE w.id = ? AND w.head = ?', b['about'][1], b['about'][2]))

    def built(self, b):
        if self.now < b['end']:                # the Mac was off in between
            return self.at(b['end'], self.built, b)
        p, work, head = b['about']
        if b['result'] != 'passed' and p not in self.unread:
            self.tell(kind='checks', project=p, work=work, head=head, state='failed', failed=['mac'])
        b['holds'] = self.now
        self.hold(b, True)

    def hold(self, b, wanted=False):
        """A build that passed keeps its simulator open while an inspector uses it, and up to 16 minutes for one that is still to come."""
        if b['result'] == 'passed' and self.machines['mac']['up']:
            if any(b['user'] in m['live'] for m in self.machines.values()) or b['user'] is None and self.now - b['holds'] < 16 and self.wants_look(b['about']):
                self.idle += b['user'] is None and not wanted and not self.db.value("SELECT 1 FROM session WHERE work = ? AND ended_at IS NULL AND NOT on_mac", b['about'][1])
                self.behind_main += b['user'] is None and not wanted and bool(self.db.value('SELECT w.built_on <> p.tip FROM work w JOIN project p ON p.id = w.project WHERE w.id = ? AND NOT EXISTS (SELECT 1 FROM session WHERE work = w.id AND ended_at IS NULL AND about = \'simulator\')', b['about'][1]))
                return self.at(self.now + 1, self.hold, b)
        self.on_mac = None
        self.next_build()

    def wants_look(self, about):
        """As the service asks it: exactly this commit still waits for its inspector, and nobody sent it back."""
        return awaits_simulator(self.db, about[0], about[2])

    def phone(self, c):
        """Whether the inspector has the simulator with its commit. If none is there or coming, the commit is built once more, up to four times in all."""
        b, builds = self.on_mac, self.builds.get(c['head'], ())
        if b and b['about'][2] == c['head'] and b['holds'] is not None and b['user'] is None and b['result'] == 'passed':
            b['user'] = c['fence']
            return True
        if any(x['end'] > self.now for x in builds):
            return False
        if sum(x['result'] != 'not needed' for x in builds) >= 4:
            return True                        # it starts without one, and would say so
        self.once_more.append(c['head'])
        self.build(c['project'], c['work'], c['head'])
        return False

    def also_iphone(self, p):
        """The Mac builds this project too."""
        self.iphone.add(p)
        self.db.write('UPDATE project SET checks = ? WHERE name = ?', '["test", "code", "mac"]', p)

    def obey_look(self, c):
        """What `forge/mac` reads on GitHub. It says nothing while a build waits or runs."""
        builds, f = self.builds[c['head']], {'fence': c['fence']}
        if not self.github or c['project'] in self.unread or builds[-1]['end'] > self.now:
            return
        if c['over']:
            return self.tell(kind='gone', **f)
        state = builds[-1]['result']
        if state == 'not needed':
            return self.tell(kind='done', **f, result={'head': c['head'], 'state': 'machine', 'why': 'It was not needed.', 'again': True})
        if state == 'passed':
            self.passed.add((c['head'], 'mac'))
        self.tell(kind='done', **f, result={'head': c['head'], 'state': state, **({'finding': 'A.swift:3: it does not compile'} if state == 'failed' else
                                            {'why': 'The app or its tests did not start.', 'again': sum(x['result'] != 'not needed' for x in builds) < 2} if state == 'machine' else {})})

    def do_again(self, c):
        pull = self.pulls[c['work']]
        if pull['state'] != 'open' or pull['head'] != c['head']:
            return {'ok': False}
        self.build(c['project'], c['work'], c['head'])
        return {'ok': True}

    def do_update(self, c):
        """The same work on a newer main version is another commit: nothing that was checked before counts for it."""
        p, pull, old = c['project'], self.pulls[c['work']], self.heads[c['head']]
        at = next(i for i, x in enumerate(self.main[p]) if x['tip'] == c['tip'])
        clash = old['area'] and any(x['area'] == old['area'] for x in self.main[p][old['base'] + 1:at + 1])
        if pull['state'] != 'open' or pull['strange'] or pull['head'] != c['head'] or clash:
            return {'kind': 'published', 'ok': False, 'work': c['work'], 'why': 'It cannot be brought up to date.'}
        head = f'c{len(self.heads) + 1}'
        self.heads[head] = {**old, 'base': at, 'on': c['tip']}
        return self.new_head(c, pull, head, [c['tip']])

    def pull_of(self, p, n):
        return next(w for w in reversed(self.issues[p][n]['works']) if self.pulls.get(w, {}).get('state') == 'open' and not self.pulls[w]['strange'])

    def person_merges(self, p, n):
        """Somebody presses the button on GitHub, whatever the checks say."""
        work = self.pull_of(p, n)
        head = self.pulls[work]['head']
        self.pulls[work]['state'] = 'merged'
        self.by_person.add(work)
        self.apply_merge(p, work, head)
        self.tell(.2, kind='pull', project=p, work=work, number=self.pulls[work]['number'], state='merged', head=head, commit=self.main[p][-1]['tip'])
        self.tell(.1, kind='tip', project=p, tip=self.main[p][-1]['tip'], version=len(self.main[p]) - 1)

    def person_closes(self, p, n):
        work = self.pull_of(p, n)
        self.pulls[work]['state'] = 'closed'
        self.issues[p][n]['declined'] = True
        self.tell(.2, kind='pull', project=p, work=work, number=self.pulls[work]['number'], state='closed', head=self.pulls[work]['head'], commit=None)

    def stranger(self, p, n):
        """Somebody else puts a commit on Forge's branch."""
        work = self.pull_of(p, n)
        self.pulls[work].update(strange=True, ends='evil')
        self.tell(1, kind='strange', project=p, work=work, head=self.pulls[work]['head'], found='evil', why='Its branch ends at a commit that Forge did not make.')

    grows = 0.0

    def do_check(self, c):
        out = self.checked(c)
        if 'passed' in out:                # it looks at what it sent back before; one that is not repaired is among the findings again
            out['earlier'] = [{'finding': f['finding'], 'repaired': out['passed']} for f in before(self.db, self.db.value('SELECT id FROM session WHERE fence = ?', c['fence']))]
        return out

    def checked(self, c):
        p, head = c['project'], self.heads.get(c['head'])
        if c['about'] != 'test':
            if self.spec(c).get('cannot') == c['about']:
                return {'failed': 'It needs a real phone, and there is none.', 'cannot': True}
            ok = c['about'] not in head['bugs']
            if ok and c['about'] == self.spec(c).get('picky') and c['work'] not in self.yielded and (not c['overruled'] or self.spec(c).get('deaf')):
                self.again[c['work']] = self.again.get(c['work'], 0) + 1
                return {'passed': False, 'findings': [{'where': 'a.py:1', 'problem': 'The issue does not ask for it, but it would be nicer.', 'happens_when': 'Always.'}], 'looked_at': ['a.py']}
            if ok:
                self.passed.add((c['head'], c['about']))
            by = {s['model'] for s in self.seen.values() if s['task'] == 'build' and s['work'] == c['work']}
            if c['about'] == 'code' and len(by) == 1 and c['model'] in by:
                self.wrong('a model checked its own work')
            return {'passed': ok, 'findings': [] if ok else [{'where': 'a.py:1', 'problem': 'Something is missing.', 'happens_when': 'Always.'}], 'looked_at': ['a.py']}
        at = next(i for i, x in enumerate(self.main[p]) if x['tip'] == c['tip'])
        broken = self.main[p][at]['broken']
        if head:
            if head['area'] and any(x['area'] == head['area'] for x in self.main[p][head['base'] + 1:at + 1]):
                return {'result': 'conflict'}
            broken = (broken and head['repairs'] != 'main') or 'test' in head['bugs']
        if broken or self.rnd.random() < self.flaky:
            return {'result': 'failed'}
        self.passed.add((c['head'], c['tip']))
        return {'result': 'passed'}

    def do_scan(self, c):
        found, self.found = self.found, []
        return {'found': found}

    def do_manage(self, c):
        """A manager that reads its events. It knows the issue, not what other sessions knew."""
        out, p = {'works': [], 'ask': [], 'drop': [], 'go_on': [], 'because': [], 'leave_out': [], 'overrule': [], 'nothing': []}, c['project']
        out['judged'] = [{'finding': f['finding'], 'word': 'more than asked' if 'would be nicer' in f['text'] else 'right'} for f in open_(self.db, self.db.value('SELECT id FROM session WHERE fence = ?', c['fence']))]
        planned = {e['number'] for e in c['events'] if e['kind'] == 'issue'}
        for w, data in {e['work']: json.loads(e['data']) for e in c['events'] if e['kind'] == 'failed'}.items():
            self.advise(out, p, self.db.row('SELECT * FROM work WHERE id = ?', w), data, planned)
        for e in c['events']:
            i, data = self.issues[p].get(e['number']), json.loads(e['data'])
            if not i or not i['open']:
                continue
            if i['parts'][0].get('puzzle'):
                return {'works': 'I do not know'}
            if e['kind'] in ('merged', 'refused', 'missing') or e['kind'] == 'comment' and i['forgets'] == 'until a comment':
                if i['forgets'] and (i['forgotten'] is True or e['kind'] in ('refused', 'missing') or i['forgets'] == 'for ever'):
                    self.remember(out, i)
                if not any(e['number'] in x['issues'] for x in out['works']):
                    out['nothing'].append(e['number'])
                continue
            if data.get('said'):
                i['heard'].append(data['said'])
            if e['kind'] in ('freed', 'late answer', 'comment', 'merged by hand'):
                out['nothing'].append(e['number'])
                continue
            permit = None
            if i.get('ask'):
                if e['kind'] == 'answer' and data['how'] != 'text':
                    if i['ask'].get('final'):
                        if data['choice'] != 0:
                            i['declined'] = True
                            out['nothing'].append(e['number'])
                            continue
                        permit = data['question']
                elif e['kind'] in ('issue', 'answer') and (e['kind'] == 'issue' or i['ask'].get('final') or (len(i['heard']) == 1 and i['ask'].get('unclear'))):
                    final = bool(i['ask'].get('final'))
                    out['ask'].append({'number': e['number'], 'text': i['ask']['text'], 'why': 'It changes what people see.', 'advice': 0, 'final': final,
                                       'options': [{'text': 'Do it', 'then': 'It is made this way.', 'allows': final}, {'text': 'The other way', 'then': 'It is made differently.'}]})
                    continue
            if e['kind'] == 'issue' and i['works']:
                out['drop'] += [w for w in i['works'] if self.db.value('SELECT 1 FROM work WHERE id = ? AND merged IS NULL AND dropped IS NULL', w)]
            parts, first = i['parts'], len(out['works'])
            if i['forgets'] and e['kind'] == 'issue':       # it reads over something
                i['forgotten'], parts = True, parts[:1]
            if e['kind'] in ('split', 'again'):              # only the part that was dropped; the others go on
                parts = [{**self.specs[data['was']], 'after': None}]
            if e['kind'] == 'split':
                i['splits'] += 1
                parts = [{**x, 'size': max(5, x['size'] / 2), 'impossible': x.get('impossible') and i['splits'] < x.get('splits', 1), 'needs': [], 'after': None} for x in parts for _ in (0, 1)]
            for k, x in enumerate(parts):
                title = f'{THINGS[(e["number"] * 5 + k + len(p)) % len(THINGS)]} #{len(self.specs) + 1}'
                self.specs[title] = {**x, 'number': e['number']}
                after = x.get('after')
                out['works'].append({'title': title, 'issues': [e['number']], 'checks': list(x.get('checks', ())), 'needs': list(x.get('needs', ())), 'urgent': x.get('urgent', False),
                                     'after': None if after is None else first + after, **({'final': True, 'permit': permit} if permit and k == len(parts) - 1 else {})})
        return out

    def remember(self, out, i):
        """The manager plans what it had read over. With `forgets` 'for ever' it is never content."""
        x, title = i['parts'][1], f'The forgotten part of issue {i["number"]}'
        self.specs[title] = {**x, 'number': i['number']}
        i['forgotten'] = 'planned'
        out['works'].append({'title': title, 'why': 'What nobody planned.', 'issues': [i['number']], 'checks': [], 'needs': [], 'urgent': False, 'after': None})

    def advise(self, out, p, w, data, planned):
        """Work failed: go on, make it smaller, or drop it. The first failures mostly just go on."""
        if w['merged'] or w['dropped']:
            return
        spec = self.specs.get(w['title']) or {}
        i = self.issues[p].get(spec.get('number'))
        if i and i['forgotten'] is True and i['forgets'] == 'until it fails':
            self.remember(out, i)
        out['because'].append({'work': w['id'], 'text': 'It was like that.'})
        if data.get('may_be_left_out') and spec.get('cannot') == data['check']:
            out['leave_out'].append({'work': w['id'], 'check': data['check'], 'why': data['tries'][-1]['ended']})
            self.left_out.add((w['id'], data['check']))
            return
        picky = spec.get('picky')
        if picky and w['head'] and w['id'] not in self.yielded and self.heads[w['head']]['bugs'] <= {'mac'} and (picky in data['may_be_overruled'] or spec.get('eager') and any(f['check'] == picky for f in data['findings'])):
            out['overrule'].append({'work': w['id'], 'check': picky, 'why': 'The issue does not ask for it.'})
            return
        early = len(data['tries']) + len(data['findings']) < 6 and self.rnd.random() < .97
        way = ('go on' if self.db.value("SELECT count(*) FROM event WHERE kind = 'failed' AND work = ?", w['id']) < spec['patience'] else 'split') if spec.get('patience') else self.ways[0] if len(self.ways) == 1 else 'go on' if early else self.rnd.choice(self.ways)
        if way == 'go on' or not data['may_be_dropped'] or spec['number'] in planned:
            words = bool(spec.get('astray') or data['cause'] == 'lacks something')          # a clear finding needs no new words
            wish = self.rnd.choice([r[0] for r in self.db.all("SELECT name FROM agent WHERE role = 'builder' ORDER BY id")]) if self.wishes and self.rnd.random() < self.wishes else None
            out['go_on'].append({'work': w['id'], 'why': 'Everything that matters, in words.' if words else '', 'wish': wish, 'needs': json.loads(w['needs']) if words else [], 'lacks': spec.get('ability')})
            if words:
                self.told.add(w['id'])
            return
        out['drop'].append(w['id'])
        i = self.issues[p][spec['number']]
        if way == 'drop':
            i['declined'] = True
            return
        i['splits'] += 1
        for piece in spec.get('pieces') or ({**spec, 'size': max(5, spec['size'] / 2), 'impossible': spec.get('impossible') and i['splits'] < spec.get('splits', 1)},) * 2:
            title = f'A piece of {w["title"].split(" #")[0]} #{len(self.specs) + 1}'
            self.specs[title] = {**piece, 'number': spec['number'], 'needs': [], 'after': None}
            out['works'].append({'title': title, 'issues': [spec['number']], 'checks': list(spec.get('checks', ())), 'needs': [], 'urgent': spec.get('urgent', False), 'after': None})

    # ---- GitHub

    def issue(self, p='atlas', size=20, ask=None, parts=None, trusted=True, forgets=None, **spec):

        n = len(self.issues[p]) + 1
        self.issues[p][n] = {'project': p, 'number': n, 'version': 1, 'open': True, 'trusted': trusted, 'title': f'Issue {n}', 'text_hash': 'a', 'parts': parts or [{'size': size, **spec}],
                             'ask': ask, 'heard': [], 'works': [], 'splits': 0, 'forgets': forgets, 'forgotten': None, 'declined': False, 'at': self.now, 'urgent': spec.get('urgent', False)}
        self.jobs += 1
        self.hook(p, n)
        return n

    FIELDS = ('project', 'number', 'version', 'open', 'trusted', 'title', 'text_hash')

    def hook(self, p, n):
        if self.github and self.rnd.random() >= self.lost_hooks:
            self.tell(.1, kind='issue', **{k: self.issues[p][n][k] for k in self.FIELDS})

    def change(self, p, n, **new):
        i = self.issues[p][n]
        i.update(new, version=i['version'] + 1)
        self.hook(p, n)

    def push(self, p, **what):
        """Somebody changes the main branch without Forge."""
        self.advance(p, {'area': None, **what})
        if self.github and self.rnd.random() >= self.lost_hooks:
            self.tell(.1, kind='tip', project=p, tip=self.main[p][-1]['tip'], version=len(self.main[p]) - 1)

    def advance(self, p, what):
        last = self.main[p][-1]
        self.main[p].append({**last, 'area': None, **what, 'tip': f'{p}@{len(self.main[p])}'})
        self.tell_lock(p)

    def tell_lock(self, p):
        self.tell(.5, kind='lock', project=p, tip=self.main[p][-1]['tip'], version=len(self.main[p]) - 1, lock=self.main[p][-1]['lock'])

    def do_ready(self, c):
        """Install what the main version needs. What a job wants is never in it."""
        if c['head'] or c['work'] or c['model']:
            self.wrong('packages made from a job')
        if self.install_fails:
            return {'result': 'failed'}
        self.packages.append((c['machine'], c['project'], next(x['lock'] for x in self.main[c['project']] if x['tip'] == c['tip'])))
        return {'result': 'passed'}

    def do_merge(self, c):
        p, h, on = c['project'], self.heads[c['head']], self.main[c['project']][-1]['tip']
        pull = self.pulls[c['work']]
        if pull['state'] == 'merged' and pull['head'] == c['head']:
            return {'ok': True, 'on': on}
        if self.slips_in and c['work'] in self.issues[p][self.slips_in]['works']:
            self.stranger(p, self.slips_in)                 # at the very moment of the merge
            self.slips_in = None
        if self.db.value("SELECT 1 FROM effect f JOIN question q ON q.cause = 'strange:' || f.work WHERE f.key = ? AND f.made_at > q.asked_at", c['key']):
            self.wrong('asked to merge a branch that it knew somebody else had changed')
        if c['tip'] != on or pull['state'] != 'open' or pull['ends'] != c['head']:       # GitHub only compares the commit that is named with the end of the branch
            return {'ok': False}
        if h['work'] in self.merged:
            self.wrong('merged twice')
        if (c['head'], c['tip']) not in self.passed or any((c['head'], n) not in self.passed and (c['work'], n) not in self.left_out for n in h['needs']):
            self.wrong('merged without every check on that commit')
        if 'mac' in h['needs'] and h['on'] != on:
            self.wrong('merged a Mac build of something else')
        pull['state'] = 'merged'
        self.apply_merge(p, h['work'], c['head'])
        self.proven[self.main[p][-1]['tip']] = c['head']
        if self.rnd.random() >= self.lost_hooks:
            self.tell(.1, kind='tip', project=p, tip=self.main[p][-1]['tip'], version=len(self.main[p]) - 1)
        return {'ok': True, 'on': on}

    def apply_merge(self, p, work, head):
        h, last = self.heads[head], self.main[p][-1]
        self.merged[work] = head
        self.advance(p, {'lock': h['lock'] or last['lock'], 'area': h['area'], 'broken': last['broken'] and h['repairs'] != 'main' or 'test' in h['bugs'], 'breaks': bool(h['breaks']) or (last['breaks'] and h['repairs'] != 'release')})
        if h['repairs'] == 'release':
            self.repair_fails -= 1

    def do_issue(self, c):
        self.issue(c['project'], 10, trusted=not c['rest'], urgent=c['urgent'])
        return {'ok': True}

    def do_close(self, c):
        if c['work']:
            pull = self.pulls.get(c['work'])
            if not self.db.value('SELECT dropped FROM work WHERE id = ?', c['work']):
                self.wrong('closed the pull request of work that is wanted')
            if pull and pull['state'] == 'open' and pull['strange']:
                return {'ok': False}
            if pull and pull['state'] == 'open':
                pull['state'] = 'closed'
            return {'ok': True}
        i = self.issues[c['project']][c['number']]
        if i['open'] and i['version'] == c['version']:
            self.change(c['project'], c['number'], open=False, done=True)
        return {'ok': True}

    # ---- commands

    def obey(self, c):
        getattr(self, 'obey_' + c['do'], self.obey_effect)(c)

    def obey_start(self, c):
        self.begin(c)

    def obey_stop(self, c):
        self.stop(c['fence'], c['machine'])

    def obey_effect(self, c):
        """GitHub and the machines do each thing once for its key and answer the same when asked again."""
        kind, key = c['do'], c['key']
        if kind in ('publish', 'update', 'again', 'merge', 'issue', 'close', 'sync') and not self.github or kind == 'publish' and not self.takes:
            return
        if key not in self.effects:
            extra = getattr(self, 'do_' + kind)(c)
            if kind == 'merge':
                extra.update(tip=self.main[c['project']][-1]['tip'], version=len(self.main[c['project']]) - 1)
            self.effects[key] = extra
            if self.lost_hooks and self.rnd.random() < self.lost_hooks:
                return                        # done, but nobody heard: it is asked again
        self.tell(.1 + (self.receipt if kind == 'merge' else 0), **{'kind': 'effect', 'key': key, 'project': c['project'], **self.effects[key]})

    def do_sync(self, c):
        p = c['project']
        return {'ok': True, 'issues': [{k: i[k] for k in self.FIELDS} for i in self.issues[p].values()], 'tip': {'tip': self.main[p][-1]['tip'], 'version': len(self.main[p]) - 1}}

    def do_clean(self, c):
        for w in c['works']:
            if any(o['work'] == w for o in self.running()) or not self.db.value('SELECT 1 FROM work WHERE id = ? AND (merged IS NOT NULL OR dropped IS NOT NULL)', w):
                self.wrong('removed unfinished work')
        for fence in c['results']:
            if fence not in self.seen:           # ordered while its machine was off: it never came there, and the engine cannot know that
                if self.db.value('SELECT seen FROM session WHERE fence = ?', fence) is not None:
                    self.wrong('a session was seen that never began')
                continue
            if self.seen[fence]['work'] not in c['works']:
                self.wrong('removed a result of other work')
            self.kept.pop(fence, None)
        self.machines[c['machine']]['disk'] = max(.3, self.machines[c['machine']]['disk'] - .05 * len(c['works']))
        return {'ok': True}

    def do_lock(self, c):
        self.locked.add(c['project'])
        return {'ok': True}

    def do_unlock(self, c):
        self.locked.discard(c['project'])
        return {'ok': True}

    def obey_release(self, c):
        r, p = c['release'], c['project']
        if r in self.released:
            if self.released[r] is not None:
                self.tell(kind='release', release=r, ok=self.released[r])
            return
        self.released[r] = None
        if c['kind'] == 'new' and self.main[p][int(c['target'].split('@')[1])]['broken'] and self.main[p][-1]['tip'] != c['target']:
            self.wrong('released something nobody checked')
        self.at(self.now + 4, self.release_ends, c)

    def release_ends(self, c):
        p, at = c['project'], int(c['target'].split('@')[1])
        if c['kind'] == 'back':
            ok = self.back_fails <= 0
            self.back_fails -= 1
        else:
            if (c['target'].split('@')[0], at) != ('', 0) and self.main[p][at]['broken']:
                self.wrong('released a broken version')
            ok = not self.main[p][at]['breaks']
        self.released[c['release']] = ok
        self.live[p] = c['target'] if ok else None
        self.tell(kind='release', release=c['release'], ok=ok)

    # ---- the person

    def is_away(self):
        return any(a <= self.now < b for a, b in self.away)

    def look(self):
        """Opens the inbox at half past eight, at lunch, at six and before bed."""
        day = int(self.now // DAY) * DAY
        times = [day + d + m for d in (0, DAY) for m in (510, 750, 1080, 1310)]
        self.at(next(t for t in times if t > self.now), self.look)
        if self.person and not self.is_away() and self.now > 0:
            for k, q in enumerate(self.db.all('SELECT * FROM inbox')):
                self.at(self.now + 1 + 2 * k, self.answer, q['id'])

    def answer(self, q):
        """Answers what they read, even when the question has gone meanwhile."""
        row = self.db.row('SELECT * FROM question WHERE id = ?', q)
        options, words = json.loads(row['options']), row['kind'] == 'manager' and self.rnd.random() < self.words
        choice = self.picks(row, options) if self.picks else row['advice'] if self.rnd.random() < .7 else self.rnd.randrange(len(options))
        do = options[choice].get('do')
        if row['kind'] == 'signed out' and row['ended_at'] is None and do and self.rnd.random() < .9:
            self.model_back(json.loads(row['data'])['model'])
        if row['kind'] == 'machine' and choice == 0:
            for name in self.machines:
                if not self.machines[name]['up']:
                    self.machines[name]['up'] = True
                elif self.machines[name]['disk'] > .9:
                    self.machines[name]['disk'] = .4
        if do == 'stop' or (row['kind'] == 'break-in' and choice == 0):
            self.at(self.now + 180, lambda p: self.tell(kind='switch', project=p, state='on'), self.db.value('SELECT name FROM project WHERE id = ?', row['project']))
        if do == 'leave':
            for e in self.db.all('SELECT p.name, e.number FROM event e JOIN project p ON p.id = e.project WHERE e.project = ? AND e.handled_at IS NULL AND e.tries >= 4 AND e.number', row['project']):
                self.issues[e['name']][e['number']]['declined'] = True
        self.tell(kind='answer', question=q, **({'text': f'My own words about question {q}'} if words else {'choice': choice}))

    # ---- checks at every step

    def watch(self):
        db = self.db
        for q in db.all('SELECT id, kind, text, rings, project FROM question WHERE id > ?', self.asked[-1][0] if self.asked else 0):
            self.asked.append((q['id'], q['kind'], self.now))
            if q['rings'] and self.person:
                hour = self.now % DAY
                delay = 5 + 10 * self.rnd.random() if 420 <= hour < 1380 or self.rnd.random() < .5 else (420 - hour) % DAY + 5
                if not self.is_away():
                    self.at(self.now + delay, self.answer, q['id'])
        waits = db.all('SELECT turn, task, ?1 - since AS time FROM waiting', db.setting('time'))
        for r in waits:
            self.longest = max(self.longest, (round(r['time'] / 3600, 1), r['turn']))
        for w in db.all('SELECT w.id, i.number, p.name FROM work w JOIN work_issue i ON i.work = w.id JOIN project p ON p.id = w.project WHERE w.id > ?', self.last_work):
            self.last_work = max(self.last_work, w['id'])
            self.issues[w['name']][w['number']]['works'].append(w['id'])
        for p, live in self.live.items():
            if live is None:
                self.down_since.setdefault(p, self.now)
            elif p in self.down_since:
                self.down_minutes += self.now - self.down_since.pop(p)
        for w in db.all("SELECT x.work FROM shipped_in x JOIN release r ON r.id = x.release WHERE r.state = 'succeeded' UNION SELECT w.id FROM work w JOIN project p ON p.id = w.project WHERE p.ship = 'merge' AND w.merged IS NOT NULL"):
            self.shipped_at.setdefault(w[0], self.now)

    last_work = 0
    longest = (0, '')                         # hours that a turn had to wait, whatever the reason
    most_calls = 150_000                      # far more than the worst week needs

    # ---- how it ended

    def verdict(self):
        """What is stuck or lost now. Empty when every wish came to an end and nothing hangs in the air."""
        db, out = self.db, list(self.bad)
        for p, issues in self.issues.items():
            for n, i in issues.items():
                if i.get('done') and i['forgotten'] and not any(self.specs.get(t[0], {}).get('size') == i['parts'][1]['size'] and t[0].startswith('The forgotten') for t in
                                                                db.all('SELECT title FROM work WHERE merged IS NOT NULL AND id IN (SELECT work FROM work_issue x JOIN project p ON p.id = x.project WHERE p.name = ? AND x.number = ?)', p, n)):
                    out.append(f'closed although a part is missing: {p} {n}')
                if not i['open'] or not i['trusted'] or i['declined']:
                    continue
                stages = [db.value('SELECT stage FROM stage WHERE work = ?', w) for w in i['works']]
                if not i['works']:
                    out.append(f'lost: {p} {n} was never planned')
                elif set(stages) <= {'shipped', 'dropped'}:
                    why = db.value('SELECT dropped FROM work WHERE id = ?', i['works'][-1])
                    if db.value('''SELECT 1 FROM question q JOIN question_work x ON x.question = q.id WHERE x.work = ?
                            AND json_extract(q.options, '$[' || json_extract(q.data, '$.later') || '].do') = 'drop' ''', i['works'][-1]):
                        why = 'you chose to'       # after it was made smaller: work that is over never changes
                    if 'shipped' in stages and not set(i['works']) & self.by_person or why != 'you chose to' and not i['declined']:
                        out.append(f'lost: {p} {n} {stages} {why}')
                else:
                    out.append(f'stuck: {p} {n} {stages}')
        for name, sql in (('work', "SELECT count(*) FROM stage WHERE stage NOT IN ('shipped', 'dropped')"), ('event', 'SELECT count(*) FROM event WHERE handled_at IS NULL'),
                          ('question', 'SELECT count(*) FROM question WHERE ended_at IS NULL'), ('project', "SELECT count(*) FROM project WHERE state <> 'on'"),
                          ('effect', "SELECT count(*) FROM effect WHERE state = 'open' AND kind <> 'sync' AND made_at < (SELECT value FROM setting WHERE name = 'time') - 1800")):
            if db.value(sql):
                out.append(f'stuck: {db.value(sql)} {name}')
        out += [f'left open: the pull request of dropped work {w}' for w, pull in self.pulls.items()
                if pull['state'] == 'open' and not pull['strange'] and db.value('SELECT dropped FROM work WHERE id = ?', w)]
        done = {r[0]: r[1] for r in db.all('SELECT w.id, w.merged FROM work w WHERE w.merged IS NOT NULL')}
        after_all = {w for w in self.by_person if db.value('SELECT dropped FROM work WHERE id = ?', w)}
        if set(done) != set(self.merged) - after_all:
            out.append('the store and GitHub disagree about what was merged')
        out += [f'down: {p}' for p, live in self.live.items() if live is None]
        out += [f'closed: {p}' for p in self.locked]
        for q in db.all("SELECT * FROM question WHERE how = 'text'"):
            n = json.loads(q['data'])['number']
            p = db.value('SELECT name FROM project WHERE id = ?', q['project'])
            if self.issues[p][n]['open'] and q['said'] not in self.issues[p][n]['heard']:
                out.append('words of the person were lost')
        return out

    def accounts(self):
        """Whether the account of every job adds up, and nearly nobody asks where the time went."""
        out, every, unknown = [], 0, 0
        for (w,) in self.db.all('SELECT id FROM work'):
            a = account(self.db, w)
            if abs(sum(m for _, m in a['parts']) - a['minutes']) > .01 or min(m for _, m in a['parts']) < 0:
                out.append(f'the time of job {w} does not add up')
            every, unknown = every + a['minutes'], unknown + a['parts'][-1][1]
        return out + ([f'nobody knows where {unknown:.0f} of {every:.0f} minutes went'] if unknown > max(5, .01 * every) else [])

    def settle(self, days=8):
        """Let it come to rest, up to so many days."""
        end = self.now + days * DAY
        while self.now < end:
            self.run(self.now + 6 * H)
            if not self.verdict():
                break
        return self.verdict()
