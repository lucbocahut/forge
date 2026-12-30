"""Carries out what the engine decides and reports what became of it.

What makes it safe is the order. A session is on disk before anything of it exists. That it may have started is on disk before
it starts, so it never starts twice. Its package is on disk before anything is removed. It is gone only when nothing of it is
left. `step` may be killed anywhere; the next one goes on from the disk and from what is really there.
"""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import threading
import time

from . import package
from .boundary import Refused
from .docker import Unclear
from .source import Unusable

LOG = logging.getLogger(__name__)
GRACE = 10


class Away(Exception):
    """The model cannot be used now: `state` is 'limit' or 'signed out'."""
    def __init__(self, state, seconds=900):
        super().__init__(state)
        self.state, self.seconds = state, seconds


def write(path, value):
    """Complete and on disk once this returns, or not there."""
    path, raw = Path(path), value if isinstance(value, bytes) else json.dumps(value).encode()
    new = path.with_name(path.name + '.new')
    new.unlink(missing_ok=True)
    with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), 'wb') as stream:
        stream.write(raw); stream.flush(); os.fsync(stream.fileno())
    os.rename(new, path)
    settle(path.parent)


def settle(folder):
    place = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(place)
    finally:
        os.close(place)


class NotYet(Exception):
    """Something this session needs is still being made or fetched. Nobody's failure: it is asked for again at the next pass.
    `free`: Forge itself is getting it ready, so this waiting takes nothing from the session's time."""
    def __init__(self, why, free=False):
        super().__init__(why)
        self.free = free


class Equipment(ValueError):
    """Its tools did not work or never came, so there is no answer that counts. Not the agent's fault, and not the code's.
    `lasting`: trying again would not help."""
    def __init__(self, why, lasting=False):
        super().__init__(why)
        self.lasting = lasting


def plain(command, answer):
    """The answer as it is."""
    return answer['result']


class Session:
    """One folder. A mark is a file; it is there or it is not."""
    def __init__(self, folder):
        self.folder = Path(folder)
        about = json.loads((self.folder / 'session.json').read_text())
        self.command, self.settings, self.task, self.given = about['command'], about['settings'], about['task'], about['given']
        self.fence = self.command['fence']

    def has(self, mark):
        return (self.folder / mark).exists()

    def read(self, mark, otherwise=None):
        return json.loads((self.folder / mark).read_text()) if self.has(mark) else otherwise

    def mark(self, mark, value=True):
        write(self.folder / mark, value)


