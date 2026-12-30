"""A store made by an earlier version: it gets the new form by itself, keeps everything, and a crash leaves one form or the other."""
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from forge.engine import Engine, Store, store
from forge.service.__main__ import other_form
from simulation.world import World

ROOT = Path(__file__).resolve().parents[1]
OLD = ROOT / 'tests/fixtures/forms/0.sql'          # as commit b6d1206 made it


def form(db):
    return sorted(r[0] for r in db.execute('SELECT sql FROM sqlite_master WHERE sql IS NOT NULL'))


def rows(db):
    """Everything in it, without the columns and the table that are new."""
    names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' AND name <> 'waited' ORDER BY name")]
    fields = {n: [r[1] for r in db.execute(f'PRAGMA table_xinfo({n})') if (n, r[1]) not in (('machine', 'power'), ('history', 'code'))] for n in names}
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

    def busy(self):
        """A store in the middle of the work: open sessions, an open question, and failed verdicts about commits that are still the newest."""
        w = World(5, path=str(self.path))
        self.addCleanup(w.db.db.close)
        open_ = lambda name: "SELECT v.* FROM verdict v JOIN work w ON w.id = v.work AND w.head = v.head WHERE NOT v.passed AND v.counts AND v.name = '%s'" % name
        for i in range(6):
            w.at(480 + i, lambda i=i: w.issue(('atlas', 'letters')[i % 2], 20, fail=0, checks=['security'], first=('code', 'security')[i // 2 % 2]))
            w.at(500 + 12 * i, lambda: w.issue('pocket', 20, ask={'text': 'Which way?'}))
        while not (len(w.db.all(open_('code'))) > 1 and w.db.row(open_('security')) and w.db.row('SELECT 1 FROM verdict WHERE passed') and w.db.row('SELECT 1 FROM question WHERE ended_at IS NULL') and w.db.row('SELECT 1 FROM session WHERE ended_at IS NULL')):
            self.assertLess(w.now, 900, 'such a moment never came')
            w.run(max(480, w.now + .25))
            if w.db.row('SELECT 1 FROM verdict WHERE NOT passed'):
                for p in ('atlas', 'letters'):
                    w.hang_some(9, task='manage', project=p)      # so that what was sent back stays so for a while
        return w

    def test_the_waits_begin_with_the_new_form_and_the_work_goes_on(self):
        """In the middle of the work: the earlier form has no waits and no codes, and everything else stays. After the next update they are written again."""
        w = self.busy()
        Engine(w.db).report(w.db.setting('clock') + 1, {'kind': 'switch', 'state': 'stopped', 'by': 'command'})
        self.assertTrue(w.db.all('SELECT 1 FROM waited') and w.db.all('SELECT 1 FROM history WHERE code IS NOT NULL'))
        before = rows(w.db.db)
        w.db.db.close()
        store.back(self.path, 3)
        db = sqlite3.connect(self.path)
        self.assertEqual((rows(db), db.execute('PRAGMA user_version').fetchone()[0]), (before, 3))
        self.assertEqual(db.execute("SELECT count(*) FROM sqlite_master WHERE name LIKE 'waited%'").fetchone()[0], 0)
        db.close()
        s = Store(str(self.path))
        self.addCleanup(s.db.close)
        self.assertEqual((form(s.db), rows(s.db), s.value('SELECT count(*) FROM waited')), (form(self.new.db), before, 0))
        engine = Engine(s)
        for i in range(1, 4):
            engine.report(s.setting('clock') + 60, {'kind': 'switch', 'state': ('stopped', 'running')[i % 2], 'by': 'command'})
            engine.step(s.setting('clock') + 60)
        self.assertGreater(s.value('SELECT count(*) FROM waited'), 0)
        self.assertEqual(s.value('SELECT code FROM history ORDER BY id DESC'), 'forge on')

    def test_the_trigger_changes_in_the_middle_of_the_work_and_back(self):
        w = self.busy()
        new, before = form(w.db.db), rows(w.db.db)
        guard = lambda db: db.execute("SELECT sql FROM sqlite_master WHERE name = 'verdict_kept'").fetchone()[0]
        w.db.db.close()
        store.back(self.path, 1)
        db = sqlite3.connect(self.path)
        self.assertEqual((rows(db), db.execute('PRAGMA user_version').fetchone()[0], guard(db)), (before, 1, store.BACK[1]))
        same = lambda f: [x for x in f if not x.startswith(('CREATE TRIGGER verdict_kept', 'CREATE TABLE history')) and 'waited' not in x]
        self.assertEqual(same(form(db)), same(new))
        self.assertEqual([x for x in form(db) if 'waited' in x or 'code TEXT)' in x], [])
        with self.assertRaises(sqlite3.IntegrityError):
            db.execute('DELETE FROM verdict WHERE NOT passed')
        db.close()
        s = Store(str(self.path))
        self.assertEqual((form(s.db), rows(s.db), s.steps()), (new, before, len(store.STEPS)))
        s.db.close()

    def test_only_an_overruled_finding_can_go(self):
        s = self.busy().db
        where = 'WHERE work = ? AND head = ? AND name = ?'
        def goes(v):
            try:
                return s.write('DELETE FROM verdict ' + where, v['work'], v['head'], v['name']).rowcount == 1
            except sqlite3.IntegrityError:
                return False
        def overruled(v, session):
            s.add('event', project=s.value('SELECT project FROM work WHERE id = ?', v['work']), work=v['work'], kind='overruled', key=f'overruled:{v["work"]}:{v["head"]}:{v["name"]}:{session}', at=1, handled_at=1)
        every = s.all('SELECT * FROM verdict')
        for v in every:
            for change in ('passed = 1 - passed', "finding = 'other words'", 'counts = 1 - counts'):
                with self.assertRaises(sqlite3.IntegrityError):
                    s.write(f'UPDATE verdict SET {change} ' + where, v['work'], v['head'], v['name'])
            overruled(v, v['session'] + 1000)                      # about another time that it was looked at
        self.assertFalse(any(map(goes, every)))
        s.write("UPDATE event SET handled_at = 1 WHERE handled_at IS NULL")
        code = [v for v in every if v['name'] == 'code' and not v['passed']]
        s.write("UPDATE work SET head = 'newer' WHERE id = ?", code[0]['work'])      # one of them was replaced meanwhile
        for v in every:
            overruled(v, v['session'])
        self.assertEqual([tuple(v)[:3] for v in every if goes(v)], [tuple(v)[:3] for v in code[1:]])
        self.assertGreater(len(code), 1)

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
