"""Read the settings. Whatever is unknown, missing or wrong is refused with one plain sentence, never ignored."""
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import tomllib

from forge.agents import files
from forge.agents.build import ORDER
from forge.agents.capabilities import CONNECTED

Refused = files.Refused
REPO = re.compile(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_][A-Za-z0-9._-]{0,99}')
PLACE = re.compile(r'(?!\.)[A-Za-z0-9._-]+(/(?!\.)[A-Za-z0-9._-]+)*')
MAC = 'mac'                       # the name of the machine on which GitHub builds iPhone apps
SHIPS = ('merge', 'script')
CHECKS = ('code', 'tryout', 'privacy', 'security', 'simulator')      # besides the tests
WHEN = {'security': ['**/auth*', '**/login*', '**/*secret*', '.github/**', '**/Dockerfile*', '**/*lock*', '**/migrations/**'],
        'privacy': ['**/*user*', '**/*contact*', '**/*export*', '**/analytics*', '**/migrations/**'],
        'simulator': ['**/*.swift', '**/*.storyboard', '**/*.xib', '**/*.xcassets/**', '**/*.strings', '**/*.xcstrings']}      # only where there is a Mac build


@dataclass(frozen=True)
class Project:
    repo: str
    people: tuple
    ship: str = 'merge'
    start: str = 'ready'
    about: str = ''
    standard: str = ''                # what every change must keep to, in the owner's words. Every agent of the project hears it
    test: str = ''
    needs: tuple = ()                 # what its tests need: "web", "database", "browser"
    memory: int = 4                   # GB for its tests
    lock: str = ''                    # the file that fixes its packages, and the folder they are installed in
    packages: str = ''
    install: str = ''                 # and how, such as npm ci --ignore-scripts
    checks: tuple = ('code',)
    agents: tuple = ()                # empty: everyone
    mac: int = 0                      # GitHub's number of the Mac that builds it, see docs/mac.md
    workshop: int = 0                 # the pull request that opens that Mac for a builder, see docs/workshop.md
    release: str = ''                 # programs of the owner, outside the project: see docs/service.md
    live: str = ''
    close: str = ''
    open: str = ''


@dataclass(frozen=True)
class Settings:
    root: Path
    agents: Path
    crew: dict
    projects: dict
    machine: str = 'server'
    keep: int = 4                     # GB that agents never get
    tests: int = 2                    # how many test runs at a time
    minutes: float | None = None      # of all agents together, each day
    logins: dict = field(default_factory=dict)       # program -> the file with its sign-in
    app: int | None = None
    key: Path | None = None
    me: str = 'forge[bot]'
    screens: int | None = 8790
    address: str = ''                 # where a person reaches the screens, such as https://forge.example.ts.net
    phones: int = 8792                # where the simulators of the Mac connect, on 127.0.0.1
    power: Path | None = None         # the file with the key of the Mac's reader; without it nobody listens
    readers: int = 8793               # where that reader sends its numbers, on 127.0.0.1
    advice: int = 60                  # minutes until the advice about a job that failed too often is followed, if nobody answers
    ship_as: tuple = ()               # put in front of every release program, such as sudo -n -u forge-release --
    profile: str = 'forge-box'        # the name of the protection profile
    filter: str | None = None         # the file with the system calls an agent may use


KINDS = {str: 'text', int: 'a whole number', bool: 'true or false', list: 'a list of texts', dict: 'a table', float: 'a number'}


def take(where, table, **known):
    """The known settings with their right type."""
    if unknown := sorted(set(table) - set(known)):
        raise Refused(f'{where}: unknown setting {", ".join(unknown)}.')
    out = {}
    for name, value in table.items():
        kind = known[name]
        right = type(value) is kind or kind is float and type(value) is int
        if not right or kind is list and not all(isinstance(x, str) and x for x in value):
            raise Refused(f'{where}: {name} must be {KINDS[kind]}.')
        out[name] = tuple(value) if kind is list else value
    return out