class Runner:
    """`prepare(command)` -> {settings, instructions, facts, schema, test}: what the agent is and is told.
    `login(program, until)` -> {'login': the content of the login file}, or names and values for the environment; or raises Away.
    Both may raise NotYet, and `prepare` Equipment: then the session ends before it began. `form(command, answer)` -> what the engine wants to know of an agent's answer; it raises ValueError when that cannot be used.
    `offers()` -> what was proven to work on this machine, or None when that is not known yet.
    `proven(command, files)` -> None, or why the files of a builder that has the Mac cannot be handed in.
    `load()` -> the machine's one minute load, only written down: it decides nothing. A Linux VM does not see the Mac around it."""

    def __init__(self, root, machine, place, source, prepare, login, *, form=plain, offers=lambda: None, proven=lambda command, files: None, load=lambda: os.getloadavg()[0], clock=time.time, boot=None):
        self.root, self.machine, self.place, self.source = Path(root), machine, place, source
        self.prepare, self.login, self.clock = prepare, login, clock
        self.form, self.offers, self.proven, self.load, self.counting = form, offers, proven, load, threading.Lock()
        self.said = {}
        self.boot = boot or (lambda: Path('/proc/sys/kernel/random/boot_id').read_text().strip())
        self.sessions, self.packages, self.looked = self.root / 'sessions', self.root / 'packages', clock()
        for folder in (self.sessions, self.packages):
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)

    @contextmanager
    def alone(self):
        lock = os.open(self.root / 'lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)               # said aloud: a program that another thread is just starting holds a copy for a moment
        finally:
            os.close(lock)

    def wait(self, seconds=10):
        """Until a container ended, also one that ended during the last step. The time is only for when that is missed."""
        return self.place.ended(self.looked, seconds)

    def folder(self, fence):
        return self.sessions / hashlib.sha256(fence.encode()).hexdigest()[:32]

    def all(self):
        return [Session(f) for f in sorted(self.sessions.iterdir()) if not f.name.startswith('.')]

    def step(self, commands, report):
        """One pass. `report(fact)` hands a fact to the engine; when it returns, the fact was heard."""
        with self.alone():
            self.looked = self.clock()
            for old in self.sessions.glob('.old-*'):
                shutil.rmtree(old)
            there, sure = self.place.look(), True
            mine = [c for c in commands if c.get('machine') == self.machine]
            self.said = {f: why for f, why in self.said.items() if any(c.get('fence') == f for c in mine)}
            stops = {c['fence'] for c in mine if c['do'] == 'stop'}
            for c in mine:
                if c['do'] == 'start' and c['fence'] not in stops and not self.folder(c['fence']).exists():
                    try:
                        self.receive(c)
                    except NotYet as why:
                        self.waits(c['fence'], why)
                        if why.free:
                            report({'kind': 'waits', 'fence': c['fence']})
                    except Equipment as why:
                        report({'kind': 'done', 'fence': c['fence'], 'result': {'failed': str(why), 'cannot' if why.lasting else 'machine': True}})
            for s in self.all():
                try:
                    self.advance(s, there.get(s.fence), s.fence in stops, report)
                except Unclear as error:
                    LOG.warning('%s: %s', s.folder.name, error)
                    sure = sure and not self.restarted(s)
            for fence in sorted(stops):
                if not self.folder(fence).exists() and self.place.remove(fence):        # its folder was lost, or it never came this far
                    report({'kind': 'gone', 'fence': fence})
            for c in mine:
                if c['do'] == 'clean':
                    self.clean(c, report)
            if sure:
                self.say_machine(report)

    def waits(self, fence, why):
        """Said once, not at every pass."""
        if self.said.get(fence) != str(why):
            self.said[fence] = str(why)
            LOG.info('%s waits: %s', fence, why)

    # ---- a new session

    def receive(self, c):
        """The package in, complete and frozen in one move."""
        given = self.prepare(c)
        settings, booked = given['settings'], c.get('limits') or {}
        if booked:                                             # the memory is what the engine booked; the others are the most it may have
            own = settings['limits']
            settings = {**settings, 'limits': {**own, 'memory_mb': booked['memory_mb'], 'processor': min(own['processor'], booked['processors']),
                                               'processes': min(own['processes'], booked['processes'])}}
        new = self.sessions / ('.new-' + self.folder(c['fence']).name)
        shutil.rmtree(new, ignore_errors=True)
        folder = new / 'input'
        folder.mkdir(mode=0o700, parents=True)
        base = c.get('head') or c.get('tip')
        task = {'fence': c['fence'], 'task': c['task'], 'about': c.get('about', ''), 'program': settings.get('program'), 'model': settings.get('model'),
                'code': settings['code'], 'phone': bool(settings.get('phone')), 'mac': bool(settings.get('mac')), 'base': base, 'merge': c['tip'] if c.get('about') == 'test' and c.get('head') and c.get('tip') else None,
                'deadline': self.clock() + 60 * settings['limits']['minutes'], 'grace': GRACE, 'environment': {**self.place.declared(settings['image']), **self.place.environment(settings)},
                **{k: given.get(k) for k in ('instructions', 'facts', 'schema', 'test')}}
        problem = None
        try:
            self.go_on(c, settings, task, folder)
            if settings['code'] != 'none':
                self.packages_for(c, settings, task, given.get('ready'), folder)
                self.source.pack(c['project'], [x for x in (base, c.get('tip')) if x], folder / 'source.bundle')
        except Unusable as error:
            problem = str(error)
        raw = json.dumps(task, ensure_ascii=False).encode()
        write(folder / 'assignment.json', raw)
        for f in folder.iterdir():
            f.chmod(0o444)
        folder.chmod(0o755)                                    # read by the container's own user
        write(new / 'session.json', {'command': c, 'settings': settings, 'task': {k: task.get(k) for k in ('base', 'deadline', 'ready')},
                                     'given': hashlib.sha256(raw).hexdigest()})
        if problem:
            write(new / 'outcome', {'status': 'failed', 'why': 'Its code could not be prepared: ' + problem})
        os.rename(new, self.folder(c['fence']))
        settle(self.sessions)

    def packages_for(self, c, settings, task, ready, folder):
        """Installed packages of this project, for this image and for the lock file on the main branch. Only a session with the task
        'ready' makes them: it gets the main branch alone, never a job's code. A job with another lock file installs for itself.
        `image` names the image they were made in, when that is not this session's own."""
        if not ready:
            return
        if any(not re.fullmatch(r'(?!\.)[A-Za-z0-9._-]+(/(?!\.)[A-Za-z0-9._-]+)*', ready[k]) for k in ('lock', 'folder')):
            raise Unusable('the place of its packages')
        number = self.source.number(c['project'], c['tip'], ready['lock'])
        if c['task'] == 'ready' and (c.get('head') or settings.get('program') or settings['code'] != 'read' or not number):
            raise Unusable('packages are made from the main branch alone')
        name = hashlib.sha256(json.dumps([c['project'], number, c['task'] != 'ready' and ready.get('image') or settings['image'], ready['lock'], ready['folder']]).encode()).hexdigest()[:32]
        place = self.packages / hashlib.sha256(c['project'].encode()).hexdigest()[:16]
        if number:
            task['ready'] = {'lock': ready['lock'], 'folder': ready['folder'], 'number': number, 'file': f'{place.name}/{name}.tar'}
            if c['task'] != 'ready' and (self.packages / task['ready']['file']).exists():
                os.link(self.packages / task['ready']['file'], folder / 'ready.tar')

    def keep_packages(self, s):
        """Two for each project: the newest, and the one that sessions begun before it may still ask for."""
        target = self.packages / s.task['ready']['file']
        target.parent.mkdir(mode=0o700, exist_ok=True)
        new = target.with_suffix('.new')
        new.unlink(missing_ok=True)
        if not self.place.ready(s.fence, s.task['ready']['folder'], new):
            new.unlink(missing_ok=True)
            return False
        new.chmod(0o444)
        os.rename(new, target)
        settle(target.parent)
        for old in sorted(target.parent.glob('*.tar'), key=lambda p: p.stat().st_mtime)[:-2]:
            old.unlink()
        return True

    def go_on(self, c, settings, task, folder):
        """What an earlier session left here saves time, and nothing depends on it: without it the work starts from the commit."""
        place = c.get('continues') and self.folder(c['continues'])
        if not place or not (place / 'outcome').exists():
            return
        old = Session(place)
        if old.command['project'] != c['project'] or old.settings.get('program') != settings.get('program') or not old.has('gone'):
            return
        if old.has('kept/conversation'):
            shutil.copyfile(place / 'kept/conversation', folder / 'conversation')
            task['conversation'] = old.read('outcome')['conversation']
        if old.has('kept/changes') and (old.read('outcome')['status'] in ('stopped', 'late') or old.read('outcome').get('unproven') or self.gave_way(old)) and settings['code'] == 'write' and old.task['base'] == task['base']:
            shutil.copyfile(place / 'kept/changes', folder / 'kept.bundle')

    def gave_way(self, s):
        """This builder stopped by itself, because the Mac was not free. It goes on with its files."""
        out = s.read('outcome', {})
        return s.command['task'] == 'build' and out.get('status') == 'ok' and isinstance(out.get('answer'), dict) and out['answer'].get('outcome') == 'waits'

    # ---- one session, one step further

    def restarted(self, s):
        """The machine started anew since: nothing of it can run any more, and that is nobody's failure."""
        return s.has('started') and not s.has('outcome') and s.read('started')['boot'] != self.boot()

    def advance(self, s, there, stop, report):
        if s.has('gone'):
            if not s.has('heard'):
                report({'kind': 'gone', 'fence': s.fence})
                s.mark('heard')
            return
        if self.restarted(s):
            return self.remove(s)                               # the machine's report says it, so that it counts as the machine's trouble
        if not s.has('outcome'):
            if stop and (not s.has('started') or there == 'ready'):
                s.mark('outcome', {'status': 'stopped', 'why': 'It had not started.'})
            elif not s.has('started') or there == 'ready':
                return self.launch(s)
            elif there == 'running':
                return self.watch(s, stop)
            elif there == 'ended':
                self.keep(s, stop)
            else:
                s.mark('outcome', {'status': 'lost'})
        if not s.has('told'):
            self.tell(s, report)
        if stop or s.read('outcome')['status'] == 'lost':
            self.remove(s)
            report({'kind': 'gone', 'fence': s.fence})
            s.mark('heard')

    def launch(self, s):
        s.mark('began')
        try:
            self.place.put(s.fence, s.settings, s.folder / 'input', s.given)
            if s.settings.get('program'):
                try:
                    login = self.login(s.settings['program'], s.task['deadline'])
                except NotYet as why:
                    return self.waits(s.fence, why)
                s.mark('secrets', package.leaves(login))        # what must never be seen again is known here before the agent can see it
                self.place.hand(s.fence, login)
        except Refused as error:
            return s.mark('outcome', {'status': 'failed', 'why': f'It could not start: {error}'})
        except Away as error:
            return s.mark('outcome', {'status': 'refused', 'why': error.state, 'seconds': error.seconds})
        s.mark('started', {'boot': self.boot(), 'at': self.clock()})
        self.place.start(s.fence)

    def busiest(self, s):
        """The highest load of the machine while this session ran."""
        load, before = round(self.load(), 1), s.read('load', 0)
        if load > before:
            s.mark('load', load)
        return max(load, before)

    def excused(self, s):
        """Tests that ran out of time may have had a slow moment. They run once more; the second time it counts. A failed test always counts."""
        same = ('project', 'head', 'tip')
        if any(o.has('excused') and o.fence != s.fence and all(o.command.get(k) == s.command.get(k) for k in same) for o in self.all()):
            return False
        s.mark('excused')
        return True

    def watch(self, s, stop):
        now = self.clock()
        self.busiest(s)
        if stop or now > s.task['deadline'] + GRACE + 20:       # it ends itself at its deadline; this is for one that does not
            if not s.has('stopping'):
                s.mark('stopping', now)
                self.place.ask(s.fence)
            elif now > s.read('stopping') + GRACE + 10:
                self.place.ask(s.fence, force=True)
            return
        old, new = s.read('pulse', {}), self.place.beat(s.fence)
        if new and (new.get('said', 0) > old.get('said', -1) or new.get('processor', 0) > old.get('processor', 0) + 1):
            s.mark('pulse', {**new, 'new': True})

    def keep(self, s, stop):
        """The package out: checked, saved, and only then written down as the outcome."""
        self.busiest(s)
        writes, secrets, kept = s.settings['code'] == 'write', s.read('secrets', []), s.folder / 'kept'
        got = self.place.take(s.fence, writes)
        out = package.read(s.fence, got, secrets)
        kept.mkdir(mode=0o700, exist_ok=True)
        if got['changes']:
            write(kept / 'changes', got['changes'])
        if out.get('conversation'):
            write(kept / 'conversation', got['conversation'])
        if stop:
            out['status'] = 'stopped'                           # too late: nobody waits for this package any more
        elif out['status'] == 'ok' and s.command['task'] == 'build' and isinstance(out.get('answer'), dict) and out['answer'].get('outcome') == 'done':       # else it says itself why there is none
            try:
                files = self.source.accept(s.command['project'], kept / 'changes', out.get('head'), s.task['base'], secrets)
                if s.settings.get('mac') and (why := self.proven(s.command, files)):
                    out.update(status='failed', why=why, unproven=True)
            except Unusable as error:
                why = str(error)
                if out.get('head') == s.task['base']:           # it says done, without a commit: the manager reads why
                    said = [out['answer'].get('summary'), *(r.get('how_tested') for r in [out['answer'].get('result')] if isinstance(r, dict))]
                    why += '. The builder says: ' + ' '.join(str(x) for x in said if x)
                out.update(status='failed', why=why)
        elif out['status'] == 'ok' and s.command['task'] == 'ready' and not self.keep_packages(s):
            out.update(status='failed', why='Its packages could not be kept.')
        s.mark('outcome', {**out, 'ended': self.clock()})

    def tell(self, s, report):
        out, program = s.read('outcome'), s.settings.get('program')
        measured = {k: v for k, v in (out.get('used') or s.read('pulse', {})).items() if k in ('memory', 'processor', 'disk')} | {'load': s.read('load', 0)}
        fact = {'kind': 'done', 'fence': s.fence, 'measured': measured}
        if out.get('tokens'):
            fact['used'] = {k: out['tokens'][k] for k in ('in', 'cached', 'out')} | ({'model': s.settings['model']} if s.settings.get('model') else {})
        if out['status'] in ('stopped', 'lost'):                # the engine knows, or hears that it is gone
            return s.mark('told')
        if out['status'] == 'refused':
            report({'kind': 'model', 'name': program, 'version': self.count('model'), 'state': 'signed out' if out.get('why') == 'signed out' else 'limit',
                    'seconds': out.get('seconds')})
            fact['away'] = True
        elif s.command.get('about') == 'test' and out['status'] == 'late' and self.excused(s):
            fact['away'] = True
        elif not program and out['status'] in ('ok', 'red', 'conflict', 'late'):
            fact['result'] = {'result': {'ok': 'passed', 'conflict': 'conflict'}.get(out['status'], 'failed')}
        elif self.gave_way(s):
            fact['result'] = {'waits': 'mac'}
        else:
            answer = out.get('answer') if out['status'] == 'ok' else None
            try:
                if not isinstance(answer, dict) or answer.get('outcome') != 'done':
                    raise ValueError('')
                fact['result'] = dict(self.form(s.command, answer))
                if s.command['task'] == 'build':
                    fact['result']['head'] = out['head']
            except (ValueError, KeyError, TypeError, AttributeError) as error:
                why = str(error) if isinstance(answer, dict) and answer.get('outcome') == 'done' else answer.get('why') or answer.get('summary') if isinstance(answer, dict) else out.get('why')
                fact['result'] = {'failed': str(why or 'It ran out of time.')[:600]}
                if out.get('machine') is True or isinstance(error, Equipment):
                    fact['result']['machine'] = True            # no memory, or no phone: not the agent's fault
                if isinstance(answer, dict) and answer.get('outcome') in ('failed', 'blocked'):
                    fact['result']['cannot'] = True             # it says so itself, so the same agent would say it again
                if isinstance(answer, dict) and answer.get('outcome') == 'blocked':
                    said = answer.get('missing') if isinstance(answer.get('missing'), list) else []
                    fact['result']['missing'] = [{k: str(m.get(k, ''))[:300] for k in ('kind', 'name', 'why')} for m in said[:10] if isinstance(m, dict)]
        report(fact)
        s.mark('told')

    def remove(self, s):
        if s.has('began') and not self.place.remove(s.fence):
            raise Unclear('something of it is still there')
        (s.folder / 'secrets').unlink(missing_ok=True)
        shutil.rmtree(s.folder / 'input', ignore_errors=True)
        s.mark('gone')

    # ---- the machine

    def clean(self, c, report):
        """Only what belongs to finished work, and only when nothing of it runs."""
        done = [s for s in self.all() if s.command.get('work') is not None and s.command['work'] in c['works']]
        if all(s.has('gone') for s in done):
            for s in done:
                if self.held(s) and s.fence not in c.get('results', ()):        # those the engine names were published, or never will be
                    (s.folder / 'kept/conversation').unlink(missing_ok=True)
                else:
                    self.drop(s)
            report({'kind': 'effect', 'key': c['key'], 'ok': True})

    def held(self, s):
        """A builder's accepted result: until the engine names it, this may be the only copy."""
        return s.command['task'] == 'build' and s.read('outcome', {}).get('status') == 'ok'

    def result(self, fence):
        """The file with a builder's commits, for the `publish` command that names this session."""
        return self.folder(fence) / 'kept/changes'

    def drop(self, s):
        """Out of sight in one move, so that a half-deleted session is never read."""
        away = self.sessions / ('.old-' + s.folder.name)
        os.rename(s.folder, away)
        settle(self.sessions)
        shutil.rmtree(away)

    def count(self, name):
        """A number that only grows, also over restarts."""
        with self.counting:
            path = self.root / 'counts'
            counts = json.loads(path.read_text()) if path.exists() else {}
            counts[name] = counts.get(name, 0) + 1
            write(path, counts)
            return counts[name]

    def boots(self):
        path, now = self.root / 'boot', self.boot()
        known = json.loads(path.read_text()) if path.exists() else {'id': None, 'boot': 0}
        if known['id'] != now:
            known = {'id': now, 'boot': known['boot'] + 1}
            write(path, known)
        return known['boot']

    def say_machine(self, report):
        """Whatever may still hold memory counts as running."""
        here = {s: s.read('pulse', {}) for s in self.all() if s.has('began') and not s.has('gone')}
        offers = self.offers()
        moved, disk = [s for s, pulse in here.items() if pulse.pop('new', False)], shutil.disk_usage(self.root)
        report({'kind': 'machine', 'name': self.machine, 'version': self.count('machine'), 'boot': self.boots(), 'up': True, 'disk': disk.used / disk.total,
                'running': [s.fence for s in here], 'moved': [s.fence for s in moved],
                **({} if offers is None else {'offers': offers}),
                'used': {s.fence: {k: pulse.get(k) for k in ('memory', 'processor', 'disk')} for s, pulse in here.items() if pulse}})
        for s in moved:
            s.mark('pulse', here[s])
