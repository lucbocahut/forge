"""The screens' server: what the picture says, what the person may ask, and how a page stays in touch."""
from http.client import HTTPConnection
from pathlib import Path
import json
import re
import tempfile
import threading
import unittest

from forge.engine import Store
from forge.service.backup import copy
from forge.web.door import Door
from forge.machines.allocate import CODES
from forge.web.picture import Picture, shown, take
from forge.web.server import FILES, PAGE, Live, Server, fact
from forge.web.simulate import OPENS, Shop, Simulation, essence
from simulation.world import World


class Pictures(unittest.TestCase):
    def test_everybody_has_a_name(self):
        self.assertEqual([shown(*x) for x in (('bolt',), ('tests 2',), ('Mac builds',), ('Manager of someone/atlas', 2), ('Manager of someone/atlas', 99))], ['Bolt', 'Tock', 'Mac builds', 'Otis', 'The manager'])

    @classmethod
    def setUpClass(cls):
        cls.shop = Shop(7)
        cls.shop.run(OPENS)
        cls.now = take(cls.shop.db)

    def test_one_picture_holds_together(self):
        p = self.now
        jobs, agents = {j['id']: j for j in p['jobs']}, {a['id']: a for a in p['agents']}
        self.assertEqual(len(jobs), len(p['jobs']))
        for j in p['jobs']:
            self.assertTrue(j['line'] and j['title'] and j['steps'], j)
            self.assertEqual(sum(s['state'] in ('Now', 'You', 'Stopped') for s in j['steps']), 1, j)
            for a in j['on']:
                self.assertEqual(agents[a]['job'], j['id'])
        for a in p['agents']:
            self.assertTrue(set(a['queue']) <= set(jobs))
        self.assertEqual(p['mac']['used'], sum(a['memory'] for a in p['agents'] if a['booked']))
        self.assertGreater(len(p['shipped']), 0)

    def test_yellow_means_only_that_the_person_is_needed(self):
        asked = {q['job'] for q in self.now['questions']}
        self.assertTrue(asked)
        for j in self.now['jobs']:
            self.assertEqual(bool(j['ask']), j['id'] in asked, j)
            self.assertFalse(j['ask'] and j['working'], j)

    def test_looking_changes_nothing(self):
        before = '\n'.join(self.shop.db.db.iterdump())
        take(self.shop.db)
        self.assertEqual(before, '\n'.join(self.shop.db.db.iterdump()))

    def test_an_agent_that_left_the_crew_while_at_work(self):
        db = self.shop.db
        s = db.row('SELECT agent, work FROM session WHERE ended_at IS NULL AND work IS NOT NULL')
        db.write('UPDATE agent SET active = 0 WHERE id = ?', s['agent'])
        self.addCleanup(db.write, 'UPDATE agent SET active = 1 WHERE id = ?', s['agent'])
        p = take(db)
        job = next(j for j in p['jobs'] if j['id'] == f'w{s["work"]}')
        self.assertTrue(job['line'], job)
        self.assertEqual(job['on'], [])

    def test_reasons_for_waiting_are_plain_words(self):
        view = object.__new__(Picture)
        view.agents, view.machines, view.shift = {7: {'name': 'Cleo'}}, {1: {'name': 'mac', 'xcode': True, 'inside': None}, 2: {'name': 'linux', 'xcode': False, 'inside': 1}}, 0
        view.sure = {'codex': 1, 'claude': 0}
        said = set()
        for code, about, until, words in (
                ('in use', {'thing': 'xcode', 'machine': 'mac'}, None, 'Waits for Xcode'), ('in use', {'thing': 'browser', 'machine': 'linux'}, None, 'Waits for a browser'), ('in use', {'thing': 'workshop'}, None, 'Waits for the Mac'),
                ('no room', {'agent': 7, 'machine': 'linux'}, None, 'Waits for memory'), ('room kept', {'machine': 'linux'}, None, 'Waits for memory'), ('at work', {'agent': 7}, None, ''),
                ('machine off', {'machine': 'mac'}, None, 'Waits: the Mac is off'), ('signed out', {'model': 'claude'}, None, 'Waits: Claude needs you to sign in'),
                ('used up', {'model': 'claude'}, 60, 'Waits: Claude is used up'), ('used up', {'model': 'codex'}, 60, f'Waits: Codex is used up until {view.at(60)}'),
                ('disk full', {'machine': 'linux'}, None, 'Waits: the disk of the Linux part of the Mac is full'), ('too large', {'agent': 7, 'machine': 'linux'}, None, 'Waits: Cleo needs more memory than the Linux part of the Mac has'),
                ('not connected', {'model': 'codex'}, None, 'Waits: Codex is not connected'), ('not offered', {'agent': 7}, None, 'Waits: no machine has what Cleo needs'), ('nobody', {}, None, 'Waits: nobody can do this'),
                ('little power', {'machine': 'mac'}, None, 'Waits: the Mac has little power, so big jobs run one at a time'), ('very little power', {'machine': 'mac'}, None, 'Waits: the battery of the Mac is nearly empty'),
                ('their build', {'machine': 'mac'}, 60, 'Waits: somebody else builds an app on the Mac'),
                ('day used up', {}, None, 'Waits: the minutes of this day are used up; the rest is kept for repairs')):
            view.why = {1: {'code': code, 'data': json.dumps(about), 'until': until}}
            said.add(code)
            self.assertEqual(view.waits({'id': 1}), words)
        self.assertEqual(said, {*CODES, 'day used up'})             # a new reason needs words too
        view.why = {}
        self.assertEqual(view.waits({'id': 1}), '')


