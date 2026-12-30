"""Power, from the numbers on the Mac to what the engine does with them."""
from contextlib import redirect_stdout
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
import http.client
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from forge.engine import Store
from forge.engine.engine import DAY
from forge.mac import power as door
from forge.mac import reader
from forge.mac.phones import Mac
from forge.machines import power
from forge.service.__main__ import Command
from forge.service.service import Power
from forge.service.settings import Refused, furnish, read
from forge.web.picture import take
from simulation.world import H, World
from tests.test_phone import load

SAID = {'battery': .5, 'charger_w': 15, 'used_w': 40.5, 'speed': 1.0, 'theirs': 0}
KEY = 'k' * 64


class Reading(unittest.TestCase):
    def test_what_the_programs_of_the_mac_say(self):
        on = "Now drawing from 'AC Power'\n -InternalBattery-0 (id=36110435)\t19%; charging; (no estimate) present: true\n"
        off = "Now drawing from 'Battery Power'\n -InternalBattery-0 (id=36110435)\t100%; discharging; 4:02 remaining present: true\n"
        self.assertEqual([reader.battery(x) for x in (on, off, "Now drawing from 'AC Power'\n")], [.19, 1, None])
        self.assertEqual([reader.charger(*x) for x in ((' Wattage = 30W\n Current = 1500mA\n', on), ('No adapter attached.\n', off), ('', on))], [30, 0, None])
        self.assertEqual(reader.used('"PowerTelemetryData" = {"SystemLoad"=40210,"BatteryPower"=18446744073709526406,"SystemPowerIn"=15000}'), 40.2)
        self.assertIsNone(reader.used(''))
        self.assertIsNone(reader.used('"SystemLoad"=18446744073709526406'))

    def test_only_the_builds_of_others_count(self):
        rows = '  501 /Applications/Xcode.app/Contents/Developer/usr/bin/xcodebuild\n  502 /usr/bin/xcodebuild\n  501 launchd_sim\n  501 /bin/zsh\n  501 my xcodebuild notes\n\n'
        self.assertEqual(reader.theirs(rows, 502), 2)

    def test_free_memory(self):
        self.assertEqual([reader.free(x) for x in ('68719476736\n50\n', '17179869184\n7\n', '68719476736\n', '', 'x\n50\n')], [32, 1.1, None, None, None])

    def test_the_best_time_is_normal(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / 'fastest'
            self.assertEqual([reader.speed(t, file) for t in (.02, .01, .1, .01)], [1, 1, .1, 1])
            file.write_text('broken')
            self.assertEqual(reader.speed(.02, file), 1)
        self.assertGreater(reader.calculate(), 0)


class Waiting(unittest.TestCase):
    """The step "Wait for others" of a project's Mac build."""

    def wait(self, *others, short=False, alone=''):
        """-> how often it looked again while these others were there, one list for each look, and what it said."""
        step, looks = load('others', Path(__file__).parents[1] / 'forge/mac/driver'), list(others)
        with tempfile.TemporaryDirectory() as folder, redirect_stdout(StringIO()) as said:
            note, clock = Path(folder) / 'forge-alone', [0]
            note.write_text(alone + '\n')
            sleep = lambda seconds: (clock.__setitem__(0, clock[0] + seconds), looks.pop(0) if len(looks) > 1 else None)
            with patch.object(step, 'programs', lambda: looks[0]), patch.object(step, 'short', lambda _: short), patch.object(step, 'time', SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep)), \
                    patch.dict('os.environ', {'RUNNER_WORKSPACE': folder, 'FORGE_HEAD': 'c1'}):
                step.main()
            return clock[0], said.getvalue(), note.exists()

    def test_only_when_something_is_short_or_the_commit_must_be_alone(self):
        me, other = [(os.getuid(), 'launchd_sim')], [(os.getuid() + 1, 'launchd_sim')]
        self.assertEqual(self.wait(me, short=True)[0], 0)
        self.assertEqual(self.wait(other)[:2], (0, 'Waited 0 minutes for others. Somebody else builds an app too, and there is room for both.\n'))
        self.assertEqual(self.wait(other, other, me, short=True)[0], 30)
        self.assertEqual(self.wait(other, other, me, alone='c1')[::2], (30, False))         # it failed beside them; that is over now
        self.assertEqual(self.wait(other, alone='c2')[::2], (0, True))                      # another commit did
        waited, said, kept = self.wait(other, short=True, alone='c1')
        self.assertTrue(15 * 60 < waited <= 16 * 60)
        self.assertIn('goes on beside', said)
        self.assertTrue(kept)

    def test_what_is_short(self):
        with tempfile.TemporaryDirectory() as folder:
            step, says = load('others', Path(__file__).parents[1] / 'forge/mac/driver'), {}
            with patch.object(step.reader, 'run', lambda *command: says[command[0]]):
                for percent, battery, short in ((50, 90, False), (37, 90, True), (50, 30, True), ('', 90, True)):
                    says.update(sysctl=f'68719476736\n{percent}\n', pmset=f' -InternalBattery-0\t{battery}%; charging')
                    self.assertEqual(step.short(folder), short, (percent, battery))
                says.update(sysctl='68719476736\n50\n')
                (Path(folder) / 'forge-fastest').write_text('0.0000001')
                self.assertTrue(step.short(folder))                 # the processors are held back


