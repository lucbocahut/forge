"""Weeks of work on imaginary machines, to see what the rules of forge/machines are worth.

    python3 -m simulation.resources [weeks]

A simple stand-in for the work engine sends requests; the world knows how much memory every session really takes and checks that
nothing is ever given out twice. One step is one minute. Times in the results are minutes.
"""
import json
from concurrent.futures import ProcessPoolExecutor
import random
import statistics
import sys

from forge.machines import allocate, power
from forge.machines.usage import STARVED

GB, DAY = 1024, 1440
CREW = [  # name, does, model, machine, booking GB, needs
    ('Bolt', 'build', 'codex', 'linux', 8, ['database']), ('Juno', 'build', 'claude', 'linux', 12, []), ('Cleo', 'build', 'claude', 'linux', 6, []), ('Dash', 'build', 'codex', 'linux', 4, []),
    ('Ember', 'build', 'claude', 'mac', 14, ['xcode']), ('Pixel', 'simulator', 'codex', 'mac', 14, ['xcode']), ('Iris', 'code', 'claude', 'linux', 3, []), ('Rune', 'code', 'codex', 'linux', 3, []), ('Kit', 'tryout', 'claude', 'linux', 4, ['browser']),
    ('Tests 1', 'test', None, 'linux', 4, []), ('Tests 2', 'test', None, 'linux', 4, []), ('Hoot', 'scan', 'claude', 'linux', 2, []), ('Mona', 'manage', 'claude', 'linux', 2, [])]
KINDS = {  # share of all jobs, minutes to build, who can, checks, real peak of the build in GB
    'small': (.62, (8, 25), ('Dash', 'Cleo', 'Bolt', 'Juno'), ('test', 'code'), (1, 3)), 'medium': (.22, (25, 60), ('Cleo', 'Bolt', 'Juno'), ('test', 'code', 'tryout'), (2, 5)),
    'large': (.08, (60, 150), ('Juno',), ('test', 'code', 'tryout'), (6, 11)), 'iphone': (.08, (20, 60), ('Ember',), ('code', 'simulator'), (4, 7))}
MINUTES = {'test': (4, 15), 'code': (5, 15), 'tryout': (5, 20), 'scan': (10, 20), 'manage': (2, 6), 'simulator': (6, 15)}
PEAK = {'test': (1, 3), 'code': (.6, 1.5), 'tryout': (1.5, 3), 'scan': (.6, 1.2), 'manage': (.5, 1.2), 'simulator': (8, 11)}
BUSY = {'build': (4, .25), 'test': (4, .7), 'code': (.5, .3), 'tryout': (2, .4), 'scan': (.5, .3), 'manage': (.5, .3), 'simulator': (5, .7)}      # processors it wants, and how often
WINDOW = 300                              # a model's allowance is counted anew after this many minutes


class Broken(Exception):
    """A promise was not kept."""


