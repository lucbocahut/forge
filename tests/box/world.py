"""A small project, a fake login, and the least an engine does: repeat what is not reported yet."""
import json
from pathlib import Path
import subprocess
import time

from forge.box.boundary import Boundary
from forge.box.runner import Runner
from forge.box.source import Source

KEY = 'invented-key-of-the-fake-model-0001'


def git(path, *args):
    return subprocess.run(['git', '-c', 'user.name=T', '-c', 'user.email=t@example.com', '-C', str(path), *args], check=True, capture_output=True, text=True).stdout.strip()


def project(root, name='atlas'):
    """-> its first and second commit. The second one changes one line."""
    work = Path(root) / (name + '-work')
    work.mkdir(parents=True)
    git(work, 'init', '-q', '-b', 'main')
    commits = []
    for text in ('one\n', 'two\n'):
        (work / 'a.txt').write_text(text)
        (work / 'secret-of.txt').write_text(name)
        git(work, 'add', '-A'); git(work, 'commit', '-qm', text.strip())
        commits.append(git(work, 'rev-parse', 'HEAD'))
    git(root, 'clone', '-q', '--bare', str(work), str(Path(root) / (name + '.git')))
    return commits


class World:
    def __init__(self, root, docker, *, name='box-test', image='sha256:' + 'a' * 64, apparmor='forge-box', seccomp=None, boot=lambda: 'boot-1', user='1000:1000', commits=None):
        self.root, self.docker, self.image, self.boot = Path(root), docker, image, boot
        self.commits = commits or project(self.root / 'source')
        self.place = Boundary(docker, name=name, apparmor=apparmor, seccomp=seccomp, user=user)
        self.facts, self.settings, self.sessions, self.heard, self.extra, self.late = {}, {}, {}, [], [], 0
        self.runner = self.new_runner()

    def new_runner(self):
        self.runner = Runner(self.root / 'runner', 'server', self.place, Source(lambda name: self.root / 'source' / (name + '.git')), self.prepare, self.login,
                             boot=lambda: self.boot(), clock=lambda: time.time() + self.late)
        return self.runner

    def login(self, program, until):
        return {'login': {'key': KEY}}

    def prepare(self, c):
        limits = {'memory_mb': 768, 'processor': 1, 'processes': 128, 'disk_mb': 64, 'minutes': 5}
        settings = {'image': self.image, 'program': 'fake', 'model': 'small', 'network': 'none', 'code': 'write' if c['task'] == 'build' else 'read', **self.settings.get(c['fence'], {})}
        settings['limits'] = {**limits, **settings.get('limits', {})}
        facts = self.facts.get(c['fence'], {})
        return {'settings': settings, 'instructions': 'Do it.', 'schema': {}, 'facts': facts, 'test': facts.get('test'), 'ready': facts.get('ready')}

    # ---- the engine's side

    def start(self, fence, do=(), *, task='build', about='', head=None, tip=None, work=1, continues=None, settings=None, **facts):
        self.facts[fence], self.settings[fence] = {'do': list(do), 'fence': fence, **facts}, settings or {}
        self.sessions[fence] = {'state': 'asked', 'command': {'do': 'start', 'fence': fence, 'task': task, 'about': about, 'head': head, 'tip': tip or self.commits[1], 'work': work,
                                                              'project': 'atlas', 'machine': 'server', 'agent': 'juno', 'continues': continues}}

    def stop(self, fence):
        self.sessions[fence]['state'] = 'ended'

    def commands(self):
        out = [s['command'] for s in self.sessions.values() if s['state'] == 'asked']
        return out + [{'do': 'stop', 'fence': f, 'machine': 'server'} for f, s in self.sessions.items() if s['state'] == 'ended'] + self.extra

    def report(self, fact):
        fact = json.loads(json.dumps(fact))
        self.heard.append(fact)
        if fact['kind'] == 'machine':
            for f, s in self.sessions.items():
                if f in fact['running'] and s['state'] == 'asked':
                    s['state'] = 'running'
                elif f not in fact['running'] and s['state'] in ('running', 'ended') and 'seen' in s:
                    s['state'] = 'gone'
                if f in fact['running']:
                    s['seen'] = True
        s = self.sessions.get(fact.get('fence'))
        if s and fact['kind'] == 'done' and s['state'] != 'gone':
            if 'head' in fact.get('result', {}):                      # as whoever publishes it does
                git(self.root / 'source/atlas.git', 'fetch', '-q', str(self.runner.result(fact['fence'])), f'refs/forge/kept/head:refs/heads/{fact["fence"]}')
            s.setdefault('done', fact)
            s['state'] = 'ended'
        if s and fact['kind'] == 'gone':
            s['state'] = 'gone'
        if fact['kind'] == 'effect':
            self.extra = [c for c in self.extra if c['key'] != fact['key']]

    def step(self):
        self.runner.step(self.commands(), self.report)

    def until(self, true, seconds=40):
        end = time.monotonic() + seconds
        while not true():
            if time.monotonic() > end:
                raise AssertionError(f'it did not happen: {self.sessions} {self.heard[-3:]}')
            self.step()
            time.sleep(.05)

    def finish(self, *fences, seconds=40):
        self.until(lambda: all(self.sessions[f]['state'] == 'gone' for f in fences), seconds)
        return self.sessions[fences[0]].get('done')

    def outcome(self, fence):
        return json.loads((self.runner.folder(fence) / 'outcome').read_text())

    def on_disk(self):
        """Everything the runner keeps."""
        return b''.join(p.read_bytes() for p in (self.root / 'runner').rglob('*') if p.is_file())
