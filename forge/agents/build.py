"""From an agent file to an image and start settings.

An image is a chain of layers on one base. Its name is a fingerprint of everything that goes in,
so the same input has the same name and is never built twice.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time
import tomllib

from .files import Refused, read

LAYERS = Path(__file__).parent / 'layers'
INSIDE = Path(__file__).parent.parent / 'box/inside'          # the runner's own programs, laid on top at the end
ORDER = ('web', 'database', 'browser', 'images', 'security', 'rust')   # one fixed order, so images share what they can
PROGRAMS = ('claude', 'codex')
PREFIX = 'agents-'
SECRET_NAMES = re.compile(r'(^\.env|\.pem$|\.key$|^id_(rsa|ed25519)|credentials|auth\.json$)', re.I)
SECRET_TEXT = re.compile(rb'-----BEGIN [A-Z ]*PRIVATE KEY|\bgh[pousr]_[A-Za-z0-9]{30}|\bsk-[A-Za-z0-9_-]{20}|\bAKIA[A-Z0-9]{16}')


def content(folder):
    if not folder.is_dir():
        raise Refused(f'{folder.name}: this part of the image is not there.')
    digest = hashlib.sha256()
    for path in sorted(p for p in folder.rglob('*') if p.is_file() and '__pycache__' not in p.parts):
        data = path.read_bytes()
        if SECRET_NAMES.search(path.name) or SECRET_TEXT.search(data):
            raise Refused(f'{folder.name}/{path.relative_to(folder)} looks like a secret; an image never holds one.')
        digest.update(f'{path.relative_to(folder)}\0{path.stat().st_mode & 0o111:o}\0{len(data)}\0'.encode() + data)
    return digest.hexdigest()


def tag(name, *parts):
    return PREFIX + name + ':' + hashlib.sha256('\0'.join((name, *parts)).encode()).hexdigest()[:16]


def needs_first(name):
    path = LAYERS / name / 'layer.toml'
    return tuple(tomllib.loads(path.read_text()).get('after', ())) if path.exists() else ()


def plan(agent):
    """The steps to this agent's image, each (tag, folder, build arguments). The last one is the image."""
    wanted = set(agent.needs) & set(ORDER)
    while more := {x for name in wanted for x in needs_first(name)} - wanted:
        wanted |= more
    base = tag('base', content(LAYERS / 'base'))
    steps, parent = [(base, 'base', {})], base
    for name in ORDER:
        if name in wanted:
            step = tag(name, parent, content(LAYERS / name))
            steps.append((step, name, {'PARENT': parent}))
            parent = step
    if agent.program in PROGRAMS:
        # The model program is made once and laid on top, so a new version of it rebuilds nothing else.
        program = tag('model-' + agent.program, base, content(LAYERS / agent.program))
        steps.append((program, agent.program, {'PARENT': base}))
        steps.append((tag('image', parent, program, content(LAYERS / 'join'), content(INSIDE)), 'join', {'PARENT': parent, 'MODEL': program}))
    return steps


def versions():
    """Today's fingerprint of each layer's own content: what a proof is about."""
    base = content(LAYERS / 'base')
    return {name: hashlib.sha256((base + content(LAYERS / name)).encode()).hexdigest()[:16] for name in ORDER}


def on_a_mac(agent):
    return 'iphone' in agent.needs


def start(agent, image):
    """What the runner needs, and nothing about the host. `image` is the exact ID, never a name that could move."""
    memory, busy = agent.memory * 1024, bool(set(agent.needs) & set(ORDER))
    return {'image': image, 'program': agent.program, 'model': agent.model or None, 'code': agent.code, 'network': agent.network,
            'limits': {'memory_mb': memory, 'disk_mb': memory // 2, 'processes': 1024 if busy else 256, 'processor': 2 if busy else 1,
                       'minutes': agent.minutes}}


def docker(*argv, **more):
    return subprocess.run(('docker', *argv), text=True, capture_output=True, **more)


def identity(name, run=docker):
    """The exact ID of an image that is here, or nothing."""
    done = run('image', 'inspect', '--format', '{{.Id}}', name)
    return done.stdout.strip() if done.returncode == 0 else None


def build(agent, run=docker, clock=time.monotonic):
    """Build what is not there yet. Returns the image's ID and the seconds for each step, 0 when it was there."""
    if on_a_mac(agent):
        raise Refused(f'{agent.name} works on a Mac; there is no image to build.')
    took = {}
    for name, folder, arguments in plan(agent):
        began = clock()
        if identity(name, run):
            took[name] = 0
            continue
        options = [x for key, value in arguments.items() for x in ('--build-arg', f'{key}={value}')]
        if folder == 'join':
            options += ['--build-context', f'inside={INSIDE}']
        done = run('build', '--quiet', '--tag', name, '--label', 'forge.agents=1', *options, str(LAYERS / folder))
        if done.returncode:
            raise RuntimeError(f'{name} could not be built: ' + (done.stderr or done.stdout)[-3000:])
        took[name] = round(clock() - began, 1)
    return identity(name, run), took


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('what', choices=('check', 'plan', 'build'))
    parser.add_argument('folder', type=Path)
    parser.add_argument('agent', nargs='*')
    chosen = parser.parse_args()
    from .capabilities import CONNECTED
    agents = read(chosen.folder, known=(*ORDER, *CONNECTED))
    for name in chosen.agent or agents:
        agent = agents[name]
        if chosen.what == 'plan':
            print(name, *(step for step, *_ in plan(agent)))
        elif chosen.what == 'build' and not on_a_mac(agent):
            image, took = build(agent)
            print(json.dumps({'agent': name, 'took': took, **start(agent, image)}), flush=True)


if __name__ == '__main__':
    main()