class People(unittest.TestCase):
    def test_only_known_orders_reach_the_engine(self):
        self.assertEqual(fact({'do': 'answer', 'question': 3, 'choice': 0}), {'kind': 'answer', 'question': 3, 'choice': 0})
        self.assertEqual(fact({'do': 'answer', 'question': 3, 'text': ' Half a day '}), {'kind': 'answer', 'question': 3, 'text': 'Half a day'})
        self.assertEqual(fact({'do': 'switch', 'on': False}), {'kind': 'switch', 'state': 'stopped'})
        self.assertEqual(fact({'do': 'switch', 'project': 'atlas', 'on': True}), {'kind': 'switch', 'project': 'atlas', 'state': 'on'})
        self.assertEqual(fact({'do': 'give', 'work': 4, 'agent': 'Dash'}), {'kind': 'give', 'work': 4, 'agent': 'Dash'})
        self.assertEqual(fact({'do': 'stop', 'work': 4}), {'kind': 'stop', 'work': 4})
        for wrong in ({'do': 'stop', 'work': 'all'}, {'do': 'done', 'fence': 's1'}, {'do': 'answer', 'question': '3', 'choice': 0}, {'do': 'answer', 'question': 3, 'choice': True}, {'do': 'answer', 'question': 3, 'text': ' '},
                      {'do': 'answer', 'question': 3, 'text': 'x' * 5000}, {'do': 'switch', 'on': 'no'}, {'do': 'give', 'work': 1}):
            with self.assertRaises((ValueError, KeyError)):
                fact(wrong)

    def test_what_was_decided_without_the_person(self):
        """The page says when, shows each decision once, and takes it back."""
        w = World(3)
        w.person = False
        w.at(9 * 60, lambda: w.issue('atlas', 30, impossible=True, splits=99))
        while not w.db.value("SELECT 1 FROM question WHERE kind = 'stuck'"):
            w.run(w.now + 5)
        q = w.db.row("SELECT * FROM question WHERE kind = 'stuck'")
        p = take(w.db)
        said = next(x['quiet'] for x in p['questions'] if x['id'] == q['id'])
        self.assertRegex(said, r'^(Tomorrow at|At) \d\d:\d\d the manager makes it smaller\.$')
        self.assertEqual(p['settled'], [])
        w.run(w.now + 75)
        for tries in range(2):
            p = take(w.db)
            self.assertEqual([(s['id'], s['did'], [b['text'] for b in s['back']]) for s in p['settled']], [(q['id'], 'Make it smaller', ['Drop it'])])
            self.assertFalse([x for x in p['log'] if x['did'].startswith('no answer')])
        order = fact({'do': 'answer', 'question': q['id'], 'choice': p['settled'][0]['back'][0]['choice']})
        self.assertEqual(w.engine.report(w.clock(), order), 'taken')
        self.assertEqual(take(w.db)['settled'], [])
        self.assertTrue([x for x in take(w.db)['log'] if x['who'] == 'You' and x['did'].startswith('took it back')])
        self.assertFalse(w.db.all('SELECT 1 FROM work WHERE dropped IS NULL AND merged IS NULL'))

    def test_answers_and_orders_change_the_shop_at_once(self):
        shop = Shop(7)
        shop.run(OPENS)
        first, second = take(shop.db)['questions'][:2]
        self.assertEqual(shop.tell_now(fact({'do': 'answer', 'question': first['id'], 'choice': first['advice']})), 'taken')
        self.assertEqual(shop.tell_now(fact({'do': 'answer', 'question': second['id'], 'text': 'Keep them for a month'})), 'taken')
        p = take(shop.db)
        self.assertEqual([q for q in p['questions'] if q['id'] in (first['id'], second['id'])], [])
        self.assertEqual(shop.tell_now(fact({'do': 'answer', 'question': first['id'], 'choice': 0})), 'known')
        for on, word in ((False, 'stopped'), (True, 'on')):
            shop.tell_now(fact({'do': 'switch', 'project': 'atlas', 'on': on}))
            self.assertEqual(next(x['state'] for x in take(shop.db)['projects'] if x['send'] == 'atlas'), word)
        shop.tell_now(fact({'do': 'switch', 'on': False}))
        self.assertFalse(take(shop.db)['running'])

    def test_a_resting_builder_gets_the_job_the_person_gives(self):
        shop = Shop(7)
        for t in range(480, 1440, 5):
            shop.run(t)
            free = [a for a in take(shop.db)['agents'] if a['gives']]
            if free:
                break
        name, job = free[0]['send'], free[0]['gives'][0]
        self.assertFalse(free[0]['busy'])
        self.assertFalse(set(free[0]['gives']) & set(free[0]['queue']))         # what it gets anyway is no choice
        self.assertEqual(shop.tell_now(fact({'do': 'give', 'work': int(job[1:]), 'agent': name})), 'taken')
        self.assertEqual(tuple(shop.db.row('SELECT a.name, w.wish_by FROM work w JOIN agent a ON a.id = w.wish WHERE w.id = ?', int(job[1:]))), (name, 'person'))
        self.assertEqual(shop.tell_now(fact({'do': 'give', 'work': 9999, 'agent': name})), 'gone')

    def test_one_job_stops_and_its_issue_stays_open(self):
        shop = Shop(7)
        shop.run(OPENS)
        job = next(j for j in take(shop.db)['jobs'] if j['stops'] and j['on'])
        self.assertEqual(shop.tell_now(fact({'do': 'stop', 'work': int(job['id'][1:])})), 'taken')
        p = take(shop.db)
        self.assertNotIn(job['id'], [j['id'] for j in p['jobs']])
        self.assertFalse([a for a in p['agents'] if a['job'] == job['id']])
        self.assertTrue(shop.db.value('SELECT min(i.open) FROM work_issue x JOIN issue i ON i.project = x.project AND i.number = x.number WHERE x.work = ?', int(job['id'][1:])))
        self.assertEqual(shop.tell_now(fact({'do': 'stop', 'work': int(job['id'][1:])})), 'gone')

    def test_of_a_model_only_what_is_known_is_told(self):
        shop = Shop(7)
        shop.run(OPENS)
        t = shop.db.setting('time')
        def tile(**now):
            shop.db.write('UPDATE model SET state = ?, until = ?, sure = ?, used = ? WHERE name = ?', *({'state': 'ok', 'until': None, 'sure': 0, 'used': None, **now}[k] for k in ('state', 'until', 'sure', 'used')), 'codex')
            return next(x for x in take(shop.db)['mac']['tiles'] if x['name'] == 'Codex')
        self.assertIn('Limit used: not known.', tile()['note'])
        self.assertIsNone(tile()['full'])
        self.assertIn('Limit used: 35%.', tile(used=.35)['note'])
        self.assertRegex(tile(state='limit', until=t + 600, sure=1)['note'], r'^It works again at \d\d:\d\d\.$')
        self.assertIn('not known', tile(state='limit', until=t + 600)['note'])
        self.assertIsNone(tile(state='limit', until=t - 1, used=1)['full'])          # the limit began anew: the old number is no longer true
        self.assertEqual(tile(state='signed out')['state'], 'Signed out')

    def test_a_whole_day_with_every_screen(self):
        """Look every ten minutes, answer some questions late and others never: the picture always holds."""
        shop, lines = Shop(3), set()
        for t in range(480, 1800, 10):
            shop.run(t)
            p = take(shop.db)
            lines |= {j['line'] for j in p['jobs']}
            json.dumps(p)
            if t % 120 == 0 and p['questions']:
                q = p['questions'][0]
                shop.tell_now({'kind': 'answer', 'question': q['id'], 'choice': q['advice'] or 0})
        self.assertEqual(shop.bad, [])
        self.assertFalse([x for x in lines if not x or 'None' in x])


