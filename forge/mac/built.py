"""What the Mac did, written down: one row for each attempt of each build, and when each iPhone was held. See docs/mac.md.

A file of its own beside the engine's store. The check of a commit never depends on it: when it cannot be written, that is only said in the log.
What GitHub or the phone did not say stays NULL, and nothing that is known is ever replaced by that.
"""
import functools
import json
import logging
import re
import sqlite3

from ..github.wire import Away, No
from .check import JOB, when as moment

LOG = logging.getLogger('forge')
FILE = 'mac.sqlite'
JOBS = (JOB, 'workshop')
OPEN, IDLE = 600, 3600         # seconds between two looks at GitHub's list: while a build is not over, and otherwise
SOME, TRIES = 10, 5            # so many builds are asked about at a time, and each one so often once GitHub calls it over
SCHEMA = '''
CREATE TABLE IF NOT EXISTS build (
  project TEXT NOT NULL, run INTEGER NOT NULL, attempt INTEGER NOT NULL, name TEXT NOT NULL,      -- name: the job; '' while GitHub has none yet
  number INTEGER, job INTEGER, head TEXT NOT NULL, branch TEXT, work INTEGER,
  asked REAL, picked REAL, ended REAL,       -- picked: a Mac took it. NULL means not known, or that it never happened
  status TEXT, result TEXT, runner INTEGER,
  steps TEXT NOT NULL DEFAULT '[]',          -- [{name, result, began, ended}]
  final INTEGER NOT NULL DEFAULT 0, tries INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (project, run, attempt, name));
CREATE TABLE IF NOT EXISTS phone (
  project TEXT NOT NULL, number INTEGER NOT NULL, attempt INTEGER NOT NULL, ready REAL, taken REAL, left_at REAL, PRIMARY KEY (project, number, attempt));
CREATE TABLE IF NOT EXISTS begun (project TEXT PRIMARY KEY, at REAL NOT NULL);
'''


def when(value):
    return moment(value, None)


def opened(path):
    db = sqlite3.connect(path, isolation_level=None, timeout=5)        # no WAL: a copy that is put back must not find the leftovers of another file
    db.row_factory = sqlite3.Row
    return db


def quietly(do):
    @functools.wraps(do)
    def tried(*args, **more):
        try:
            return do(*args, **more)
        except (sqlite3.Error, KeyError, TypeError, AttributeError) as error:         # the last three: an answer of another form
            LOG.warning('what the Mac did could not be written down: %r', error)
    return tried


