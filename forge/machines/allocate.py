"""Who may start where. The same facts and the same time always give the same answer.

decide(now, machines, bookings, models, requests) -> one answer for each request, in the order of the requests.

machine   name, size_mb (all its memory), fixed_mb (never given to agents), inside (the machine it is a part of, or None), up,
          processors, disk (0..1 in use), offers {capability: how many agents at a time, or None for any number},
          power (what `view` in power.py returns, or None; a machine inside another one has the power of that one),
          on (may be missing: the machine whose power this one uses, when it is not counted as a part of it)
booking   id, agent, machine, memory_mb, needs [capabilities], since. It counts in full until the work engine removes it, which
          it does only when the container is proven gone.
model     name, state ('ok', 'limit', 'signed out'), until
request   id, writes (needs disk), no_room_since (since when its answers were `no_room`, or None), options [{agent, memory_mb, needs, model, machine (None: any that offers what it needs)}],
          the preferred one first

answer    grant:  agent, machine, limits (what the container gets, exactly what was booked)
          wait:   why (in words), code and about (the same for programs: about names the agent, machine, model or thing), for (the sessions, machine or model it waits for), until (when that is known),
                  never (waiting does not help: a person must change something), no_room (only memory is missing)

The order of the requests is the work engine's, and the first who fits, starts. One exception: a request that has found no room
for three hours is answered first, and the room it needs is kept for it. Otherwise small jobs can keep a large one out for days.
"""
PATIENCE = 3 * 3600
FULL = .97               # of the disk: nothing that writes much may begin
HEAVY_MB = 3 * 1024      # who books this much builds or tests; the others mostly wait for a model


def capacity(machine, machines):
    """What agents may book here: everything but the fixed part and the machines inside it, which count in full."""
    return max(0, machine['size_mb'] - machine['fixed_mb'] - sum(m['size_mb'] for m in machines if m['inside'] == machine['name']))


def problems(machines, agents):
    """What can never work with these machines and agents ({agent, memory_mb, machine, needs}), in plain words. Ask before switching anything on."""
    out = []
    for m in machines:
        inside = [x for x in machines if x['inside'] == m['name']]
        over = m['fixed_mb'] + sum(x['size_mb'] for x in inside) - m['size_mb']
        if over > 0:
            out.append(f'{m["name"]} has {gb(m["size_mb"])}, but {", ".join(["its system", *(x["name"] for x in inside)])} may take {gb(over)} more than that')
    for a in agents:
        places = [m for m in machines if a['machine'] in (None, m['name']) and set(a['needs']) <= set(m['offers'])]
        most = max((capacity(m, machines) for m in places), default=0)
        if not places:
            out.append(f'no machine offers what {a["agent"]} needs: {", ".join(sorted(a["needs"])) or a["machine"]}')
        elif a['memory_mb'] > most:
            out.append(f'{a["agent"]} needs {gb(a["memory_mb"])}, and at most {gb(most)} can be given')
    return out


def limits(memory_mb, processors):
    """The hard limits of one container. Swap is off: `memory_swap_mb` is the total of both."""
    return {'memory_mb': memory_mb, 'memory_swap_mb': memory_mb, 'processors': max(1, processors - 1), 'processes': 2048}


def gb(mb):
    return f'{mb / 1024:.1f}'.removesuffix('.0') + ' GB'


class Table:
    """The machines with everything that is booked or granted on them during one call."""

    def __init__(self, now, machines, bookings, models):
        self.now = now
        self.machines = {m['name']: m for m in sorted(machines, key=lambda m: m['name'])}
        self.models = {m['name']: m for m in models}
        self.live = sorted((dict(b) for b in bookings), key=lambda b: (b['since'], str(b['id'])))
        self.room = {n: capacity(m, machines) for n, m in self.machines.items()}
        self.kept = dict.fromkeys(self.machines, 0)

    def on(self, name):
        return [b for b in self.live if b['machine'] == name]

    def free(self, name):
        return self.room[name] - self.kept[name] - sum(b['memory_mb'] for b in self.on(name))

    def places(self, option):
        """The machines where this option could ever run."""
        names = [option['machine']] if option['machine'] else list(self.machines)
        return [n for n in names if n in self.machines and set(option['needs']) <= set(self.machines[n]['offers'])]


CODES = ('at work', 'no room', 'room kept', 'in use', 'used up', 'signed out', 'disk full', 'little power', 'very little power', 'their build', 'machine off', 'too large', 'not connected', 'not offered', 'nobody')
NEAR = ('agent', 'room', 'alone', 'model', 'power', 'disk', 'off', 'never')       # of several reasons, the one that ends soonest is told


def blocked(kind, code, why, waits_for=(), until=None, place=None, **about):
    return {'kind': kind, 'code': code, 'about': about, 'why': why, 'for': list(waits_for), 'until': until, 'place': place}


def heavy(x):
    return x['memory_mb'] >= HEAVY_MB or 'xcode' in x['needs']


def host(machines, name):
    """The machine with the battery and the charger. `machines` by name."""
    while (up := machines[name]['inside'] or machines[name].get('on')) in machines:
        name = up
    return name


