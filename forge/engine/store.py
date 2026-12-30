"""The engine's SQLite store. Every report and every step is one transaction, so a crash leaves all of it or nothing."""
from contextlib import contextmanager
from pathlib import Path
import json
import sqlite3

# How a store that an earlier version made gets the form of `schema.sql`: one step after the other, only forward. A step is never
# changed once a version with it was used; a new one goes to the end. `PRAGMA user_version` says how many a store has had.
STEPS = (
    'ALTER TABLE machine ADD COLUMN power TEXT',
    'DROP TRIGGER verdict_kept',
    '''CREATE TRIGGER verdict_kept BEFORE DELETE ON verdict WHEN OLD.passed OR NOT OLD.counts OR OLD.name IN ('test', 'mac', 'security')
  OR OLD.head IS NOT (SELECT head FROM work WHERE id = OLD.work)
  OR NOT EXISTS (SELECT 1 FROM event e JOIN work w ON w.project = e.project WHERE w.id = OLD.work AND e.key = 'overruled:' || OLD.work || ':' || OLD.head || ':' || OLD.name || ':' || OLD.session)
BEGIN SELECT RAISE(ABORT, 'a verdict never goes, unless a manager overruled the finding'); END''',
    'ALTER TABLE history ADD COLUMN code TEXT',
    """CREATE TABLE waited (id INTEGER PRIMARY KEY, turn TEXT NOT NULL, project INTEGER, work INTEGER, code TEXT NOT NULL, data TEXT NOT NULL DEFAULT '{}', since REAL NOT NULL, until REAL)""",
    'CREATE UNIQUE INDEX waited_open ON waited (turn) WHERE until IS NULL',
    'CREATE INDEX waited_work ON waited (work) WHERE work IS NOT NULL',
)
# The way back from each step, for an update that fails after it: the earlier version then goes on with everything that was written since.
BACK = (
    'ALTER TABLE machine DROP COLUMN power',
    """CREATE TRIGGER verdict_kept BEFORE DELETE ON verdict BEGIN SELECT RAISE(ABORT, 'a verdict never goes'); END""",
    'DROP TRIGGER verdict_kept',
    'ALTER TABLE history DROP COLUMN code',
    'DROP TABLE waited',
    'DROP INDEX waited_open',
    'DROP INDEX waited_work',
)


class Newer(Exception):
    """A later version of Forge made or changed this store."""


def back(path, steps):
    """Give a store the form it had after so many steps, in one transaction. No program may be using it."""
    db = sqlite3.connect(path, isolation_level=None)
    try:
        db.execute('BEGIN IMMEDIATE')
        had = db.execute('PRAGMA user_version').fetchone()[0]
        if not 0 <= steps <= had <= len(BACK):
            raise Newer(f'There is no way back from step {had} to step {steps}.')
        for step in reversed(BACK[steps:had]):
            db.execute(step)
        if db.execute('PRAGMA foreign_key_check').fetchone() or db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise sqlite3.DatabaseError('the store is not whole')
        db.execute(f'PRAGMA user_version = {steps}')
        db.execute('COMMIT')
    finally:
        db.close()                             # what was not committed never happened


class Store:
    def __init__(self, path=':memory:'):
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.before_write = None  # tests put a crash here
        self.db.execute('PRAGMA foreign_keys = ON')
        if path != ':memory:':
            self.db.execute('PRAGMA journal_mode = WAL')
            self.db.execute('PRAGMA synchronous = FULL')
        if not self.db.execute("SELECT 1 FROM sqlite_master WHERE name = 'setting'").fetchone():
            schema = Path(__file__).with_name('schema.sql').read_text()
            self.db.executescript('BEGIN IMMEDIATE;' + schema + f'PRAGMA user_version = {len(STEPS)}; COMMIT;')
        elif self.steps() != len(STEPS):
            self.forward()

    def steps(self):
        return self.db.execute('PRAGMA user_version').fetchone()[0]

    def forward(self):
        """All missing steps in one transaction: a crash leaves the old form or the new one."""
        self.db.execute('BEGIN IMMEDIATE')
        try:
            done = self.steps()                # another program may have been first
            if done > len(STEPS):
                raise Newer(f'This store has had {done} steps, and this version of Forge knows {len(STEPS)}.')
            for step in STEPS[done:]:
                self.db.execute(step)
            self.db.execute(f'PRAGMA user_version = {len(STEPS)}')
        except BaseException:
            self.db.execute('ROLLBACK')
            raise
        self.db.execute('COMMIT')

    def all(self, sql, *values):
        return self.db.execute(sql, values).fetchall()

    def row(self, sql, *values):
        return self.db.execute(sql, values).fetchone()

    def value(self, sql, *values):
        row = self.db.execute(sql, values).fetchone()
        return row[0] if row else None

    def write(self, sql, *values):
        if self.before_write:
            self.before_write(sql)
        return self.db.execute(sql, values)

    def add(self, table, **values):
        values = {k: json.dumps(v) if isinstance(v, (list, dict)) else v for k, v in values.items()}
        return self.write(f"INSERT INTO {table} ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})", *values.values()).lastrowid

    def set(self, name, value):
        self.write('INSERT INTO setting VALUES (?, ?) ON CONFLICT (name) DO UPDATE SET value = excluded.value', name, value)

    def setting(self, name, default=None):
        value = self.value('SELECT value FROM setting WHERE name = ?', name)
        return default if value is None else value

    @contextmanager
    def together(self):
        """All writes inside happen, or none."""
        self.db.execute('BEGIN IMMEDIATE')
        try:
            yield
            if self.before_write:
                self.before_write('COMMIT')
        except BaseException:
            self.db.execute('ROLLBACK')
            raise
        self.db.execute('COMMIT')

    @contextmanager
    def attempt(self):
        """Inside `together`: undo only this part when it fails."""
        self.db.execute('SAVEPOINT attempt')
        try:
            yield
        except BaseException:
            self.db.execute('ROLLBACK TO attempt')
            self.db.execute('RELEASE attempt')
            raise
        self.db.execute('RELEASE attempt')