def project(repo, table, crew):
    if not REPO.fullmatch(repo):
        raise Refused(f'{repo!r} does not look like owner/name on GitHub.')
    got = take(repo, table, people=list, ship=str, start=str, about=str, standard=str, test=str, needs=list, memory=int, lock=str, packages=str, install=str, checks=list, agents=list, mac=int, workshop=int,
               release=str, live=str, close=str, open=str)
    if not got.get('people'):
        raise Refused(f'{repo}: people must name at least one GitHub login. Only their words count.')
    p = Project(repo=repo, **got)
    files.choice(repo, 'ship', p.ship, SHIPS)
    files.choice(repo, 'start', p.start, ('ready', 'people'))
    for name in p.needs:
        files.choice(repo, 'needs', name, ORDER)
    for name in p.checks:
        files.choice(repo, 'checks', name, CHECKS)
    for name in p.agents:
        if name not in crew:
            raise Refused(f'{repo}: there is no agent {name!r}.')
    if not p.test:
        raise Refused(f'{repo}: test must say how its tests are run. Without it nothing could be checked.')
    if len({bool(p.lock), bool(p.packages), bool(p.install)}) > 1 or p.lock and not (PLACE.fullmatch(p.lock) and PLACE.fullmatch(p.packages)):
        raise Refused(f'{repo}: lock, packages and install belong together, such as "package-lock.json", "node_modules" and "npm ci".')
    if p.ship == 'script' and not (p.release and p.live):
        raise Refused(f'{repo}: ship = "script" needs release and live.')
    for name in ('release', 'live', 'close', 'open'):
        if getattr(p, name) and not Path(getattr(p, name)).is_absolute():
            raise Refused(f'{repo}: {name} must be the full path of a program on this machine, never one inside the project.')
    files.number(repo, 'memory', p.memory, 1, 64)
    if 'simulator' in p.checks and not p.mac:
        raise Refused(f'{repo}: the simulator check uses the app of the Mac build, so it needs mac.')
    if p.mac < 0:
        raise Refused(f'{repo}: mac must be the number of a runner on GitHub.')
    if p.workshop < 0 or p.workshop and not p.mac:
        raise Refused(f'{repo}: workshop is the number of a pull request, and it needs mac.')
    return p