class TheDoor(unittest.TestCase):
    def setUp(self):
        self.got = []
        self.server = Mac((KEY, self.got.append), 0, door.FromReader)
        threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .05}, daemon=True).start()
        self.addCleanup(self.server.server_close), self.addCleanup(self.server.shutdown)

    def post(self, said, key=KEY, path='/power', **more):
        line = http.client.HTTPConnection('127.0.0.1', self.server.server_address[1], timeout=10)
        line.request('POST', path, said if isinstance(said, str) else json.dumps(said), {'Authorization': f'Bearer {key}', **more})
        answer = line.getresponse()
        body = answer.read()
        line.close()
        self.assertEqual(body, b'')                    # whatever happens, nothing goes back
        return answer.status

    def test_only_these_numbers_come_in(self):
        good = [SAID, {**SAID, 'battery': None, 'charger_w': None, 'used_w': None, 'speed': None}, {**SAID, 'charger_w': 0, 'battery': 1}]
        self.assertEqual([self.post(x) for x in good], [204] * 3)
        self.assertEqual(self.got, [{'free_gb': None, **x} for x in good])       # an older reader does not say it
        self.assertEqual(self.post({**SAID, 'free_gb': 31.5}), 204)
        self.assertEqual(self.got.pop()['free_gb'], 31.5)
        for bad in ({**SAID, 'more': 1}, {k: v for k, v in SAID.items() if k != 'speed'}, *({**SAID, k: v} for k, v in (
                ('battery', 1.1), ('battery', '0.5'), ('battery', True), ('battery', [1]), ('charger_w', -1), ('used_w', 5000), ('speed', 11), ('theirs', None), ('theirs', 1.5), ('free_gb', -1), ('free_gb', '32'))),
                [1], '', '{', '[' * 900, '{"battery": NaN, "charger_w": 1, "used_w": 1, "speed": 1, "theirs": 0}', '{"battery": 1e999, "charger_w": 1, "used_w": 1, "speed": 1, "theirs": 0}', {**SAID, 'x': 'y' * 2000}):
            self.assertEqual(self.post(bad), 400, bad)
        self.assertEqual(len(self.got), 3)

    def test_only_with_the_key(self):
        self.assertEqual([self.post(SAID, 'x' * 64), self.post(SAID, ''), self.post(SAID, Origin='http://a.example'), self.post(SAID, Host='a.example'), self.post(SAID, path='/hello')], [403, 403, 403, 403, 404])
        self.assertEqual(self.got, [])

    def test_the_reader_gets_through(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / 'key').write_text(KEY + '\n')
            before, reader.run = reader.run, lambda *command: "Now drawing from 'AC Power'\n -InternalBattery-0\t42%; charging" if command[-1] == 'batt' else ''
            self.addCleanup(setattr, reader, 'run', before)
            reader.main(folder, 'root', self.server.server_address[1])
        self.assertEqual(self.got, [{'battery': .42, 'charger_w': None, 'used_w': None, 'speed': 1, 'theirs': 0, 'free_gb': None}])

    def test_an_older_forge_gets_the_numbers_that_it_knows(self):
        got = []

        class Older(BaseHTTPRequestHandler):
            def do_POST(self):
                said = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                got.append(sorted(said))
                self.send_response(204 if set(said) == set(SAID) else 400)
                self.end_headers()

            def log_message(self, *_):
                pass
        older = HTTPServer(('127.0.0.1', 0), Older)
        threading.Thread(target=older.serve_forever, kwargs={'poll_interval': .05}, daemon=True).start()
        self.addCleanup(older.server_close), self.addCleanup(older.shutdown)
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / 'key').write_text(KEY)
            before, reader.run = reader.run, lambda *command: '68719476736\n50\n' if command == reader.MEMORY else "Now drawing from 'AC Power'\n -InternalBattery-0\t42%; charging"
            self.addCleanup(setattr, reader, 'run', before)
            reader.main(folder, 'root', older.server_address[1])
        self.assertEqual(got, [sorted([*SAID, 'free_gb']), sorted(SAID)])


