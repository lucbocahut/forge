"""One project on GitHub. Give it what the engine wants, call `step` now and then, and pass its facts on to the engine."""
from contextlib import contextmanager
import fcntl
import json
from pathlib import Path
import re

from .reading import Reading
from .source import Bad, Source
from .store import Store
from .wire import Away, No, Wire
from .writing import Later, Writing

KINDS = {'publish', 'merge', 'issue', 'comment', 'close', 'sync', 'again', 'update', 'workshop'}
SLOWEST = 900                                # seconds: the longest pause during an outage


class Busy(Exception):
    """Another program is the writer of this project."""


class Project(Reading, Writing):
    def __init__(self, folder, name, login, me, people, start='ready', secrets=lambda: (), address='https://api.github.com', site='https://github.com', timeout=20):
        """`me`: the name Forge writes under. `people`: whose words count.
        `start`: 'ready', only their label starts work; or 'people', an issue only they wrote starts too."""
        if not re.fullmatch(r'[\w.-]+/[\w.-]+', name) or start not in ('ready', 'people'):
            raise ValueError('not a project')
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        self.name, self.me, self.people, self.start, self.secrets = name, me.lower(), {p.lower() for p in people}, start, secrets
        self.writer = open(folder / 'writer.lock', 'a')
        try:
            fcntl.flock(self.writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.writer.close()
            raise Busy(f'Another program already writes to {name}.') from None
        self.wire = Wire(login, address, timeout)
        self.store = Store(folder / 'github.sqlite')
        self.source = Source(folder / 'commits.git', f'{site}/{name}.git', self.wire)
        self.main = self.node = None

    def close(self):
        self.store.db.close()
        self.writer.close()                  # another program may be the writer now

    def api(self, method, path, data=None):
        return self.wire.ask(method, f'/repos/{self.name}{path}', data)

    def hidden(self):
        return [*self.secrets(), self.wire.token()]

    # ---- in and out

    def want(self, now, command):
        """Save one thing to do. The engine may ask again as often as it likes: its key counts once -> whether it is new"""
        kind, d = command['do'], {k: v for k, v in command.items() if k not in ('do', 'key', 'project')}
        if kind not in KINDS:
            raise ValueError(f'not something for GitHub: {kind}')
        if kind == 'publish':
            d = dict(work=int(d['work']), title=str(d['title']), text=str(d.get('text', '')), issues=[int(n) for n in d.get('issues', [])],
                     bundle=str(d['bundle']), head=d['head'], base=d['base'], **{'with': list(d.get('with', []))})
        with self.store.together():
            return bool(self.save_job(now, command['key'], kind, d))

    def facts(self):
        """What the engine has not heard yet, oldest first: [(id, fact)]"""
        return [(r['id'], json.loads(r['data'])) for r in self.store.all('SELECT id, data FROM fact WHERE NOT taken ORDER BY id')]

    def taken(self, id):
        self.store.write('UPDATE fact SET taken = 1 WHERE id = ?', id)

    def text(self, number):
        """An issue with its comments, for an agent. `trusted` says whose words may be followed; the rest is only information."""
        i = self.store.row('SELECT * FROM issue WHERE number = ?', number)
        return i and dict(number=number, title=i['title'], body=i['body'], author=i['author'], open=bool(i['open']), trusted=bool(i['trusted']), comments=[
            dict(author=c['author'], trusted=bool(c['trusted']), text=c['body']) for c in self.store.all('SELECT * FROM comment WHERE number = ? ORDER BY id', number)])

    def give(self, path, **commits):
        """One file with these commits, for a runner: give('source.bundle', base=..., tip=...)"""
        with self.told(0):
            self.look_around(0)
            self.source.give(path, self.main, **commits)

    def fetch(self, now, *commits):
        """Have these commits here -> when GitHub may be asked again, or None"""
        def bring():
            try:
                self.source.need(self.main, *commits)
            except Bad as bad:
                raise Away(str(bad)) from None
        return self.guarded(now, bring)

    # ---- the work

    def read(self, now):
        """Take in everything that changed -> when GitHub may be asked again, or None"""
        return self.guarded(now, lambda: self.read_all(now))

    def step(self, now):
        """Do what is due -> when to come back, or None when nothing is left to do"""
        def work():
            for job in self.store.all("SELECT * FROM job WHERE state = 'open' AND again_at <= ? ORDER BY id", now):
                self.one(now, job)
        if self.store.value("SELECT 1 FROM job WHERE state = 'open' AND again_at <= ?", now):
            away = self.guarded(now, work)
            if away:
                return away
        return self.store.value("SELECT min(again_at) FROM job WHERE state = 'open'")

    def one(self, now, job):
        try:
            getattr(self, 'do_' + job['kind'])(now, job, json.loads(job['data']), json.loads(job['plan']))
        except Later as later:
            with self.store.together():
                self.store.write('UPDATE job SET again_at = ? WHERE id = ?', now + later.seconds, job['id'])
        except Bad as bad:
            self.refuse(now, job, str(bad))
        except No as no:
            if no.status in (401, 403):      # not this job's fault
                raise
            self.refuse(now, job, str(no))

    def guarded(self, now, do):
        """Nothing is asked while GitHub wants to be left alone."""
        s = self.store
        if now < s.get('away_until', 0):
            return s.get('away_until')
        try:
            with self.told(now):
                self.look_around(now)
                do()
        except (Away, KeyError, TypeError, AttributeError, IndexError) as away:
            if not isinstance(away, Away):
                away = Away(f'An answer from GitHub could not be understood ({type(away).__name__}).')
            tries = s.get('tries', 0) + 1
            until = now + (min(SLOWEST, away.seconds * 2 ** min(tries - 1, 10)) if away.counted else away.seconds)
            with s.together():
                s.set(away_until=until, tries=tries, away_why=away.why)
                if not away.counted or tries == 5:
                    self.trouble(now, away.why)
            return until
        if s.get('tries') or s.get('away_until'):
            with s.together():
                s.set(tries=0, away_until=0)
        return None

    @contextmanager
    def told(self, now):
        """What a person has to repair is said once a day, and tried again."""
        try:
            yield
        except No as no:
            raise Away(str(no) if no.status not in (401, 403, 404) else {
                404: 'The project is gone from GitHub, or Forge may no longer see it.'}.get(no.status, f'Forge may not do this on GitHub. {no.words}'.strip()), 600, False) from None

    def trouble(self, now, why):
        self.store.fact(f'trouble:{int(now // 86400)}:{why}', kind='trouble', project=self.name, why=why)