class Built:
    """For one thread. `project` is its name on GitHub."""

    def __init__(self, path, project=None):
        self.path, self.project, self.next = path, project, 0
        self.db = opened(path)
        self.make()

    @quietly
    def make(self):
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    # ---- builds

    @quietly
    def saw(self, run, attempt, jobs):
        """GitHub's answer about one attempt. The same answer twice changes nothing."""
        ours = [j for j in jobs if j['name'] in JOBS and not (j.get('conclusion') == 'skipped' and not picked(j))]
        newest = attempt == run['run_attempt']
        about = dict(number=run['run_number'], head=run['head_sha'], branch=run.get('head_branch'), work=work_of(run.get('head_branch')))
        begun = when(run.get('created_at')) if attempt == 1 else None
        self.db.execute('BEGIN IMMEDIATE')
        try:
            for j in ours:
                steps = [dict(name=s['name'], result=s.get('conclusion'), began=when(s.get('started_at')), ended=when(s.get('completed_at'))) for s in j.get('steps') or ()]
                over = j['status'] == 'completed'
                self.put(run['id'], attempt, j['name'], **about, job=j.get('id'), status=j['status'], result=j.get('conclusion'), runner=j.get('runner_id') or None, steps=json.dumps(steps),
                         asked=begun or when(j.get('created_at')) or (when(run.get('run_started_at')) if newest else None), picked=when(j.get('started_at')) if picked(j) else None,
                         ended=when(j.get('completed_at')) if over else None, final=int(over and all(s['result'] and (s['ended'] or s['result'] == 'skipped') for s in steps)))
            if ours:
                self.db.execute("DELETE FROM build WHERE project = ? AND run = ? AND attempt = ? AND name = ''", (self.project, run['id'], attempt))
            else:                                              # none yet, or it ended before it had one
                over = not newest or run['status'] == 'completed'
                self.put(run['id'], attempt, '', **about, job=None, status='completed' if over else run['status'], result=run.get('conclusion') if newest else None, runner=None, steps='[]',
                         asked=begun or (when(run.get('run_started_at')) if newest else None), picked=None, ended=None, final=int(over and bool(jobs)))
            self.db.execute('COMMIT')
        except BaseException:
            self.db.execute('ROLLBACK')
            raise

    def put(self, run, attempt, name, **now):
        names = list(now)
        known = ', '.join(f"{n} = coalesce(excluded.{n}, {n})" for n in names if n != 'steps')
        self.db.execute(f'''INSERT INTO build (project, run, attempt, name, {', '.join(names)}) VALUES ({', '.join('?' * (4 + len(names)))})
            ON CONFLICT DO UPDATE SET {known}, steps = CASE excluded.steps WHEN '[]' THEN steps ELSE excluded.steps END WHERE NOT final''', (self.project, run, attempt, name, *now.values()))

    @quietly
    def jobs(self, run, attempt):
        """The jobs of an attempt that is over, as GitHub told them. They never change, so nobody has to ask again. None: ask."""
        rows = self.db.execute("SELECT * FROM build WHERE project = ? AND run = ? AND attempt = ?", (self.project, run, attempt)).fetchall()
        if not rows or not all(r['final'] and r['name'] for r in rows):
            return None
        return [dict(id=r['job'], name=r['name'], run_id=run, run_attempt=attempt, head_sha=r['head'], status=r['status'], conclusion=r['result'], runner_id=r['runner'],
                     steps=[dict(name=s['name'], conclusion=s['result']) for s in json.loads(r['steps'])]) for r in rows]

    @quietly
    def sweep(self, now, github):
        """Whatever nobody looked at: the end of a build whose answer came early, one that was stopped or replaced, one that a person started.
        One question for the whole list, and one more for each build when it is over."""
        if now < self.next:
            return
        self.next, asked = now + IDLE, 0
        try:
            self.db.execute('INSERT INTO begun VALUES (?, ?) ON CONFLICT DO NOTHING', (self.project, now - 86400))
            since = self.db.execute('SELECT at FROM begun WHERE project = ?', (self.project,)).fetchone()[0]
            for run in sorted(github.builds(), key=lambda r: r['run_number']):
                if (when(run.get('created_at')) or now) < since:
                    continue
                for attempt in range(1, run['run_attempt'] + 1):
                    rows = self.db.execute('SELECT name, final, tries FROM build WHERE project = ? AND run = ? AND attempt = ?', (self.project, run['id'], attempt)).fetchall()
                    if rows and all(r['final'] or r['tries'] >= TRIES for r in rows):
                        continue
                    if attempt == run['run_attempt'] and run['status'] != 'completed':
                        if not any(r['name'] for r in rows):
                            self.saw(run, attempt, [])         # it waits or runs: that much is known without asking
                    else:
                        asked += 1
                        if asked > SOME:
                            break
                        self.saw(run, attempt, github.jobs(run['id'], attempt))
                        self.db.execute('UPDATE build SET tries = tries + 1 WHERE project = ? AND run = ? AND attempt = ? AND NOT final', (self.project, run['id'], attempt))
        except (Away, No) as why:
            LOG.info('%s: what the Mac did is not known now: %s', self.project, why)
        if asked > SOME or self.db.execute('SELECT 1 FROM build WHERE project = ? AND NOT final AND tries < ? AND coalesce(asked, 0) > ?', (self.project, TRIES, now - 3 * 86400)).fetchone():
            self.next = now + OPEN

    # ---- iPhones

    @quietly
    def phone(self, at, project, build, what):
        """`what`: ready, taken by its inspector, or left_at. The first time counts."""
        assert what in ('ready', 'taken', 'left_at')
        self.db.execute(f'INSERT INTO phone (project, number, attempt, {what}) VALUES (?, ?, ?, ?) ON CONFLICT DO UPDATE SET {what} = coalesce({what}, excluded.{what})', (project, *build, at))


def picked(job):
    """Whether a Mac took it. GitHub gives a time of starting also to one that was stopped in the queue."""
    return bool(job.get('runner_id') or job.get('steps'))


def work_of(branch):
    found = re.fullmatch(r'forge/work-(\d+)', branch or '')
    return int(found[1]) if found else None