class Shop(unittest.TestCase):
    """The simulated shop, with a battery that does what the test says."""

    def shop(self, seed=3, said=None):
        w = World(seed)
        w.power = {**SAID, 'charger_w': 60, 'battery': .9, **(said or {})}

        def beat():
            if w.power:
                w.engine.report(w.clock(), {'kind': 'power', 'machines': ['mac'], **w.power})
            w.at(w.now + 2, beat)
        w.at(0, beat)
        return w

    def questions(self, w):
        return [tuple(r) for r in w.db.all("SELECT text, how FROM question WHERE cause LIKE 'power:%' ORDER BY id")]

    def test_nearly_empty_everybody_stops_and_goes_on_later(self):
        w = self.shop()
        for i in range(4):
            w.at(5, w.issue, 'atlas', 60)
        w.at(40, w.power.update, {'battery': .08, 'charger_w': 0})
        w.run(39)
        self.assertGreater(w.db.value('SELECT count(*) FROM session WHERE ended_at IS NULL'), 0)
        w.run(45)
        self.assertEqual(w.db.value('SELECT count(*) FROM session WHERE ended_at IS NULL'), 0)
        self.assertGreater(w.db.value("SELECT count(*) FROM session WHERE ending = 'paused'"), 0)
        self.assertEqual({r[0] for r in w.db.all('SELECT code FROM waiting')}, {'very little power'})
        started = w.db.value('SELECT max(id) FROM session')
        w.run(200)
        self.assertEqual(w.db.value('SELECT max(id) FROM session'), started)
        w.power.update(battery=.6, charger_w=60)
        w.run(3 * DAY / 60)
        self.assertEqual(w.db.value("SELECT count(*) FROM work w JOIN stage g ON g.work = w.id WHERE g.stage = 'shipped'"), 4)
        self.assertGreater(w.db.value("SELECT count(*) FROM session WHERE continues IN (SELECT id FROM session WHERE ending = 'paused')"), 0)
        self.assertEqual(w.bad, [])

    def test_a_machine_that_says_nothing_or_has_no_battery_changes_nothing(self):
        def week(said):
            w = self.shop(5, said)
            if said is None:
                w.power = None
            for i in range(6):
                w.at(i * 30, w.issue, ('atlas', 'pocket', 'letters')[i % 3], 30)
            w.run(2 * 1440)
            return [tuple(r) for r in w.db.all('SELECT agent, task, about, started_at, ended_at, ending FROM session ORDER BY id')]
        self.assertEqual(week(None), week({'battery': None, 'charger_w': 0}))

    def test_a_build_that_failed_while_the_mac_was_held_back_is_built_again(self):
        def shop(speed):
            w = self.shop(said={'speed': speed})
            w.at(200, w.power.update, {'speed': 1.0})
            w.at(5, lambda: w.issue('pocket', 20, fail=0))
            build = w.build

            def slow(p, work, head):
                build(p, work, head)
                if p == 'pocket' and w.power['speed'] < .25:       # nothing is wrong with it
                    w.builds[head][-1]['result'] = 'failed'
            w.build = slow
            w.run(190)
            during = w.db.value("SELECT count(*) FROM effect WHERE kind = 'again' AND state = 'open'"), w.db.value("SELECT count(*) FROM verdict WHERE name = 'mac'")
            w.run(2 * 1440)
            return w, during
        w, during = shop(.1)
        self.assertEqual(during, (1, 0))                   # it is known, and waits for the processors
        self.assertEqual(w.db.value("SELECT count(*) FROM session WHERE task = 'build' AND work = 1"), 1)
        self.assertEqual(w.db.value("SELECT stage FROM stage WHERE work = 1"), 'shipped')
        self.assertEqual(w.db.value("SELECT count(*) FROM verdict WHERE name = 'mac' AND NOT passed"), 0)

    def test_tests_that_failed_while_held_back_say_nothing(self):
        w = self.shop(said={'speed': .1})
        w.flaky = 1
        w.issue('atlas', 20, fail=0)
        w.at(300, w.power.update, {'speed': 1.0}), w.at(300, setattr, w, 'flaky', 0)
        w.run(299)
        away = w.db.value("SELECT count(*) FROM session WHERE about = 'test' AND ending = 'away'")
        self.assertTrue(1 <= away <= 4, away)              # once for each thing to test, and then they wait
        w.run(2 * 1440)
        self.assertEqual(w.db.value("SELECT count(*) FROM trial WHERE result = 'failed'"), 0)
        self.assertEqual(w.db.value("SELECT count(*) FROM work WHERE repairs = 'main'"), 0)
        self.assertEqual(w.db.value('SELECT stage FROM stage WHERE work = 1'), 'shipped')

    def test_an_agent_that_was_too_slow_failed_nothing(self):
        for speed, ending in ((.1, 'away'), (1, 'late')):
            w = self.shop(said={'speed': speed})
            w.run(4)
            s = w.db.row('SELECT * FROM session WHERE ended_at IS NULL')
            w.engine.end(s, 'late')
            self.assertEqual(w.db.value('SELECT ending FROM session WHERE id = ?', s['id']), ending)

    def test_one_message_for_each_charger(self):
        w = self.shop(said={'charger_w': 15, 'battery': .8})

        def drain():
            w.power['battery'] = max(.35, w.power['battery'] - .004)
            w.at(w.now + 2, drain)
        w.at(1, drain)
        w.run(6 * H)
        self.assertEqual(len(self.questions(w)), 1)
        text = self.questions(w)[0][0]
        self.assertRegex(text, r'^The charger gives 15 W and the work needs about 4[01]\. The battery lasts about \d hours\. Please connect a stronger one\.$')
        tile = next(t for t in take(w.db)['mac']['tiles'] if t['name'] == 'Power')
        self.assertIn('Charger: 15 W.', tile['note'])
        w.power.update(charger_w=60, battery=.9)
        w.run(6 * H + 10)
        self.assertEqual([how for _, how in self.questions(w)], ['withdrawn'])
        w.power.update(charger_w=15)
        w.run(9 * H)
        self.assertEqual(len(self.questions(w)), 1)        # the same charger on the same day
        w.power.update(charger_w=0, used_w=20, battery=.9)
        w.run(11 * H)
        self.assertEqual(len(self.questions(w)), 2)
        self.assertTrue(self.questions(w)[1][0].startswith('The computer is not connected to power.'))


