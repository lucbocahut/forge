"""Read one agent file. Unknown, missing or too generous settings are refused, never ignored."""
from dataclasses import dataclass
from pathlib import Path
import re
import tomllib

# What each kind may have at most, and what it gets when the file says nothing. A file can only make it narrower.
# An inspector also says what it looks at. (code, network, memory in GB, minutes)
# The memory is provisional, from the first measurements in the lab.
KINDS = {
    'builder': ('write', 'packages', 6, 45),
    'deployer': ('read', 'packages', 4, 45),
    'manager': ('read', 'none', 2, 10),
    'watch': ('none', 'none', 2, 10),
}
LOOKS_AT = {          # the engine's names for the checks
    'code': ('read', 'none', 2, 20),
    'tryout': ('read', 'packages', 3, 20),
    'privacy': ('read', 'none', 2, 20),
    'security': ('read', 'none', 2, 20),
    'simulator': ('read', 'none', 3, 20),             # the simulator itself is on the Mac, held by the build that passed
}
CODE = ('none', 'read', 'write')
NETWORK = ('none', 'packages')
PROGRAMS = ('claude', 'codex', 'local')
ALLOWED = {'name', 'kind', 'looks_at', 'model', 'needs', 'memory', 'code', 'network', 'minutes', 'alone', 'extra'}
NAME = re.compile(r'[a-z][a-z0-9-]{0,30}')
MODEL = re.compile(r'([a-z]+)(?:/([a-z0-9][a-z0-9.-]{0,60}))?')


class Refused(ValueError):
    """One plain sentence about what is wrong with a file."""


@dataclass(frozen=True)
class Agent:
    name: str
    kind: str      # builder, inspector, deployer, manager or watch; it fixes the form of the result, see forms.py
    looks_at: str  # only for an inspector
    program: str   # the first half of `model`: whose program runs it
    model: str     # the second half: which of its models; empty means the program's own choice
    needs: tuple
    memory: int
    code: str
    network: str
    minutes: int
    alone: bool
    extra: str


def choice(where, name, value, allowed):
    if value not in allowed:
        raise Refused(f'{where}: {name} is {value!r}; it must be one of {", ".join(allowed)}.')
    return value


def number(where, name, value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise Refused(f'{where}: {name} is {value!r}; it must be a whole number from {low} to {high}.')
    return value


def parse(text, where='agent file', known=()):
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise Refused(f'{where}: this is not a valid file ({error}).') from None
    if unknown := sorted(set(data) - ALLOWED):
        raise Refused(f'{where}: unknown setting {", ".join(unknown)}.')
    if missing := [key for key in ('name', 'kind', 'model') if key not in data]:
        raise Refused(f'{where}: {" and ".join(missing)} must be there.')
    if not isinstance(data['name'], str) or not NAME.fullmatch(data['name']):
        raise Refused(f'{where}: name must be short, in small letters.')
    kind = choice(where, 'kind', data['kind'], ('inspector', *KINDS))
    looks_at = data.get('looks_at', '')
    if kind == 'inspector':
        code, network, memory, minutes = LOOKS_AT[choice(where, 'looks_at', looks_at, tuple(LOOKS_AT))]
    elif 'looks_at' in data:
        raise Refused(f'{where}: only an inspector has looks_at.')
    else:
        code, network, memory, minutes = KINDS[kind]
    if not isinstance(data['model'], str) or not (found := MODEL.fullmatch(data['model'])):
        raise Refused(f'{where}: model must look like "claude" or "claude/haiku".')
    program, model = found[1], found[2] or ''
    needs = data.get('needs', [])
    if not isinstance(needs, list) or not all(isinstance(x, str) for x in needs) or len(set(needs)) != len(needs):
        raise Refused(f'{where}: needs must be a list of different names.')
    for name in needs:
        if not NAME.fullmatch(name) or known and name not in known:
            raise Refused(f'{where}: nobody knows the capability {name!r}.')
    wanted = {'code': choice(where, 'code', data.get('code', code), CODE),
              'network': choice(where, 'network', data.get('network', network), NETWORK)}
    for name, order, most in (('code', CODE, code), ('network', NETWORK, network)):
        if order.index(wanted[name]) > order.index(most):
            raise Refused(f'{where}: this {kind} gets at most {name} = {most!r}, not {wanted[name]!r}.')
    alone, extra = data.get('alone', False), data.get('extra', '')
    if type(alone) is not bool:
        raise Refused(f'{where}: alone must be true or false.')
    if not isinstance(extra, str) or len(extra) > 600:
        raise Refused(f'{where}: extra is at most a few sentences.')
    return Agent(data['name'], kind, looks_at, choice(where, 'the first part of model', program, PROGRAMS), model,
                 tuple(sorted(needs)), number(where, 'memory', data.get('memory', memory), 1, 64),
                 wanted['code'], wanted['network'], number(where, 'minutes', data.get('minutes', minutes), 1, 240),
                 alone, extra)


def read(folder, known=()):
    agents = {}
    for path in sorted(Path(folder).glob('*.toml')):
        agent = parse(path.read_text(), path.name, known)
        if agent.name != path.stem:
            raise Refused(f'{path.name}: the name inside is {agent.name!r}; both must be the same.')
        agents[agent.name] = agent
    return agents