class World:
    def __init__(self, seed=0, per_day=30, patience=allocate.PATIENCE, order='finish', allowance=600, vm=32, crew=CREW, first=False, processors=8, others=1.5, iphone=None, again=False, chargers=None, battery=1.0, guard=True, says_memory=True):
        self.rnd, self.minute, self.patience, self.order = random.Random(seed), 0, patience, order
        self.per_day, self.allowance, self.first, self.others, self.iphone, self.again, self.wrong = per_day, allowance, first, others, iphone, again, 0
        self.machines = {'mac': {'name': 'mac', 'size_mb': 64 * GB, 'fixed_mb': 12 * GB, 'inside': None, 'up': True, 'processors': 10, 'disk': .1, 'offers': {'xcode': 1}},
                         'linux': {'name': 'linux', 'size_mb': vm * GB, 'fixed_mb': 4 * GB, 'inside': 'mac', 'up': True, 'processors': processors, 'disk': .3, 'offers': {'browser': 2, 'database': 2}}}
        self.other = {'mac': 8 * GB, 'linux': 1.2 * GB}      # what others really use: the person, the system, leftovers
        self.agents = {n: {'name': n, 'does': d, 'model': m, 'machine': where, 'memory_mb': mb * GB, 'needs': needs} for n, d, m, where, mb, needs in crew}
        self.models = {m: {'spent': 0.0, 'until': None} for m in ('claude', 'codex')}
        self.live, self.queue, self.jobs, self.ids = {}, [], [], 0
        self.shipped, self.waits, self.lost, self.disasters, self.killed, self.stranded, self.longest = [], [], 0.0, 0, 0, 0, 0
        self.crash = 0.0
        self.arrivals, self.seed, self.count = random.Random(f'{seed} arrivals'), seed, 0     # the same work comes in, whatever the rules
        # chargers: [(minute, watts)], 0 without one; None: a computer without a battery. guard: the rules for power are on
        self.chargers, self.battery, self.guard, self.state, self.warned, self.held, self.dead, self.blamed, self.levels = chargers, battery, guard, None, [], False, 0, 0, []
        self.says_memory, self.behind, self.wrong_app = says_memory, 0, 0       # whether the reader says how much memory is free; minutes in which work waits for somebody else's build
        self.theirs, self.reader = 0, 1.0                    # app builds of somebody else; how often the reader on the Mac is heard
        self.why, self.busy = {}, random.Random(f'{seed} busy')

    # ---- the stand-in for the work engine

    def new(self, kind=None, urgent=False, minutes=None, peak=None):
        self.count += 1
        r = random.Random(f'{self.seed} job {self.count}')
        kind = kind or r.choices(list(KINDS), [self.iphone or k[0] if n == 'iphone' else k[0] for n, k in KINDS.items()])[0]
        _, time, who, checks, mem = KINDS[kind]
        self.ids += 1
        job = {'id': self.ids, 'kind': kind, 'urgent': urgent, 'made': self.minute, 'since': self.minute, 'left': ['build', *checks], 'checks': checks, 'who': who, 'round': 0,
               'minutes': minutes or r.uniform(*time), 'peak': (peak or r.uniform(*mem)) * GB, 'no_room': None, 'on': None, 'by': None, 'halfway': None,
               'luck': [{t: (r.uniform(*MINUTES[t]), r.uniform(*PEAK[t]) * GB, r.random() < .25) for t in ('test', 'code', 'tryout', 'simulator')} for _ in range(4)]}
        self.jobs.append(job)
        return job

    def requests(self):
        out = []
        for j in self.jobs:
            if j['on'] or not j['left']:
                continue
            task = j['left'][0]
            if task == 'build':
                names = sorted(j['who'], key=lambda n: n != j['by']) if j['by'] else j['who']
            else:
                names = [n for n, a in self.agents.items() if a['does'] == task]
                names = [n for n in names if task != 'code' or self.agents[n]['model'] != self.agents[j['by']]['model']] or names
            out.append((j, {'id': f'j{j["id"]}', 'no_room_since': j['no_room'], 'writes': task == 'build',
                            'options': [{k: self.agents[n][k] for k in ('memory_mb', 'needs', 'model', 'machine')} | {'agent': n} for n in names]}))
        begun = lambda j: j['round'] > 0 or j['left'][0] != 'build'
        by = {'finish': lambda x: (not x[0]['urgent'], not begun(x[0]), x[0]['made']), 'arrival': lambda x: (not x[0]['urgent'], x[0]['made']),
              'waiting': lambda x: (not x[0]['urgent'], x[0]['since']), 'new': lambda x: (not x[0]['urgent'], begun(x[0]), x[0]['made'])}[self.order]
        return sorted(out, key=by)

    def facts(self):
        now = self.minute * 60.0
        bookings = [{k: s[k] for k in ('id', 'agent', 'machine', 'memory_mb', 'needs')} | {'since': s['since'] * 60.0} for s in self.live.values()]
        models = [{'name': n, 'state': 'limit' if m['until'] is not None else 'ok', 'until': m['until'] and m['until'] * 60.0} for n, m in self.models.items()]
        machines = list(self.machines.values())
        if self.state and self.guard:
            machines = [m | {'power': power.view(self.state, now)} if m['name'] == 'mac' else m for m in machines]
        return now, machines, bookings, models

    def ask(self):
        now, machines, bookings, models = self.facts()
        for i in allocate.to_pause(machines, bookings):
            self.end(self.live[i], 'away')
        turns = self.requests()
        if not turns:
            return
        bookings = [b for b in bookings if b['id'] in self.live]
        requests = [r for _, r in turns]
        before = json.dumps([machines, bookings, models, requests])
        answers = allocate.decide(now, machines, bookings, models, requests, self.patience)
        if json.dumps([machines, bookings, models, requests]) != before:
            raise Broken('the facts were changed')
        mixed = [self.rnd.sample(x, len(x)) for x in (machines, bookings, models)]
        if allocate.decide(now, *mixed, requests, self.patience) != answers:
            raise Broken('the same facts gave another answer')
        if self.rnd.random() < self.crash:                     # it died before the decision was written: nothing happened
            return
        for (job, request), a in zip(turns, answers):
            if a['request'] != request['id'] or a['answer'] == 'wait' and not a['why']:
                raise Broken('no answer, or no reason')
            self.why[job['id']] = a.get('why')
            self.behind += a.get('code') == 'their build'
            job['no_room'] = (job['no_room'] or now) if a.get('no_room') else None
            if a['answer'] == 'grant':
                self.begin(job, a)

    def begin(self, job, a):
        agent, task = self.agents[a['agent']], job['left'][0]
        if any(s['agent'] == a['agent'] for s in self.live.values()):
            raise Broken('one agent, two jobs')
        self.ids += 1
        minutes = (job['minutes'] * (1 if not job['round'] else .4)) if task == 'build' else job['luck'][job['round']][task][0]
        peak = job['peak'] if task == 'build' else job['luck'][job['round']][task][1]
        if task == 'build':
            minutes, job['by'] = minutes if job['halfway'] is None else job['halfway'], a['agent']
        job['on'] = f's{self.ids}'
        wait = self.minute - job['since']
        self.waits.append((job['kind'], job['urgent'], wait))
        self.longest = max(self.longest, wait)
        self.live[job['on']] = {'id': job['on'], 'agent': a['agent'], 'machine': a['machine'], 'memory_mb': a['limits']['memory_mb'], 'needs': agent['needs'], 'model': agent['model'],
                                'since': self.minute, 'uses': .2 * GB, 'job': job, 'task': task, 'left': minutes, 'whole': minutes, 'peak': peak, 'starved': False, 'held': False}
        for n, m in self.machines.items():
            booked = sum(s['memory_mb'] for s in self.live.values() if s['machine'] == n)
            if booked > allocate.capacity(m, list(self.machines.values())):
                raise Broken(f'more given out than there is on {n}')
            for what, at_once in m['offers'].items():
                if at_once is not None and sum(what in s['needs'] for s in self.live.values() if s['machine'] == n) > at_once:
                    raise Broken(f'{what} given out too often')

    def end(self, s, how):
        job = s['job']
        del self.live[s['id']]
        job['on'], job['since'], job['no_room'] = None, self.minute, None
        if how == 'done':
            job['left'].pop(0)
            if s['task'] == 'build':
                job['halfway'] = None
            elif s['task'] in ('test', 'simulator') and s['starved']:           # nothing was wrong with the work, but it goes back
                self.wrong += 1
                self.wrong_app += s['task'] == 'simulator'
                if self.again or s['held'] and self.guard:
                    job['left'].insert(0, s['task'])
                    return
                self.blamed += s['held']
                job['round'] = min(3, job['round'] + 1)
                job['left'] = ['build', *job['checks']]
            elif s['task'] in ('code', 'tryout') and job['round'] < 3 and job['luck'][job['round']][s['task']][2]:
                job['round'] += 1
                job['left'] = ['build', *job['checks']]
            if not job['left']:
                self.shipped.append((job['kind'], job['urgent'], self.minute - job['made']))
                self.jobs.remove(job)
        else:
            self.lost += (s['whole'] - s['left']) * (.1 if how == 'away' else 1)
            if s['task'] == 'build':
                job['halfway'] = s['left'] + .1 * (s['whole'] - s['left']) if how == 'away' else None
            self.killed += how == 'killed'
            self.stranded += how == 'away'

    # ---- what really happens

    def speeds(self):
        """How fast each session goes in this minute. The Linux VM and the Mac's own agents share the Mac's processors."""
        wants = {i: BUSY[s['task']][0] if self.busy.random() < BUSY[s['task']][1] else 0 for i, s in self.live.items()}
        on = {n: [i for i, s in self.live.items() if s['machine'] == n] for n in self.machines}
        linux, mac = (sum(wants[i] for i in on[n]) for n in ('linux', 'mac'))
        inside = min(linux, self.machines['linux']['processors'])
        there = self.machines['mac']['processors']
        if self.first:                         # everything else on the Mac has a low priority
            for_mac = min(mac, there)
            for_linux = min(inside, (there - for_mac) * inside / max(.01, inside + self.others))
        else:
            share = min(1, there / max(.01, inside + mac + self.others))
            for_mac, for_linux = mac * share, inside * share
        for_mac, for_linux = (x * self.powered(for_mac + for_linux) for x in (for_mac, for_linux))
        return {i: 1 if not wants[i] else for_linux / linux if s['machine'] == 'linux' else for_mac / mac for i, s in self.live.items()}

    def powered(self, busy):
        """What the power lets the processors do in this minute, 1 being everything. A laptop uses 14 W at rest and about 41 W when all are busy."""
        if self.chargers is None:
            return 1
        gives, wants = next((w for m, w in reversed(self.chargers) if m <= self.minute), 0), 14 + 2.7 * (busy + self.others)
        self.held = self.battery <= .07 and gives < wants                  # the system keeps the last bit
        uses = min(wants, max(gives, 14.5)) if self.held else wants
        self.battery = max(0, min(1, self.battery + (gives - uses) / 60 / 82))        # 82 Wh, as in the laptop this was measured on
        if self.battery < .02 and not gives:
            self.dead += self.machines['mac']['up']
            self.machines['mac']['up'] = self.machines['linux']['up'] = False
        elif self.battery > .04 and not self.machines['mac']['up'] and self.dead:
            self.machines['mac']['up'] = self.machines['linux']['up'] = True
        speed = (uses - 14) / (wants - 14) if self.held else 1
        if self.minute % 2 == 0 and self.machines['mac']['up'] and self.busy.random() < self.reader:
            before = self.state
            self.state = power.follow(before, {'at': self.minute * 60.0, 'battery': round(self.battery, 2), 'charger_w': gives, 'used_w': uses, 'speed': speed, 'theirs': self.theirs, 'free_gb': self.free() if self.says_memory else None})
            self.levels.append(self.state['level'])
            told = power.warning(self.state)
            if told and (not self.warned or self.warned[-1][1] != gives):
                self.warned.append((self.minute, gives, told['empty_at'] / 60))
        return speed

    def free(self):
        """What the Mac says is free: the virtual machine counts with what it really holds."""
        return (self.machines['mac']['size_mb'] - sum(self.other.values()) - sum(s['uses'] for s in self.live.values())) / GB

    def step(self):
        self.minute += 1
        for m in self.models.values():
            if self.minute % WINDOW == 0:
                m['spent'] = 0.0
        speed = self.speeds()
        for s in self.live.values():
            s['left'] -= speed[s['id']]
            s['held'] = s['held'] or self.held
            s['starved'] = s['starved'] or speed[s['id']] < STARVED
            done = 1 - s['left'] / s['whole']
            s['uses'] = s['peak'] * (1 if .5 < done < .8 else .4)
        for s in list(self.live.values()):
            if s['id'] not in self.live:
                continue
            if s['model']:
                self.models[s['model']]['spent'] += 1
            if not self.machines[s['machine']]['up']:
                self.end(s, 'lost')
            elif s['uses'] > s['memory_mb'] and s['machine'] == 'linux':      # the Mac has no hard limit for memory
                self.end(s, 'killed')
            elif s['left'] <= 0:
                self.end(s, 'done')
        for name, m in self.models.items():
            if m['spent'] >= self.allowance and m['until'] is None:
                m['until'] = (self.minute // WINDOW + 1) * WINDOW
                for s in [s for s in self.live.values() if s['model'] == name]:
                    self.end(s, 'away')
            elif m['until'] is not None and self.minute >= m['until'] + 1:
                m['until'] = None
        for n, m in self.machines.items():
            here = [s for s in self.live.values() if s['machine'] == n]
            if self.other[n] + sum(s['uses'] for s in here) + sum(x['size_mb'] for x in self.machines.values() if x['inside'] == n) > m['size_mb'] and here:
                self.disasters += 1                        # the whole machine ran out of memory
                for s in here:
                    self.end(s, 'lost')
        self.ask()

    def run(self, minutes, arrivals=True):
        for _ in range(minutes):
            if arrivals:
                rate = self.per_day / DAY * (1.8 if self.minute % DAY < 720 else .2)
                if self.arrivals.random() < rate:
                    self.new(urgent=self.arrivals.random() < .04)
            self.step()
        return self

    def result(self):
        times = [t for *_, t in self.shipped]
        urgent = [t for _, u, t in self.shipped if u]
        large = [w for k, _, w in self.waits if k == 'large']
        flow = [t for *_, t in self.shipped] + [self.minute - j['made'] for j in self.jobs]
        waiting = [self.minute - j['since'] for j in self.jobs if not j['on']]
        return {'shipped': len(times), 'mean': statistics.mean(flow or [0]), 'usual': statistics.median(times or [0]), 'slow': sorted(times or [0])[int(.95 * len(times or [0]))], 'urgent': statistics.mean(urgent or [0]), 'urgent starts after': statistics.mean([w for _, u, w in self.waits if u] or [0]), 'large waits': max(large or [0]),
                'longest wait': max([self.longest, *waiting]), 'cut off': self.stranded, 'lost': self.lost, 'killed': self.killed, 'machine full': self.disasters, 'unfinished': len(self.jobs), 'wrong': self.wrong, 'blamed': self.blamed, 'behind others': self.behind, 'wrong app': self.wrong_app, 'went out': self.dead, 'changes of level': sum(a != b for a, b in zip(self.levels, self.levels[1:])), 'iphone': statistics.mean([t for k, _, t in self.shipped if k == 'iphone'] or [0])}


def rough(world):
    """A week in which things also go wrong."""
    world.crash, trouble = .1, random.Random(f'{world.seed} trouble')
    for day in range(7):
        for _ in range(DAY // 60):
            r = trouble.random()
            world.other['mac'] = trouble.uniform(6, 14) * GB
            world.other['linux'] = trouble.uniform(1, 2) * GB if r > .05 else 9 * GB            # memory that was not given back
            world.machines['mac']['up'], world.machines['linux']['up'] = r > .01, r < .985
            world.machines['linux']['disk'] = .98 if .5 < r < .53 else .3
            world.run(60)
    return world


def evening(seed=0, guard=True):
    """A real evening: 15 W from four o'clock, nothing at ten, then 30 W, and an app project with enough to do."""
    world = World(seed, per_day=60, iphone=.6, chargers=[(0, 15), (360, 0), (364, 30)], battery=.98, guard=guard)
    for _ in range(4):
        world.new()
    return world.run(12 * 60)


def travel(seed, how):
    """A week in which the laptop is carried around: other chargers, none, builds of somebody else, a reader that is not always heard."""
    r, minute, chargers = random.Random(f'{seed} chargers'), 0, []
    while minute < 7 * DAY:
        chargers.append((minute, r.choice((0, 15, 30, 60, 96))))
        minute += r.randint(20, 120) if not chargers[-1][1] else r.randint(60, 600)
    world = World(seed, **how | {'chargers': chargers})
    for _ in range(7 * DAY // 30):
        world.theirs, world.reader = int(r.random() < .1), 0 if r.random() < .05 else .9
        world.run(30)
    return world


def shared(seed, how, theirs=12, wants=5):
    """A week on a good charger, in which somebody else builds and tests an app for two hours, three times a day."""
    world = World(seed, **{'per_day': 35, 'iphone': .6, 'chargers': [(0, 96)]} | how)
    before = world.other['mac'], world.others
    for _ in range(7 * 3):
        world.theirs, world.other['mac'], world.others = 1, before[0] + theirs * GB, before[1] + wants
        world.run(120)
        world.theirs, (world.other['mac'], world.others) = 0, before
        world.run(DAY // 3 - 120)
    return world


def one(seed, wild, how):
    if wild == 'shared':
        return shared(seed, how).result()
    if wild == 'travel':
        return travel(seed, how).result()
    world = World(seed, **how)
    return (rough(world) if wild else world.run(7 * DAY)).result()


def stream(seed, how):
    """Small jobs without end, and one huge one among them: how long does it wait to begin?"""
    world = World(seed, **how)
    for minute in range(4 * DAY):
        while sum(j['kind'] in ('small', 'medium') for j in world.jobs) < 14:
            world.new(world.arrivals.choice(('small', 'medium')))
        if minute == 200:
            world.new('large')
        world.step()
        if minute >= 200 and any(k == 'large' for k, *_ in world.waits):
            return minute - 200
    return 4 * DAY


def compare(weeks, title, ways, wild=False, **common):
    print(f'\n{title}')
    for name, how in ways.items():
        with ProcessPoolExecutor(2) as pool:
            rs = list(pool.map(one, range(weeks), [wild] * weeks, [common | how] * weeks))
        print(f'  {name:26}', '  '.join(f'{k} {(max if k.endswith("waits") or k.endswith("wait") else statistics.mean)(r[k] for r in rs):.0f}' for k in rs[0]), flush=True)


if __name__ == '__main__':
    weeks = int(sys.argv[1]) if len(sys.argv) > 1 else 10
    never = 10 ** 9
    print('a huge job in an endless stream of small ones: minutes until it begins')
    for vm in (24, 32, 44):
        for name, patience in (('simplest rule', never), ('keep room after an hour', 3600), ('after three hours', 10800)):
            with ProcessPoolExecutor(2) as pool:
                found = sorted(pool.map(stream, range(weeks), [{'vm': vm, 'patience': patience, 'allowance': never}] * weeks))
            print(f'  VM of {vm} GB, {name:24} usual {statistics.median(found):.0f}, longest {found[-1]}', flush=True)
    each = {'simplest rule': {'patience': never}, 'keep room after an hour': {'patience': 3600}, 'after three hours': {}}
    compare(weeks, 'ordinary weeks, 50 jobs a day', each, per_day=50)
    compare(weeks, 'ordinary weeks, a VM of 24 GB', each, per_day=50, vm=24)
    compare(weeks, 'rough weeks, 40 jobs a day', each, True, per_day=40)
    compare(weeks, 'the order of work, with little of the models', {o: {'order': o} for o in ('finish', 'arrival', 'waiting', 'new')}, per_day=50, allowance=400)
    compare(weeks, 'size of the Linux VM, 50 jobs a day', {f'{v} GB': {'vm': v} for v in (20, 24, 28, 32, 36, 40, 44)}, per_day=50)
    for name, guard in (('no rules for power', False), ('with them', True)):
        rs = [evening(seed, guard).result() for seed in range(weeks)]
        print(f'  the evening, {name:20}', '  '.join(f'{k} {statistics.mean(r[k] for r in rs):.1f}' for k in ('shipped', 'mean', 'lost', 'wrong', 'blamed', 'went out', 'changes of level')), flush=True)
    compare(weeks, 'a week with a laptop that is carried around, 35 jobs a day', {'no rules for power': {'guard': False}, 'with them': {}}, 'travel', per_day=35, iphone=.6)
    compare(weeks, 'somebody else builds apps on the same Mac', {'always wait': {'says_memory': False}, 'wait only when short': {}}, 'shared')
    ways = {'nothing': {}, 'Mac agents before Linux': {'first': True}, 'repeat a starved test': {'again': True}, 'others at low priority': {'others': 0}}
    for busy in (1.5, 6, 12):
        compare(weeks, f'35 jobs a day, many for the iPhone, while other programs want {busy} processors', {n: {'others': busy} | how for n, how in ways.items()}, per_day=35, iphone=.6)