def power(table, option, name):
    """What power, or the work of others on the same computer, keeps from starting, or None."""
    name = host(table.machines, name)
    has = table.machines[name].get('power')
    if not has:
        return None
    if has['level'] in ('very little', 'empty'):
        return blocked('power', 'very little power', f'the battery of {name} is nearly empty', [name], machine=name)
    if has['level'] == 'little' and heavy(option):
        others = [b['id'] for b in table.live if heavy(b) and host(table.machines, b['machine']) == name
                  and not ('xcode' in option['needs'] and 'workshop' in b['needs'])]      # that builder may itself wait for this check
        if others:
            return blocked('power', 'little power', f'{name} has little power, so one heavy job at a time', others, machine=name)
    if 'xcode' in option['needs'] and has['theirs_until'] is not None and table.now < has['theirs_until']:
        return blocked('power', 'their build', f'somebody else builds an app on {name}', [name], has['theirs_until'], machine=name)
    return None


def to_pause(machines, bookings):
    """The sessions that should stop at a safe point now, because the battery is nearly empty. Their work is kept."""
    by = {m['name']: m for m in machines}
    empty = {n for n in by if (by[host(by, n)].get('power') or {}).get('level') == 'empty'}
    return [b['id'] for b in bookings if b['machine'] in empty]


def look(table, request, option, name):
    """What keeps this option from starting on this machine now, or None."""
    m, need = table.machines[name], option['memory_mb']
    if need > table.room[name]:
        return blocked('never', 'too large', f'{option["agent"]} needs {gb(need)}, and {name} can only give {gb(table.room[name])}', agent=option['agent'], machine=name)
    if not m['up']:
        return blocked('off', 'machine off', f'{name} is off', [name], machine=name)
    model = table.models.get(option['model'])
    if option['model'] and not model:
        return blocked('never', 'not connected', f'{option["model"]} is not connected', model=option['model'])
    if model and model['state'] == 'signed out':
        return blocked('model', 'signed out', f'{option["model"]} needs a person to sign in', [option['model']], model=option['model'])
    if model and model['state'] == 'limit' and table.now < model['until']:
        return blocked('model', 'used up', f'{option["model"]} is used up for now', [option['model']], model['until'], model=option['model'])
    trouble = power(table, option, name)
    if trouble:
        return trouble
    if request['writes'] and m['disk'] >= FULL:
        return blocked('disk', 'disk full', f'the disk of {name} is full', [name], machine=name)
    busy = [b['id'] for b in table.live if b['agent'] == option['agent']]
    if busy:
        return blocked('agent', 'at work', f'{option["agent"]} is at work', busy, agent=option['agent'])
    for what in sorted(option['needs']):
        at_once, users = m['offers'][what], [b['id'] for b in table.on(name) if what in b['needs']]
        if at_once is not None and len(users) >= at_once:
            return blocked('alone', 'in use', f'{what} on {name} is in use', users, thing=what, machine=name)
    if need > table.free(name):
        if table.kept[name]:
            return blocked('room', 'room kept', f'{name} keeps its free memory for a job that has waited for hours', place=(name, need), machine=name)
        return blocked('room', 'no room', f'{option["agent"]} needs {gb(need)}, and {gb(max(0, table.free(name)))} is free on {name}', [b['id'] for b in table.on(name)], place=(name, need), agent=option['agent'], machine=name)
    return None


def answer(table, request, keep=False):
    reasons = []
    for option in request['options']:
        places = table.places(option)
        if not places:
            reasons.append(blocked('never', 'not offered', f'no machine offers {" and ".join(sorted(option["needs"])) or option["machine"]}', agent=option['agent']))
        for name in places:
            trouble = look(table, request, option, name)
            if not trouble:
                table.live.append({'id': request['id'], 'agent': option['agent'], 'machine': name, 'memory_mb': option['memory_mb'], 'needs': option['needs'], 'since': table.now})
                return {'request': request['id'], 'answer': 'grant', 'agent': option['agent'], 'machine': name, 'limits': limits(option['memory_mb'], table.machines[name]['processors'])}
            reasons.append(trouble)
    near = min(reasons, key=lambda r: NEAR.index(r['kind'])) if reasons else blocked('never', 'nobody', 'nobody can do this')
    if keep and near['kind'] == 'room':
        name, need = near['place']
        table.kept[name] += need
    return {'request': request['id'], 'answer': 'wait', 'why': near['why'], 'code': near['code'], 'about': near['about'], 'for': near['for'], 'until': near['until'], 'never': near['kind'] == 'never', 'no_room': near['kind'] == 'room'}


def decide(now, machines, bookings, models, requests, patience=PATIENCE):
    table = Table(now, machines, bookings, models)
    late = [r for r in requests if r['no_room_since'] is not None and now - r['no_room_since'] >= patience]
    first = min(late, key=lambda r: r['no_room_since']) if late else None      # one at a time: keeping room costs the others time
    answers = {first['id']: answer(table, first, keep=True)} if first else {}
    return [answers.get(r['id']) or answer(table, r) for r in requests]
