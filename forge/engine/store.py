"""The engine's SQLite store. Every report and every step is one transaction, so a crash leaves all of it or nothing."""
from contextlib import contextmanager
from pathlib import Path
import json
import sqlite3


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
            self.db.executescript('BEGIN IMMEDIATE;' + schema + 'COMMIT;')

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
