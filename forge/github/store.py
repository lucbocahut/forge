"""What was read, what is to be sent and how far it got. One file and one writer for each project. No login is ever in here."""
from contextlib import contextmanager
import json
import sqlite3

SCHEMA = '''
CREATE TABLE setting (name TEXT PRIMARY KEY, value) WITHOUT ROWID;
CREATE TABLE issue (number INTEGER PRIMARY KEY, version INTEGER NOT NULL, open INTEGER NOT NULL, trusted INTEGER NOT NULL,
  title TEXT NOT NULL, body TEXT NOT NULL, author TEXT NOT NULL, text_hash TEXT NOT NULL, updated TEXT NOT NULL);
CREATE TABLE comment (id INTEGER PRIMARY KEY, number INTEGER NOT NULL, author TEXT NOT NULL, trusted INTEGER NOT NULL,
  body TEXT NOT NULL, updated TEXT NOT NULL);
CREATE INDEX comment_on ON comment (number, id);
CREATE TABLE branch (                     -- made by Forge, one for each piece of work
  work INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, head TEXT NOT NULL, pull INTEGER,
  state TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'merged', 'closed')), odd TEXT, odd_at REAL);  -- odd: where it ends instead
CREATE TABLE fact (id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL UNIQUE, data TEXT NOT NULL, taken INTEGER NOT NULL DEFAULT 0);
CREATE INDEX fact_open ON fact (id) WHERE NOT taken;
CREATE TABLE job (                        -- saved before anything is sent
  id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, data TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'done', 'refused')),
  plan TEXT NOT NULL DEFAULT '{}', sent_at REAL, again_at REAL NOT NULL DEFAULT 0, made_at REAL NOT NULL);
CREATE INDEX job_open ON job (id) WHERE state = 'open';
'''


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path, isolation_level=None, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.before_write = None             # tests put a crash here
        self.db.execute('PRAGMA journal_mode = WAL')
        self.db.execute('PRAGMA synchronous = FULL')
        if not self.db.execute("SELECT 1 FROM sqlite_master WHERE name = 'setting'").fetchone():
            self.db.executescript('BEGIN IMMEDIATE;' + SCHEMA + 'COMMIT;')

    def all(self, sql, *values):
        return self.db.execute(sql, values).fetchall()

    def row(self, sql, *values):
        return self.db.execute(sql, values).fetchone()

    def value(self, sql, *values):
        row = self.row(sql, *values)
        return row[0] if row else None

    def write(self, sql, *values):
        if self.before_write:
            self.before_write()
        return self.db.execute(sql, values)

    def get(self, name, default=None):
        value = self.value('SELECT value FROM setting WHERE name = ?', name)
        return default if value is None else value

    def set(self, **values):
        for name, value in values.items():
            self.write('INSERT INTO setting VALUES (?, ?) ON CONFLICT DO UPDATE SET value = excluded.value', name, value)

    def fact(self, key, /, **data):
        """Something the engine should hear. The same key counts once."""
        self.write('INSERT OR IGNORE INTO fact (key, data) VALUES (?, ?)', key, json.dumps(data))

    @contextmanager
    def together(self):
        """All writes inside happen, or none."""
        self.db.execute('BEGIN IMMEDIATE')
        try:
            yield
            if self.before_write:
                self.before_write()
        except BaseException:
            self.db.execute('ROLLBACK')
            raise
        self.db.execute('COMMIT')
