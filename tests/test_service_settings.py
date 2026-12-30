"""The settings, the copies, and what an agent is told."""
from dataclasses import replace
import json
from pathlib import Path
import re
import shutil
import tempfile
from types import SimpleNamespace
import unittest

from forge.agents import instructions
from forge.engine import Engine, Store
from forge.service import backup, briefs, settings
from forge.service.__main__ import other_form, sqlite_problem
from tests.service.world import AGENTS, REPO, write_settings


class Settings(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = write_settings(self.root / 'forge')
        self.db = Store()
        self.addCleanup(self.db.db.close)

    def furnish(self):
        settings.furnish(self.db, settings.read(self.path), 16000, 8)

    def test_all_is_off_and_repeating_changes_nothing(self):
        self.furnish()
        self.assertEqual([tuple(r) for r in self.db.all('SELECT name, state, tip FROM project')], [(REPO, 'off', '')])
        self.assertEqual(self.db.setting('mode'), 'stopped')
        dump = list(self.db.db.iterdump())
        self.furnish()
        self.assertEqual(dump, list(self.db.db.iterdump()))
        self.assertEqual(Engine(self.db).step(1000), [])

    def test_what_the_person_switched_stays_and_who_left_gets_no_work(self):
        self.furnish()
        Engine(self.db).report(1, {'kind': 'tip', 'project': REPO, 'tip': 'a' * 40, 'version': 1})
        Engine(self.db).report(1, {'kind': 'switch', 'project': REPO, 'state': 'on'})
        (self.root / 'forge/agents/bolt.toml').unlink()
        self.furnish()
        self.assertEqual(self.db.value('SELECT state FROM project'), 'on')
        self.assertEqual(self.db.value("SELECT active FROM agent WHERE name = 'bolt'"), 0)
        self.assertIsNone(self.db.value("SELECT 1 FROM allowed l JOIN agent a ON a.id = l.agent WHERE a.name = 'bolt'"))
        self.path.write_text(self.path.read_text().split('[projects')[0])
        self.furnish()
        self.assertEqual(self.db.value('SELECT state FROM project'), 'off')

    def test_how_long_a_question_waits(self):
        self.furnish()
        self.assertEqual(self.db.setting('advice_minutes'), 60)
        self.path.write_text(self.path.read_text() + '[questions]\nadvice_after_minutes = 90\n')
        self.furnish()
        self.assertEqual(self.db.setting('advice_minutes'), 90)

    def test_what_is_wrong_is_refused(self):
        good = self.path.read_text()
        for text in (good + 'colour = "red"\n', good.replace('people = ["Owner"]\n', ''), good.replace('test = "sh test.sh"\n', ''), good.replace('memory = 1\n', 'memory = "1"\n'), good + 'ship = "script"\n',
                     good + 'ship = "script"\nrelease = "deploy.sh"\nlive = "live.sh"\n', good + 'lock = "../x"\npackages = "x"\ninstall = "x"\n', good + 'lock = "x"\n', good + 'agents = ["nobody"]\n',
                     good.replace(REPO, 'thing'), good.replace('root = "/', 'root = "'), good + '[github]\napp = 1\n', good + '[screens]\naddress = "forge.example.net"\n', good + '[questions]\nadvice_after_minutes = 5\n', good + '='):
            self.path.write_text(text)
            with self.assertRaises(settings.Refused, msg=text[-80:]):
                settings.read(self.path)

    def test_the_example_can_be_read(self):
        folder, here = self.root / 'example', Path(settings.__file__).parents[2]
        shutil.copytree(here / 'forge/agents/examples', folder / 'agents')
        text = (here / 'install/forge.toml').read_text()
        for full in (text, re.sub(r'(?m)^# (?=\[|\w+ = )', '', text)):
            (folder / 'forge.toml').write_text(full)
            s = settings.read(folder / 'forge.toml')
            settings.furnish(self.db, s, 32000, 8)
        self.assertEqual(list(s.projects), ['owner/name'])
        self.assertEqual(self.db.value("SELECT count(*) FROM agent WHERE role = 'manager'"), 1)

    def test_an_iphone_inspector_only_where_there_is_a_mac_build(self):
        (self.path.parent / 'agents').mkdir(exist_ok=True)
        (self.path.parent / 'agents/pixel.toml').write_text('name = "pixel"\nkind = "inspector"\nlooks_at = "simulator"\nmodel = "codex"\n')
        text = self.path.read_text()
        for mac in ('', 'mac = 3\n'):
            self.path.write_text(re.sub(r'(?m)^(people = .*)$', lambda m: m[1] + '\n' + mac, text))
            settings.furnish(self.db, settings.read(self.path), 32000, 8)
            for p in self.db.all('SELECT * FROM project'):
                self.assertEqual('simulator' in json.loads(p['checks_when']), bool(mac))
            self.assertEqual(bool(self.db.value("SELECT 1 FROM allowed l JOIN agent a ON a.id = l.agent WHERE a.name = 'pixel'")), bool(mac))
        old = self.path.parent / 'agents/pixel.toml'
        old.write_text(old.read_text() + 'needs = ["iphone"]\n')                                  # from before there was a phone
        settings.furnish(self.db, settings.read(self.path), 32000, 8)
        self.assertFalse(self.db.value("SELECT 1 FROM allowed l JOIN agent a ON a.id = l.agent WHERE a.name = 'pixel'") or 'simulator' in self.db.value('SELECT checks_when FROM project'))
        self.path.write_text(re.sub(r'(?m)^(people = .*)$', r'\1\nchecks = ["simulator"]', text))
        with self.assertRaisesRegex(settings.Refused, 'needs mac'):
            settings.read(self.path)

    def test_a_builder_with_the_mac_stays_on_linux_and_has_a_place_of_its_own(self):
        read = settings.read(self.path)
        name = next(n for n, a in read.crew.items() if a.kind == 'builder')
        read.crew[name] = replace(read.crew[name], needs=('xcode',))
        repo, p = next(iter(read.projects.items()))
        settings.furnish(self.db, read, 32000, 8)
        self.assertFalse(self.db.value('SELECT 1 FROM agent WHERE name = ? AND active', name))      # without a workshop it is set aside: that is how it is switched off
        read.projects[repo] = replace(p, mac=3, workshop=9)
        for _ in range(2):
            settings.furnish(self.db, read, 32000, 8)
            a = self.db.row('SELECT a.*, m.name AS place, m.offers FROM agent a JOIN machine m ON m.id = a.machine WHERE a.name = ?', name)
            self.assertEqual((a['place'], json.loads(a['needs']), json.loads(a['can']), json.loads(a['offers'])['workshop']), (read.machine, ['workshop'], ['xcode'], 1))

    def test_a_file_of_a_builder_that_needs_xcode(self):
        """From the file to who may work where, what it is told, and what the engine answers it."""
        crew, text = self.path.parent / 'agents', self.path.read_text()
        crew.mkdir(exist_ok=True)
        shutil.copy(Path(settings.__file__).parents[1] / 'agents/examples/ember.toml', crew)
        (crew / 'plain.toml').write_text('name = "plain"\nkind = "builder"\nmodel = "claude"\nneeds = ["xcode"]\n')
        with_mac = re.sub(r'(?m)^(people = .*)$', r'\1\nmac = 3\nworkshop = 9', text, count=1)
        may = lambda: {r[0] for r in self.db.all("SELECT a.name FROM allowed l JOIN agent a ON a.id = l.agent") if r[0] in ('ember', 'plain')}
        for now, who in ((text, set()), (with_mac, {'ember', 'plain'}), (text, set())):                   # on, and off again
            self.path.write_text(now)
            read = settings.read(self.path)
            settings.furnish(self.db, read, 32000, 8)
            self.assertEqual((may(), 'xcode' in read.crew['plain'].needs), (who, True))
        self.path.write_text(with_mac)
        read = settings.read(self.path)
        settings.furnish(self.db, read, 32000, 8)
        needs = {r['name']: json.loads(r['needs']) for r in self.db.all("SELECT name, needs FROM agent WHERE name IN ('ember', 'plain')")}
        self.assertEqual({k: 'workshop' in v and 'xcode' not in v for k, v in needs.items()}, {'ember': True, 'plain': True})
        told = instructions.ON_A_MAC
        self.assertTrue('`waits`' in told and 'no failure' in told and 'go on here' in told)
        repo = next(iter(read.projects))
        ask = lambda what='new': Engine(self.db).workshop(repo, what)
        self.assertIn('does not build', ask())                 # nothing is switched on yet
        self.db.set('mode', 'running'), self.db.write("UPDATE project SET state = 'on'")
        self.assertEqual((ask(), ask('open')), (None, None))
        (crew / 'plain.toml').write_text('name = "plain"\nkind = "inspector"\nlooks_at = "code"\nmodel = "claude"\nneeds = ["xcode"]\n')
        with self.assertRaises(settings.Refused):
            settings.read(self.path)

    def test_a_copy_comes_back_without_any_sign_in(self):
        s = settings.read(self.path)
        s.root.mkdir()
        db = Store(str(s.root / 'engine.sqlite'))
        self.addCleanup(db.db.close)
        settings.furnish(db, s, 16000, 8)
        db.set('mode', 'running')
        session = s.root / 'runner/sessions/abc/kept'
        session.mkdir(parents=True), (session / 'changes').write_text('work'), (session.parent / 'secrets').write_text('invented')
        (s.root / 'logins').mkdir(), (s.root / 'logins/login.json').write_text('invented')
        copy = backup.make(s, self.path, self.root / 'copies')
        self.assertNotIn('invented', ''.join(p.read_text(errors='replace') for p in copy.rglob('*') if p.is_file()))
        db.set('mode', 'changed'), db.db.close()
        backup.back(s, copy)
        again = Store(str(s.root / 'engine.sqlite'))
        self.addCleanup(again.db.close)
        self.assertEqual((again.setting('mode'), (session / 'changes').read_text(), (s.root / 'logins/login.json').read_text()), ('stopped', 'work', 'invented'))
        self.assertEqual(other_form(s.root), [])
        again.db.execute('CREATE TABLE another (id INTEGER)')
        self.assertEqual(len(other_form(s.root)), 1)

    def test_only_a_repaired_sqlite(self):
        for version, package, good in (((3, 51, 3), '', True), ((3, 45, 1), '3.45.1-1ubuntu2.8', False), ((3, 45, 1), '3.45.1-1ubuntu2.13', True), ((3, 45, 1), '3.45.1-1ubuntu2.15', True),
                                       ((3, 45, 1), '3.45.1-1', False), ((3, 50, 4), '', False), ((3, 50, 7), '', True), ((3, 44, 6), '', True), ((3, 46, 0), '', False)):
            self.assertEqual(sqlite_problem(version, package) is None, good, (version, package))


class Told(unittest.TestCase):
    def test_one_rule_for_what_blocks_and_the_standards_reach_everyone(self):
        strict, app = 'No text is smaller than 13 points.', SimpleNamespace(mac=3, standard='')
        told = lambda task, about='', needs=(), project=app: briefs.told({'task': task, 'about': about, 'tip': 'a' * 40}, SimpleNamespace(needs=needs, extra=''), project)
        roles = [('manage', '', ()), ('build', '', ()), ('build', '', ('xcode',)), *(('check', about, ()) for about in briefs.LOOKS)]
        for role in roles:
            with self.subTest(role):
                self.assertEqual(told(*role).count(instructions.BLOCKING), int(role[0] != 'build'))
                self.assertEqual(told(*role).count(instructions.DESIGN), int(role[0] == 'manage' or role[1] == 'simulator' or role[2] == ('xcode',)))
                self.assertEqual((strict in told(*role), told(*role, SimpleNamespace(mac=0, standard=strict)).count(strict)), (False, 1))
        for about in briefs.LOOKS:             # who uses the phone is not told that a missing phone does not matter
            self.assertEqual('no reason to answer `blocked`' in told('check', about), about != 'simulator')
        self.assertNotIn(instructions.DESIGN, told('manage', project=SimpleNamespace(mac=0, standard='')))

    def test_every_example_answer_is_what_the_engine_reads(self):
        folder = Path(settings.__file__).parents[1] / 'agents/examples/answers'
        for task, kind in briefs.KIND.items():
            answer = json.loads((folder / f'{kind}.json').read_text())
            self.assertEqual(briefs.form({'task': task}, answer), answer['result'])
            with self.assertRaises(ValueError):
                briefs.form({'task': task}, {**answer, 'result': {}})


if __name__ == '__main__':
    unittest.main()