class Wire(unittest.TestCase):
    def setUp(self):
        self.start(Simulation(7, opens=500, playing=False))

    def start(self, host):
        self.host, self.server = host, Server(host)
        host.start()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.stop, self.server, host)

    @staticmethod
    def stop(server, host):
        host.stop()
        server.shutdown()
        server.server_close()
        host.join(10)

    def ask(self, method, path, body=None, **headers):
        c = HTTPConnection('127.0.0.1', self.server.server_port, timeout=30)
        self.addCleanup(c.close)
        c.request(method, path, body, headers)
        return c.getresponse()

    def act(self, ask, **more):
        return self.ask('POST', '/act', json.dumps(ask), **{'Content-Type': 'application/json', 'Origin': f'http://127.0.0.1:{self.server.server_port}', **more})

    def picture(self, stream):
        while True:
            line = stream.readline()
            if line.startswith(b'data: '):
                return json.loads(line[6:])

    def test_a_page_opened_halfway_gets_everything_and_then_what_changes(self):
        one, two = self.ask('GET', '/events'), self.ask('GET', '/events')
        first = self.picture(one)
        self.assertEqual(first, self.picture(two))
        self.assertEqual(json.load(self.act({'do': 'step'})), {'result': 'taken'})
        then = self.picture(one)
        self.assertNotEqual(essence(first), essence(then))
        self.assertEqual(then, self.picture(two))
        self.assertEqual(self.picture(self.ask('GET', '/events')), then)      # a third page, or the same one after a lost connection

    def test_a_restart_is_visible(self):
        first = self.picture(self.ask('GET', '/events'))
        self.start(Simulation(7, opens=500, playing=False))
        self.assertNotEqual(first['run'], self.picture(self.ask('GET', '/events'))['run'])

    def test_play_moves_the_clock_and_pause_holds_it(self):
        stream = self.ask('GET', '/events')
        first = self.picture(stream)
        self.act({'do': 'play', 'on': True})
        self.act({'do': 'speed'})
        while self.picture(stream)['time'] == first['time']:
            pass
        self.act({'do': 'play', 'on': False})
        now = self.picture(self.ask('GET', '/events'))
        self.assertEqual(now['sim'], {'playing': False, 'speed': 4})
        self.host.tick()
        self.assertEqual(now, self.picture(self.ask('GET', '/events')))

    def test_hiding_only_changes_what_is_seen_on_every_device(self):
        one, two = self.ask('GET', '/events'), self.ask('GET', '/events')
        first = self.picture(one)
        self.picture(two)
        name = first['projects'][0]['send']
        self.assertEqual(json.load(self.act({'do': 'hide', 'project': name, 'on': True})), {'result': 'taken'})
        then = self.picture(two)
        self.assertEqual([p['hidden'] for p in then['projects']], [True, False, False])
        for p in then['projects']:
            p['hidden'] = False
        self.assertEqual(first, then)                    # the work, the agents and the questions are the same
        self.act({'do': 'hide', 'project': name, 'on': False})
        self.assertFalse(any(p['hidden'] for p in self.picture(self.ask('GET', '/events'))['projects']))
        self.assertEqual(json.load(self.act({'do': 'hide', 'project': 'nothing', 'on': True})), {'result': 'gone'})
        self.assertEqual(self.act({'do': 'hide', 'project': name, 'on': 'yes'}).status, 400)

    def test_only_its_own_page_may_ask(self):
        self.assertEqual(self.ask('GET', '/', Host='evil.example').status, 403)
        self.assertEqual(self.act({'do': 'step'}, Origin='https://evil.example').status, 403)
        self.assertEqual(self.act({'do': 'step'}, **{'Content-Type': 'text/plain'}).status, 403)
        self.assertEqual(self.ask('POST', '/act', '{"do":"step"}', **{'Content-Type': 'application/json'}).status, 403)
        self.assertEqual(self.act({'do': 'done', 'fence': 's1'}).status, 400)
        self.assertEqual(self.act([]).status, 400)
        self.assertEqual(self.ask('GET', '/../server.py').status, 404)
        self.assertEqual(self.server.server_address[0], '127.0.0.1')

    def test_the_page_brings_everything_itself(self):
        for path in FILES:
            r = self.ask('GET', path)
            self.assertEqual(r.status, 200, path)
            self.assertIn("default-src 'none'", r.headers['Content-Security-Policy'])
        for f in PAGE.iterdir():
            if f.suffix in ('.html', '.css', '.js'):
                self.assertFalse(re.search(r'https?://(?!www\.w3\.org/2000/svg)', f.read_text()), f)

    def guarded(self):
        """The same screens behind a door, with a private address in front."""
        self.door = Door(Path(self.enterContext(tempfile.TemporaryDirectory())) / 'devices.json')
        self.host, self.server = Simulation(7, opens=500, playing=False), None
        self.server = Server(self.host, door=self.door, address='https://forge.example.net')
        self.host.start()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.stop, self.server, self.host)

    def enter(self, code, **more):
        return self.ask('POST', '/in', 'code=' + code, **{'Host': 'forge.example.net', 'Origin': 'https://forge.example.net', 'Content-Type': 'application/x-www-form-urlencoded', 'User-Agent': 'Mozilla (iPhone)', **more})

    def test_a_device_gets_in_once_with_a_link(self):
        self.guarded()
        for path in ('/', '/events', '/app.js'):
            self.assertEqual(self.ask('GET', path).status, 401)
        self.assertEqual(self.act({'do': 'step'}).status, 403)
        code = self.door.link()
        self.assertIn(code, self.ask('GET', '/in/' + code, Host='forge.example.net').read().decode())
        self.assertEqual(self.enter(code, Origin='https://evil.example').status, 403)
        r = self.enter(code)                                   # opening the page has not used it up
        cookie = r.headers['Set-Cookie']
        self.assertEqual(r.status, 303)
        for word in ('HttpOnly', 'SameSite=Lax', 'Secure'):
            self.assertIn(word, cookie)
        self.assertEqual(self.enter(code).status, 403)
        key = cookie.split(';')[0]
        self.assertEqual(self.ask('GET', '/', Host='forge.example.net', Cookie=key).status, 200)
        self.assertEqual(self.act({'do': 'step'}, Host='forge.example.net', Origin='https://forge.example.net', Cookie=key).status, 200)
        self.assertEqual(self.act({'do': 'step'}, Host='forge.example.net', Origin='https://evil.example', Cookie=key).status, 403)
        self.assertNotIn(key.split('=')[1], self.door.path.read_text())
        self.assertEqual(self.door.devices()[0]['name'], 'iPhone')
        self.door.remove(self.door.devices()[0]['id'])
        self.assertEqual(self.ask('GET', '/', Host='forge.example.net', Cookie=key).status, 401)

    def test_a_link_and_a_forgotten_device_end(self):
        self.guarded()
        code, now = self.door.link(), self.door.clock
        self.door.clock = lambda: now() + 601
        self.assertIsNone(self.door.enter(code, 'x'))
        key = self.door.enter(self.door.link(), 'x')
        self.assertTrue(self.door.knows(key))
        self.door.clock = lambda: now() + 181 * 86400
        self.assertFalse(self.door.knows(key))