def read(path):
    path = Path(path)
    try:
        data = tomllib.loads(path.read_text())
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise Refused(f'{path.name} cannot be read ({error}).') from None
    top = take(path.name, data, root=str, agents=str, machine=dict, github=dict, logins=dict, screens=dict, phone=dict, power=dict, release=dict, questions=dict, projects=dict)
    if top.get('machine', {}).get('name') == MAC:
        raise Refused('machine: "mac" is the name of the Mac that GitHub builds on.')
    machine = take('machine', top.get('machine', {}), name=str, keep=int, tests=int, minutes_a_day=float, profile=str, filter=str)
    github = take('github', top.get('github', {}), app=int, key=str, me=str)
    screens = take('screens', top.get('screens', {}), port=int, address=str)
    phone = take('phone', top.get('phone', {}), port=int)
    power = take('power', top.get('power', {}), key=str, port=int)
    if power and not Path(power.get('key', '')).is_absolute():
        raise Refused('power: key must be the full path of a file.')
    questions = take('questions', top.get('questions', {}), advice_after_minutes=int)
    release = take('release', top.get('release', {}), **{'as': list})
    logins = take('logins', top.get('logins', {}), claude=str, codex=str)
    folder = path.parent / top.get('agents', 'agents')
    crew = files.read(folder, known=(*ORDER, *CONNECTED))
    for agent in crew.values():
        if agent.program not in ('claude', 'codex'):
            raise Refused(f'{agent.name}: the runner has no {agent.program} yet.')
        if 'xcode' in agent.needs and agent.kind != 'builder':
            raise Refused(f'{agent.name}: only a builder can have a place on the Mac.')
    managers = [a for a in crew.values() if a.kind == 'manager']
    if len(managers) > 1:
        raise Refused('There is one kind of manager for all projects, so one file: ' + ' or '.join(a.name for a in managers) + '.')
    if not managers:
        crew['manager'] = files.parse('name = "manager"\nkind = "manager"\nmodel = "claude"')
    if 'root' not in top or not Path(top['root']).is_absolute():
        raise Refused(f'{path.name}: root must be the full path of the folder where Forge keeps everything.')
    if ('app' in github) != ('key' in github) or 'app' in github and 'me' not in github:
        raise Refused('github: app, key and me belong together.')
    if (address := screens.get('address', '')) and not re.fullmatch(r'https?://[A-Za-z0-9.-]+(:\d+)?', address):
        raise Refused('screens: address must look like https://forge.example.ts.net, without a path.')
    return Settings(
        root=Path(top['root']), agents=folder, crew=crew, projects={repo: project(repo, table if isinstance(table, dict) else {}, crew) for repo, table in top.get('projects', {}).items()},
        machine=machine.get('name', 'server'), keep=files.number('machine', 'keep', machine.get('keep', 4), 1, 1024), tests=files.number('machine', 'tests', machine.get('tests', 2), 1, 16),
        minutes=machine.get('minutes_a_day'), profile=machine.get('profile', 'forge-box'), filter=machine.get('filter'), logins={k: Path(v) for k, v in logins.items()},
        app=github.get('app'), key=Path(github['key']) if 'key' in github else None, me=github.get('me', 'forge[bot]'),
        screens=files.number('screens', 'port', screens['port'], 1024, 65535) if 'port' in screens else 8790, address=address, phones=files.number('phone', 'port', phone.get('port', 8792), 1024, 65535), power=Path(power['key']) if power else None,
        readers=files.number('power', 'port', power.get('port', 8793), 1024, 65535), ship_as=release.get('as', ()),
        advice=files.number('questions', 'advice_after_minutes', questions.get('advice_after_minutes', 60), 10, 1440))


def on_a_phone(settings, a):
    """An iPhone inspector that can work: with a Mac build whose simulator it uses. A file from before that, with needs = ["iphone"], stays set aside."""
    return a.looks_at == 'simulator' and 'iphone' not in a.needs and any(p.mac for p in settings.projects.values())


def on_the_mac(settings, a):
    """A builder that builds and tests on the Mac while it works. Without a project that has a workshop it is set aside."""
    return a.kind == 'builder' and 'xcode' in a.needs and any(p.workshop for p in settings.projects.values())