class Service(unittest.TestCase):
    def test_from_the_door_to_the_store(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'key').write_text(KEY)
            (root / 'agents').mkdir()
            (root / 'agents/bolt.toml').write_text('name = "bolt"\nkind = "builder"\nmodel = "codex"\n')
            (root / 'forge.toml').write_text(f'root = "{root}"\n[power]\nkey = "{root}/key"\n')
            settings = replace(read(root / 'forge.toml'), readers=0)
            db = Store(str(root / 'engine.sqlite'))
            self.addCleanup(db.db.close)
            furnish(db, settings, 32768, 8)
            part = Power(SimpleNamespace(path=str(root / 'engine.sqlite'), settings=settings, over=threading.Event(), decider=SimpleNamespace(poke=lambda: None)), 'power')
            part.open()
            try:
                part.take(door.check({**SAID, 'free_gb': 31}))
                part.turn()
            finally:
                part.close()
            kept = {r['name']: json.loads(r['power']) for r in db.all('SELECT name, power FROM machine')}
            self.assertEqual((kept['mac']['battery'], kept['mac']['free_gb'], kept['mac']['level'], kept['server']), (.5, 31, 'enough', {'on': 'mac'}))
            furnish(db, settings, 32768, 8)
            self.assertEqual(db.value('SELECT count(*) FROM machine WHERE power IS NOT NULL'), 2)
            db.set('mode', 'running')
            for battery, words in ((.5, 'New work: allowed.'), (.2, 'New work: waits: battery 20%, goes on at 30%.')):
                db.write("UPDATE machine SET power = ? WHERE name = 'mac'", json.dumps(power.follow(None, {'at': db.setting('time'), **SAID, 'battery': battery})))
                with redirect_stdout(StringIO()) as said:
                    Command(root / 'forge.toml').status(None)
                self.assertIn(words, said.getvalue())
            furnish(db, replace(settings, power=None), 32768, 8)        # nobody listens any more
            self.assertEqual(db.value('SELECT count(*) FROM machine WHERE power IS NOT NULL'), 0)

    def test_the_key_is_a_full_path(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / 'forge.toml'
            (Path(folder) / 'agents').mkdir()
            for text in ('[power]\nport = 8793\n', '[power]\nkey = "power.key"\n'):
                file.write_text(f'root = "{folder}"\n{text}')
                with self.assertRaisesRegex(Refused, 'full path'):
                    read(file)


class Machines(unittest.TestCase):
    def test_a_machine_that_runs_on_another_has_its_power(self):
        from forge.machines import allocate
        fact = {'fixed_mb': 0, 'size_mb': 20480, 'inside': None, 'up': True, 'processors': 8, 'disk': 0, 'offers': {}}
        state = power.follow(None, {'at': 0, **SAID, 'battery': .15})
        machines = [{**fact, 'name': 'mac', 'power': power.view(state, 0)}, {**fact, 'name': 'server', 'on': 'mac'}]
        got = allocate.decide(0, machines, [], [], [{'id': 1, 'writes': False, 'no_room_since': None, 'options': [{'agent': 'a', 'memory_mb': 1024, 'needs': [], 'model': None, 'machine': 'server'}]}])
        self.assertEqual((got[0]['code'], got[0]['about']), ('very little power', {'machine': 'mac'}))
        self.assertEqual(allocate.capacity(machines[0], machines), 20480)      # its memory is counted apart


if __name__ == '__main__':
    unittest.main()
