"""A container program for tests without one. Containers are plain local processes, so nothing here proves that anything is closed off.
It shows what was asked for, keeps what Docker keeps, and can break off at any call."""
import io
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tarfile
import time

from forge.box import boundary
from forge.box.docker import Unclear

INSIDE = Path(boundary.__file__).parent / 'inside'


class Killed(BaseException):
    """The runner died here."""


class Pretend:
    def __init__(self, folder):
        self.folder, self.things = Path(folder), {'container': {}, 'volume': {}, 'network': {}}
        self.children, self.calls, self.starts, self.die_at, self.after, self.mute, self.said = {}, [], [], None, False, False, set()
        self.opt = self.folder / 'opt'
        shutil.copytree(INSIDE, self.opt)
        shutil.copyfile(Path(__file__).with_name('fake.py'), self.opt / 'fake.py')

    def __call__(self, args, *, input=None, timeout=30, limit=4 * 1024**2, check=True):
        if self.mute:
            raise Unclear('no answer')
        self.calls.append(args)
        hit = self.die_at is not None and len(self.calls) == self.die_at
        if hit and not self.after:
            raise Killed()
        out = self.answer(args, input)
        if hit:
            raise Killed()
        if out is None and check:
            raise Unclear(' '.join(args[:2]))
        return out if out is None or len(out) <= limit else (_ for _ in ()).throw(Unclear('too much'))

    def lines(self, args, seconds):
        assert args[0] == 'events'
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            for name, child in list(self.children.items()):
                if child.poll() is not None and name not in self.said:
                    self.said.add(name)
                    yield name.encode()
            time.sleep(.02)

    def save(self, args, path, limit, seconds):
        out = self(args, limit=limit)
        Path(path).write_bytes(out)
        return True

    def alive(self, name=''):
        """The processes of one container, or of all: each has the folder of its container in its command."""
        rows = subprocess.run(['ps', '-axww', '-o', 'pid=,stat=,command='], capture_output=True, text=True, check=True).stdout.splitlines()
        where = str(self.folder / name.removesuffix('-agent'))
        return [int(r.split()[0]) for r in rows if where in r and not r.split()[1].startswith('Z')]

    def end(self, name):
        """When the first program of a container ends, the kernel ends all the others in it. Here that has to be done by hand."""
        child = self.children[name]
        if child.poll() is None:
            child.kill(); child.wait()
        for pid in self.alive(name):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def close(self):
        for name in self.children:
            self.end(name)
        end = time.monotonic() + 5
        while (left := self.alive()) and time.monotonic() < end:
            time.sleep(.05)
        assert not left, f'still running: {left}'

    def state(self, name):
        value, child = self.things['container'][name], self.children.get(name)
        if child and child.poll() is not None and value['State']['Status'] == 'running':
            self.end(name)
            code = child.returncode
            value['State'] = {'Status': 'exited', 'Running': False, 'ExitCode': code if code >= 0 else 128 - code, 'OOMKilled': False}
        return value

    def answer(self, args, input):
        def given(flag):
            return [args[i + 1] for i, a in enumerate(args[:-1]) if a == flag]
        kind, rest = (args[0], args[1:]) if args[0] in self.things else ('container', args)
        if kind == 'container' and args[:2] == ['image', 'inspect']:
            return b'["PATH=/elsewhere", "PYTHON_VERSION=3.12.1", "GPG_KEY=0123", "LD_PRELOAD=/x"]\n'
        do, things = rest[0], self.things[kind]
        if do == 'version':
            return b'29.1.3\n'
        if do == 'ls':
            wanted = [f.split('=', 2)[1:] for f in given('--filter')]
            rows = []
            for name in things:
                value = self.state(name) if kind == 'container' else things[name]
                labels = value['Config']['Labels'] if kind == 'container' else value['Labels']
                if all(labels.get(k) == v for k, v in wanted):
                    state = value['State']['Status'] if kind == 'container' else ''
                    rows.append(f'{labels.get("forge.fence", "")}\t{name}\t{state}' if wanted else name)
            return '\n'.join(rows).encode()
        if do == 'inspect':
            return json.dumps([self.state(rest[1]) if kind == 'container' else things[rest[1]]]).encode() if rest[1] in things else None
        if do == 'create':
            labels, name = dict(x.split('=', 1) for x in given('--label')), given('--name')[0] if kind == 'container' else args[-1]
            if name in things:
                return None
            options = dict(x.split('=', 1) for x in given('--opt'))
            if kind == 'network':
                things[name] = dict(Name=name, Labels=labels, Driver='bridge', Internal='--internal' in args, EnableIPv6=False, Options=options)
            elif kind == 'volume':
                things[name] = dict(Name=name, Labels=labels, Driver='local', Options=options)
                (self.folder / name).mkdir()
            else:
                at, mounts = args.index('--entrypoint'), []
                for raw in given('--mount'):
                    f = dict(p.split('=', 1) for p in raw.split(',') if '=' in p)
                    mounts.append(dict(Type=f['type'], Name=f['source'], Source=f['source'], Destination=f['target'], RW='readonly' not in raw.split(',')))
                memory, network = int(given('--memory')[0][:-1]) * 1024**2, given('--network')[0]
                things[name] = dict(Id=name, Config=dict(Image=args[at + 2], Entrypoint=[args[at + 1]], Cmd=args[at + 3:], User=given('--user')[0], Labels=labels),
                    HostConfig=dict(ReadonlyRootfs='--read-only' in args, Privileged='--privileged' in args, CapAdd=given('--cap-add'), CapDrop=given('--cap-drop'), SecurityOpt=given('--security-opt'),
                                    Memory=memory, MemorySwap=memory, PidsLimit=int(given('--pids-limit')[0]), NanoCpus=round(float(given('--cpus')[0]) * 1e9),
                                    PortBindings={}, IpcMode=given('--ipc')[0], NetworkMode=network),
                    Mounts=mounts, NetworkSettings={'Networks': {network: {}}}, State=dict(Status='created', Running=False, ExitCode=0))
            return b''
        if do == 'connect':
            self.things['container'][args[-1]]['NetworkSettings']['Networks'][args[-2]] = {}
            return b''
        if do == 'rm':
            if args[-1] in self.children:
                self.end(args[-1]); del self.children[args[-1]]
            if things.pop(args[-1], None) and kind == 'volume':
                shutil.rmtree(self.folder / args[-1])
            return b''
        name = args[-1]
        if do == 'start':
            value = things[name]
            value['State'] = dict(Status='running', Running=True, ExitCode=0)
            if name.endswith('-agent'):
                self.starts.append(name)
                where = {m['Destination']: m['Source'] for m in value['Mounts']}
                with open(self.folder / (name + '.log'), 'ab') as log:
                    self.children[name] = subprocess.Popen([sys.executable, '-I', str(self.opt / 'job.py'), str(self.folder / where['/work']), where['/run/forge-input']],
                                                           stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True)
            return b''
        if do == 'kill':
            if self.children.get(name) and self.children[name].poll() is None:
                self.children[name].send_signal(signal.SIGTERM) if '--signal' in args else self.end(name)
            return b''
        if do == 'logs':
            log = self.folder / (name + '.log')
            if name.endswith('-gateway'):
                return b'ready'
            return b'\n'.join(log.read_bytes().splitlines()[-int(given('--tail')[0]):]) if log.exists() else b''
        if do == 'cp':
            if args[1] == '-a':
                box = args[3].split(':')[0]
                with tarfile.open(fileobj=io.BytesIO(input)) as pack:
                    (self.folder / box.replace('-agent', '-work') / 'login.json').write_bytes(pack.extractfile('login.json').read())
                return b''
            box, path = args[1].split(':')
            path, out = self.folder / box.replace('-agent', '-work') / path.removeprefix('/work/'), io.BytesIO()
            if not path.is_symlink() and not path.exists():
                return None
            with tarfile.open(fileobj=out, mode='w') as pack:
                pack.add(path, path.name)
            return out.getvalue()
        raise AssertionError(args)
