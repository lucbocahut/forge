"""A store made by an earlier version: it gets the new form by itself, keeps everything, and a crash leaves one form or the other."""
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from forge.engine import Store, store
from forge.service.__main__ import other_form
from simulation.world import World

ROOT = Path(__file__).resolve().parents[1]
OLD = ROOT / 'tests/fixtures/forms/0.sql'          # as commit b6d1206 made it


def form(db):
    return sorted(r[0] for r in db.execute('SELECT sql FROM sqlite_master WHERE sql IS NOT NULL'))


def rows(db):
    """Everything in it, without the column that is new."""
    names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    fields = {n: [r[1] for r in db.execute(f'PRAGMA table_xinfo({n})') if (n, r[1]) != ('machine', 'power')] for n in names}
    return {n: sorted(map(repr, (tuple(r) for r in db.execute(f'SELECT {", ".join(fields[n])} FROM {n}')))) for n in names}


def old_store(path, days=2):
    """A store in the old form with the work of some days in it."""
    world = World(3)
    for i in range(12):
        world.at(i * 60, world.issue, world.rnd.choice(list(world.issues)))
    world.run(days * 1440)
    db = sqlite3.connect(path)
    db.execute('PRAGMA journal_mode = WAL')
    db.executescript(OLD.read_text())
    guards = db.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'").fetchall()
    with db:                                       # they check one decision at a time, not a whole copy
        for name, _ in guards:
            db.execute(f'DROP TRIGGER {name}')
        for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'").fetchall():
            fields = [r[1] for r in db.execute(f'PRAGMA table_xinfo({name})') if not r[6]]
            db.execute(f'DELETE FROM {name}')
            db.executemany(f'INSERT INTO {name} ({", ".join(fields)}) VALUES ({", ".join("?" * len(fields))})', [tuple(r) for r in world.db.db.execute(f'SELECT {", ".join(fields)} FROM {name}')])
        for _, sql in guards:
            db.execute(sql)
    return db


class Forward(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.path = Path(t.name) / 'engine.sqlite'
        self.new = Store()
        self.addCleanup(self.new.db.close)

    def test_an_old_store_gets_the_new_form_and_keeps_everything(self):
        db = old_store(self.path)
        before = rows(db)
        self.assertGreater(sum(map(len, before.values())), 200)
        self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 0)
        db.close()
        for _ in range(2):                         # the first start, and the next one
            s = Store(str(self.path))
            self.assertEqual((rows(s.db), form(s.db), s.steps()), (before, form(self.new.db), len(store.STEPS)))
            self.assertEqual(s.all('SELECT power FROM machine WHERE power IS NOT NULL'), [])
            self.assertEqual((s.value('PRAGMA integrity_check'), s.all('PRAGMA foreign_key_check')), ('ok', []))
            s.db.close()

    def test_a_crash_leaves_one_form_or_the_other(self):
        old_store(self.path, 1).close()
        before = self.path.read_bytes()
        die = '''
import os, sqlite3, sys
from forge.engine import store
class Dying(sqlite3.Connection):
    left = int(sys.argv[2])
    def execute(self, sql, *more):
        if self.left == 0:
            os._exit(9)
        self.left -= 1
        return super().execute(sql, *more)
make = sqlite3.connect
store.sqlite3.connect = lambda *a, **k: make(*a, **k, factory=Dying)
store.Store(sys.argv[1])
'''
        seen = []
        for left in range(4, 20):
            for more in self.path.parent.glob('engine.sqlite*'):
                more.unlink()
            self.path.write_bytes(before)
            ended = subprocess.run([sys.executable, '-c', die, str(self.path), str(left)], cwd=ROOT).returncode
            db = sqlite3.connect(self.path)
            steps = db.execute('PRAGMA user_version').fetchone()[0]
            self.assertEqual(form(db) == form(self.new.db), steps == len(store.STEPS))
            self.assertIn(steps, (0, len(store.STEPS)))
            db.close()
            Store(str(self.path)).db.close()       # the next start goes on from there
            seen.append((ended, steps))
        self.assertIn((9, 0), seen)
        self.assertEqual(seen[-1], (0, len(store.STEPS)))

    def test_several_parts_that_open_it_at_once(self):
        old_store(self.path, 1).close()
        failed = []

        def opens():
            try:
                Store(str(self.path)).db.close()
            except Exception as error:
                failed.append(error)
        threads = [threading.Thread(target=opens) for _ in range(8)]
        [t.start() for t in threads], [t.join() for t in threads]
        self.assertEqual(failed, [])
        self.assertEqual(form(sqlite3.connect(self.path)), form(self.new.db))

    def test_looking_whether_it_fits_changes_nothing(self):
        db = old_store(self.path, 1)
        was = form(db)
        self.assertEqual(other_form(self.path.parent), [])
        self.assertEqual((form(db), db.execute('PRAGMA user_version').fetchone()[0]), (was, 0))
        db.execute('CREATE TABLE another (id INTEGER)')
        self.assertEqual(other_form(self.path.parent), [str(self.path)])
        db.close()

    def test_the_way_back_keeps_everything_and_gives_exactly_the_earlier_form(self):
        """An update failed after the store had changed: the earlier version finds its own form, with what was written since."""
        self.assertEqual(len(store.BACK), len(store.STEPS))
        db = old_store(self.path)
        was = form(db)
        db.close()
        s = Store(str(self.path))
        s.set('since', 'written by the new version')
        s.write("UPDATE machine SET power = 'full'")
        before = rows(s.db)
        s.db.close()
        store.back(self.path, 0)
        db = sqlite3.connect(self.path)
        self.assertEqual((form(db), rows(db), db.execute('PRAGMA user_version').fetchone()[0]), (was, before, 0))
        db.close()
        Store(str(self.path)).db.close()           # and the next update can come
        db = sqlite3.connect(self.path)
        self.assertEqual((form(db), rows(db)), (form(self.new.db), before))
        db.close()
        for wrong in (99, -1):
            with self.assertRaises(store.Newer):
                store.back(self.path, wrong)

    def test_a_way_back_that_does_not_work_changes_nothing(self):
        s = Store(str(self.path))
        was = form(s.db)
        s.db.close()
        with patch.object(store, 'BACK', ('ALTER TABLE machine DROP COLUMN power', 'ALTER TABLE machine DROP COLUMN nobody')), patch.object(store, 'STEPS', store.STEPS * 2):
            db = sqlite3.connect(self.path); db.execute('PRAGMA user_version = 2'); db.close()
            with self.assertRaises(sqlite3.Error):
                store.back(self.path, 0)
        db = sqlite3.connect(self.path)
        self.assertEqual((form(db), db.execute('PRAGMA user_version').fetchone()[0]), (was, 2))
        db.close()

    def test_a_store_from_a_later_version_is_left_alone(self):
        s = Store(str(self.path))
        s.db.execute('PRAGMA user_version = 99')
        s.db.close()
        with self.assertRaises(store.Newer):
            Store(str(self.path))


if __name__ == '__main__':
    unittest.main()