class Real(unittest.TestCase):
    def test_the_same_screens_show_a_store_on_disk(self):
        """Another process writes the store; the screens see it, and what the person does is an engine event."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, 'work')
            shop = Shop(7, path=str(path))
            shop.run(OPENS)
            host = Live(path)
            host.open()
            host.publish()
            seen = json.loads(host.text)
            self.assertIsNone(seen['sim'])
            self.assertIsNone(seen['ready'])
            host.tick(); n, host.progress = host.number, lambda: [3, 9]     # nothing in the store changed
            host.tick()
            self.assertEqual((host.number, json.loads(host.text)['ready']), (n + 1, [3, 9]))
            host.progress = lambda: None
            self.assertEqual(essence(seen), essence(take(shop.db)))
            q = seen['questions'][0]
            self.assertEqual(host.do({'do': 'answer', 'question': q['id'], 'choice': q['advice']}), 'taken')
            self.assertNotIn(q['id'], [x['id'] for x in take(shop.db)['questions']])
            host.do({'do': 'hide', 'project': 'atlas', 'on': True})
            shop.run(OPENS + 30)                         # the engine goes on as before
            again = Live(path)                           # after a restart it is still hidden
            again.open()
            self.assertEqual([p['send'] for p in take(again.db)['projects'] if p['hidden']], ['atlas'])
            again.db.db.close()
            copy(path, Path(folder, 'copy'))             # and in a backup
            self.assertTrue(Store(str(Path(folder, 'copy'))).setting('hidden:atlas'))
            host.tick()
            n = host.number
            shop.db.write("UPDATE project SET state = 'stopped' WHERE name = 'atlas'")
            host.tick()
            self.assertGreater(host.number, n)
            host.db.db.close()
            shop.db.db.close()
        with self.assertRaises(FileNotFoundError):
            Live(path)


if __name__ == '__main__':
    unittest.main()