def furnish(db, settings, size_mb, processors):
    """Bring the engine's store in line with the settings. Safe to repeat. What the person switched on or off stays so."""
    s = settings
    with db.together():
        if db.setting('mode') is None:
            db.set('mode', 'stopped')
        if s.minutes is not None:
            db.set('day_minutes', s.minutes)
        db.set('advice_minutes', s.advice)
        for name in ('claude', 'codex'):
            db.write('INSERT INTO model (name) VALUES (?) ON CONFLICT DO NOTHING', name)
        meant = {n: None for x in (*s.crew.values(), *s.projects.values()) for n in x.needs if n in ORDER}      # until it is proven; without it the engine would ask who can do the work
        db.write('''INSERT INTO machine (name, size_mb, fixed_mb, processors, offers) VALUES (?, ?, ?, ?, ?) ON CONFLICT (name) DO UPDATE SET size_mb = excluded.size_mb,
            fixed_mb = excluded.fixed_mb, processors = excluded.processors''', s.machine, size_mb, min(s.keep * 1024, size_mb), processors, json.dumps(meant))
        machine = db.value('SELECT id FROM machine WHERE name = ?', s.machine)
        db.write("""INSERT INTO machine (name, size_mb, processors, offers) VALUES (?, 16384, 8, '{"xcode": 1}') ON CONFLICT DO NOTHING""", MAC)
        if not s.power:
            db.write('UPDATE machine SET power = NULL')        # nobody listens any more, so nothing is known
        if any(on_the_mac(s, a) for a in s.crew.values()):       # the builder stays on Linux. This is its way to the Mac, for one at a time; the Mac's own place is for checks
            db.write("UPDATE machine SET offers = json_set(offers, '$.workshop', 1) WHERE id = ?", machine)
        mac = db.value('SELECT id FROM machine WHERE name = ?', MAC)      # only GitHub starts something there; the engine must know that it does one thing at a time
        for rank, p in enumerate(s.projects.values(), 1):
            row = dict(ship=p.ship, checks=json.dumps(['test', *p.checks, *(['mac'] if p.mac else [])]),
                       checks_when=json.dumps({k: v for k, v in WHEN.items() if any(a.looks_at == k and (not p.agents or a.name in p.agents) for a in s.crew.values()) and (k != 'simulator' or p.mac and any(on_a_phone(s, a) for a in s.crew.values()))}))
            if db.value('SELECT 1 FROM project WHERE name = ?', p.repo):
                db.write('UPDATE project SET ship = ?, checks = ?, checks_when = ? WHERE name = ?', *row.values(), p.repo)
            else:
                db.add('project', name=p.repo, rank=rank, state='off', tip='', **row)
        for r in db.all("SELECT id, name FROM project WHERE state = 'on'"):
            if r['name'] not in s.projects:
                db.write("UPDATE project SET state = 'off' WHERE id = ?", r['id'])         # its history stays
        people = []
        for a in s.crew.values():
            if a.kind == 'manager':                    # one file, one manager for each project
                people += [(f'Manager of {p.repo}', 'manager', a.program, a.memory, a.needs, p.repo) for p in s.projects.values()]
            elif a.kind != 'deployer' and (a.looks_at != 'simulator' or on_a_phone(s, a)) and ('xcode' not in a.needs or on_the_mac(s, a)):
                people.append((a.name, a.looks_at or a.kind, a.program, a.memory, a.needs, None))
        people += [(f'tests {n}', 'test', None, max((p.memory for p in s.projects.values()), default=4), (), None) for n in range(1, s.tests + 1)]
        if any(p.mac for p in s.projects.values()):
            people.append(('Mac builds', 'mac', None, 10, ['xcode'], None))
        db.write('UPDATE agent SET active = 0')
        for name, role, model, memory, needs, manages in people:
            manages = manages and db.value('SELECT id FROM project WHERE name = ?', manages)
            can, needs = needs, [n if n != 'xcode' or role == 'mac' else 'workshop' for n in needs]
            place = mac if role == 'mac' else None if 'iphone' in needs else machine
            old = db.row('SELECT * FROM agent WHERE name = ?', name)
            if old and old['role'] != role:
                raise Refused(f'{name} cannot become something else. Give the new agent a new name.')
            if old:
                db.write('UPDATE agent SET model = ?, machine = ?, memory_mb = ?, needs = ?, can = ?, active = 1 WHERE id = ?', model, place, memory * 1024, json.dumps(needs), json.dumps(can), old['id'])
            else:
                db.add('agent', name=name, role=role, model=model, machine=place, memory_mb=memory * 1024, needs=needs, can=list(can), manages=manages)
        db.write('DELETE FROM allowed')
        for p in s.projects.values():
            db.write('''INSERT INTO allowed SELECT p.id, a.id FROM project p, agent a WHERE p.name = ? AND a.active AND a.role <> 'manager' AND (a.role = 'test' OR a.role = 'mac' AND ? OR a.role <> 'mac' AND ? OR a.name IN (SELECT value FROM json_each(?))) AND (a.role <> 'simulator' OR ?)
                AND (? OR a.role = 'mac' OR NOT EXISTS (SELECT 1 FROM json_each(a.can) WHERE value = 'xcode'))''',
                     p.repo, bool(p.mac), not p.agents, json.dumps(p.agents), bool(p.mac), bool(p.workshop))
