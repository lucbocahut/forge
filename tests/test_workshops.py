"""A builder and the Mac, with a pretend Mac: what crosses, what is kept, and what happens when the Mac is needed elsewhere."""
import http.client
import json
import os
from pathlib import Path
import plistlib
import shutil
import socket
import subprocess
from tempfile import mkdtemp
import threading
import time
import unittest
from unittest.mock import patch

from forge.mac import actions, files, workshops
from forge.mac.files import Record, Wrong, checked, number
from forge.mac.phones import Mac, Over
from forge.mac.workshops import Workshops, action, result
from tests.test_phone import JPEG, Papers, load, post, seen

REPO, MAIN = 'someone/thing', 'c' * 40
APP, TEST = b'let a = 1\n', b'func testA() {}\n'


def state(**more):
    return {p: [number(raw), False] for p, raw in {'App/App.swift': APP, 'Tests/A.swift': TEST, **more}.items()}


DRIVER = '''import json, os, time, urllib.request as u
file, port = os.environ['TEST_RUNNER_FORGE_KEY_FILE'], os.environ['TEST_RUNNER_FORGE_PORT']
key, said, dark = open(file).read(), {'n': 0}, False
os.remove(file)
assert os.environ['TEST_RUNNER_FORGE_APP'] == 'com.example.App' and 'GITHUB_TOKEN' not in os.environ
while True:
    try:
        with u.urlopen(u.Request(f'http://127.0.0.1:{port}/next', json.dumps(said).encode(), {'Authorization': 'Bearer ' + key})) as answer:
            todo = json.loads(answer.read() or b'null')
    except OSError:
        break
    said = {'n': 0}
    if todo:
        if todo['act'] == 'dark':
            dark = True
            open(file + '.wish', 'w').write('dark')
            while os.path.exists(file + '.wish'): time.sleep(.05)
        said = {'n': todo['n'], 'picture': 'PICTURE', 'width': 644, 'height': 1400, 'front': True, 'dark': dark, 'large_text': False, 'problem': None,
                'things': [{'kind': 'button', 'name': json.dumps(todo), 'x': 1, 'y': 2, 'w': 3, 'h': 4}]}
'''


class PretendMac(threading.Thread):
    """Has the files of the main branch, fetches what it lacks, and says what `say` says about a build or a test."""

    def __init__(self, port, key, say=lambda action, files: (0, "\n".join(f"Test Case '-[T.A test{i}]' passed (0.1 seconds)." for i in range(3))), has=(APP, TEST)):
        super().__init__(daemon=True)
        self.port, self.key, self.say, self.has, self.did, self.ended = port, key, say, {number(x): x for x in has}, [], None
        self.start()

    def fetch(self, one):
        peer = http.client.HTTPConnection('127.0.0.1', self.port, timeout=30)
        peer.request('POST', '/file', json.dumps({'file': one}), {'Authorization': 'Bearer ' + self.key})
        got = peer.getresponse()
        raw = got.read()
        peer.close()
        return raw if got.status == 200 else None

    def run(self):
        said, wants = {'n': 0}, {}
        while True:
            try:
                status, todo = post(self.port, '/next', said, self.key)
            except OSError:
                status = None
            if status not in (200, 204):
                self.ended = status
                return
            said = {'n': 0}
            if status == 200 and todo['act'] == 'files':
                wants = {n for n, _ in todo['files'].values()}
                said = {'n': todo['n'], 'lacks': sorted(wants - set(self.has))}
            elif status == 200:
                for one in wants - set(self.has):
                    self.has[one] = self.fetch(one)
                self.did.append(todo['act'])
                got = self.say(todo, {n: self.has[n] for n in wants})
                said = {'n': todo['n'], 'seen': got} if isinstance(got, dict) else {'n': todo['n'], 'code': got[0], 'said': got[1], 'seconds': 2}


class Case(unittest.TestCase):
    def setUp(self):
        self.root = Path(mkdtemp(prefix='ws-', dir='/tmp'))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.why, self.late = None, 0
        for name, value in (('forge.mac.phones.HOLD', 1), ('forge.mac.workshops.ANSWER', 3)):
            self.enterContext(patch(name, value))
        self.shops = Workshops(self.root / 'd', self.root / 'record', Papers(), lambda says: (REPO, says['head'], (says['run'], 1)) if says['head'] == MAIN else None,
                               lambda repo, what: self.why, clock=lambda: time.monotonic() + self.late)
        self.mac = Mac([self.shops], 0)
        self.port = self.mac.server_address[1]
        threading.Thread(target=self.mac.serve_forever, kwargs={'poll_interval': .02}, daemon=True).start()
        self.addCleanup(lambda: (self.shops.shut(), self.mac.shutdown(), self.mac.server_close()))
        self.folder = self.shops.take('s1', REPO, 7)

    def until(self, true, seconds=10):
        end = time.monotonic() + seconds
        while not (out := true()):
            self.assertLess(time.monotonic(), end, 'it did not happen')
            time.sleep(.01)
        return out

    def hello(self, run=1, head=MAIN):
        return post(self.port, '/hello', {'paper': f'build {head} {run}'})[1]['key']

    def open(self, run=1, now=None, **more):
        """The builder asks, Forge starts a workshop, and the Mac comes."""
        got = []
        asks = threading.Thread(target=lambda: got.append(self.shops.state('s1', now or state())))
        asks.start()
        self.until(lambda: self.shops.openings() == [REPO])
        mac = PretendMac(self.port, self.hello(run), **more)
        asks.join(10)
        return mac, got[0]

    def door(self, path, raw):
        peer = http.client.HTTPConnection('door', timeout=20)
        peer.sock = socket.socket(socket.AF_UNIX)
        peer.sock.connect(str(self.folder / 's'))
        peer.request('POST', path, raw)
        got = peer.getresponse()
        body = got.read()
        peer.close()
        return got.status, json.loads(body) if body else None


class Stop(Case):
    """Forge stops while its runner still looks after the builders. They go on, and so does what they hold."""

    def test_the_runner_looks_once_more_after_the_doors_are_shut(self):
        self.shops.shut()
        self.assertEqual(self.shops.take('s1', REPO, 7), self.folder)
        self.assertTrue(self.shops.take('s2', REPO, 8).is_dir())            # a builder that starts in this moment
        self.shops.leave({'s1', 's2'})
        self.assertTrue(self.folder.is_dir())

    def test_the_doors_are_shut_between_two_steps_of_the_runner(self):
        before = self.folder.stat().st_ino
        self.shops.take('s1', REPO, 7)
        self.shops.shut()
        self.shops.leave({'s1'})
        self.assertTrue(self.folder.is_dir(), 'the builder lost its place on the Mac')
        after = Workshops(self.root / 'd', self.root / 'record', Papers(), lambda says: None)
        self.addCleanup(after.shut)
        self.folder = after.take('s1', REPO, 7)
        after.leave({'s1'})
        self.assertEqual(self.folder.stat().st_ino, before)
        self.assertEqual(self.door('/act', '{"act": "wait"}')[0], 200)      # Forge is there again, behind the same door


class Work(Case):
    def test_only_changed_files_cross_and_the_answer_names_the_line(self):
        wrong, right = b'let a = "1"\n', b'let a = 2\n'

        def say(todo, has):
            return (65, '/x/_work/thing/thing/App/App.swift:1:9: error: cannot convert') if wrong in has.values() else (0, "Test Case '-[T.A testA]' passed (0.1 seconds).")
        mac, got = self.open(say=say)
        self.assertEqual(got, {'send': []})                    # the main branch is there already
        for raw, passed in ((wrong, False), (right, True)):
            now = state(**{'App/App.swift': raw})
            self.assertEqual(self.door('/files', json.dumps({'files': now}))[1], {'send': [number(raw)]})
            self.assertTrue(self.shops.act('s1', {'act': 'build'})['again'])                       # not before they are here
            self.assertEqual(self.door('/file/' + number(raw), raw), (200, {}))
            self.assertEqual(self.door('/files', json.dumps({'files': now}))[1], {'send': []})
            got = self.door('/act', '{"act": "build"}')[1]
            self.assertEqual(got['passed'], passed)
        self.assertEqual(mac.did, ['build', 'build'])
        first = self.shops.record.done(7)[0]
        self.assertEqual((first['act'], first['passed']), ('build', False))
        self.assertEqual(self.shops.record.get(7, number(wrong)), wrong)                           # what was tried is kept, also when it was wrong

    def test_the_finding_has_its_file_and_line(self):
        self.open(say=lambda *_: (65, '/x/_work/thing/thing/App/App.swift:4:9: error: cannot find this'))
        self.assertIn('- App/App.swift:4: cannot find this', self.shops.act('s1', {'act': 'build'})['text'])

    def test_handing_in_needs_a_build_and_a_test_of_exactly_these_files(self):
        self.open()
        green = lambda **more: self.shops.green(7, state(**more))
        self.assertEqual(green(), {'build': False, 'test': False})
        self.shops.act('s1', {'act': 'build'})
        self.assertEqual(green(), {'build': True, 'test': False})
        self.shops.act('s1', {'act': 'test', 'only': ['Tests/A']})
        self.assertEqual(green(), {'build': True, 'test': True})
        self.assertEqual(green(**{'App/App.swift': b'other'}), {'build': False, 'test': False})
        self.assertEqual(self.shops.record.counts(7), {'builds': 1, 'tests': 1})

    def test_a_long_build_is_asked_for_again(self):
        go = threading.Event()
        self.addCleanup(go.set)
        self.open(say=lambda *_: (go.wait(20), (0, ''))[1])
        with patch('forge.mac.workshops.ANSWER', .2):
            self.assertTrue(self.shops.act('s1', {'act': 'build'})['running'])
            for asked in ({'act': 'build'}, {'act': 'test', 'only': []}):
                with self.assertRaises(Wrong):
                    self.shops.act('s1', asked)
            with self.assertRaises(Wrong):
                self.shops.state('s1', state(new=b'x'))        # the files may not change under a build
        go.set()
        self.assertTrue(self.shops.act('s1', {'act': 'wait'})['passed'])
        with self.assertRaises(Wrong):
            self.shops.act('s1', {'act': 'wait'})

    def test_an_answer_that_nobody_read_is_not_lost(self):
        self.open(say=lambda *_: (time.sleep(.5), (0, ''))[1])
        with patch('forge.mac.workshops.ANSWER', .1):
            self.shops.act('s1', {'act': 'build'})
        self.until(lambda: self.shops.seats['s1'].result)
        with self.assertRaises(Wrong):
            self.shops.state('s1', state(new=b'x'))
        self.assertTrue(self.shops.act('s1', {'act': 'wait'})['passed'])


class MakeWay(Case):
    def test_a_waiting_check_ends_it_after_what_it_does_and_the_work_goes_on_later(self):
        go = threading.Event()
        self.addCleanup(go.set)
        new = b'let b = 1\n'
        mac, _ = self.open(say=lambda *_: (go.wait(20), (0, ''))[1])
        now = state(new=new)
        self.shops.state('s1', now), self.shops.put('s1', number(new), new)
        with patch('forge.mac.workshops.ANSWER', .2):
            self.shops.act('s1', {'act': 'build'})
            self.why = 'A finished piece of work is being checked.'
            self.shops.tidy()
            self.assertIsNone(mac.ended)                       # not in the middle
        go.set()
        self.assertTrue(self.shops.act('s1', {'act': 'wait'})['passed'])
        self.until(lambda: mac.ended == 410)
        self.assertIn('being checked', self.shops.state('s1', now)['text'])
        self.assertEqual((self.shops.openings(), self.hello(run=2)), ([], None))
        self.why = None
        mac, got = self.open(run=3, now=now)
        self.assertEqual(got, {'send': []})                    # Forge still has the file, so the builder sends nothing twice
        self.assertTrue(self.shops.act('s1', {'act': 'build'})['passed'])
        self.assertEqual(mac.has[number(new)], new)

    def test_the_answer_survives_the_end_of_its_workshop(self):
        self.open(say=lambda *_: (time.sleep(.5), (0, ''))[1])
        with patch('forge.mac.workshops.ANSWER', .1):
            self.shops.act('s1', {'act': 'build'})
        self.until(lambda: self.shops.seats['s1'].result)
        self.why = 'The battery is low.'
        self.shops.tidy()
        self.assertIsNone(self.shops.shop(self.shops.seats['s1']))
        self.assertTrue(self.shops.act('s1', {'act': 'wait'})['passed'])

    def test_a_lost_mac_is_no_failure_and_a_silent_build_is_not_lost(self):
        hold = threading.Event()
        self.addCleanup(hold.set)
        mac, _ = self.open(say=lambda *_: (hold.wait(20), (0, ''))[1])
        with patch('forge.mac.workshops.ANSWER', .2):
            self.shops.act('s1', {'act': 'build'})
        for _ in range(3):
            self.late += 80
            self.assertEqual(post(self.port, '/alive', {}, mac.key)[0], 204)
            self.shops.tidy()
        self.assertTrue(self.shops.shop(self.shops.seats['s1']))
        self.late += 100
        self.shops.tidy()
        got = self.shops.act('s1', {'act': 'wait'})
        self.assertTrue(got['again'])
        self.assertIn('no failure of your code', got['text'])
        self.assertEqual(post(self.port, '/alive', {}, mac.key)[0], 403)
        self.assertEqual(self.shops.record.counts(7), {'builds': 0, 'tests': 0})

    def test_it_ends_when_nobody_uses_it(self):
        mac, _ = self.open()
        self.late = workshops.IDLE + 5
        self.shops.alive(mac.key)
        self.shops.tidy()
        self.until(lambda: mac.ended == 410)
        self.assertEqual(self.shops.openings(), [])            # and no new one starts before the builder asks


class Strangers(Case):
    def test_who_comes_unasked_gets_nothing(self):
        self.assertIsNone(self.hello())                        # no builder waits
        mac, _ = self.open()
        self.assertIsNone(self.hello(run=2, head='d' * 40))
        for key, one, status in ((mac.key, number(b'secret'), 404), (mac.key, '../did', 404), (mac.key, ['x'], 404), ('f' * 64, number(APP), 403)):
            self.assertEqual(post(self.port, '/file', {'file': one}, key)[0], status)
        self.shops.take('s2', REPO, 8)
        with self.assertRaises(Wrong):
            self.shops.put('s2', number(APP), APP)             # nobody asked for it
        self.assertTrue(self.shops.act('s2', {'act': 'build'})['again'])
        with self.assertRaises(Over):
            self.shops.act('s3', {'act': 'build'})

    def test_an_answer_that_is_none_ends_the_workshop(self):
        for said in ({'code': '0', 'said': '', 'seconds': 1}, {'code': 0}, {'code': 0, 'said': ['x'], 'seconds': 1}, {'code': 0, 'said': '', 'seconds': float('nan')}):
            with self.subTest(said), self.assertRaises((ValueError, KeyError)):
                result({'act': 'build'}, said)

    def test_only_named_actions(self):
        for bad in (None, [], {}, {'act': 'run'}, {'act': 'build', 'scheme': 'x'}, {'act': 'test'}, {'act': 'test', 'only': 'A'}, {'act': 'test', 'only': ['-destination']},
                    {'act': 'test', 'only': ['A/B; ls']}, {'act': 'test', 'only': ['A/B/c/d']}, {'act': 'test', 'only': ['A'] * 51}, {'act': 'test', 'only': ['A\n']}, {'act': ['build']}):
            with self.subTest(bad), self.assertRaises(Wrong):
                action(bad)
        self.assertEqual(action({'act': 'test', 'only': ['AppTests/LoginTests/testEmpty()']})['only'], ['AppTests/LoginTests/testEmpty()'])

    def test_a_run_without_tests_is_not_green(self):
        got = result({'act': 'test'}, {'code': 0, 'said': 'Executed 0 tests, with 0 failures', 'seconds': 3})
        self.assertFalse(got['passed'])
        self.assertEqual(got['text'], 'The test run failed after 3 s. Tests that ran: 0. No test has these names.')
        two = "Test Case '-[A.X testOne]' started.\nTest Case '-[A.X testOne]' passed (0.1 seconds).\n\t Executed 1 test, with 0 failures\nTest Case '-[B.X testTwo]' passed (4 seconds).\n\t Executed 1 test, with 0 failures\nTest run with 4 tests in 1 suite passed"
        got = result({'act': 'test'}, {'code': 0, 'said': two, 'seconds': 3})
        self.assertEqual((got['passed'], got['tests']), (True, 6))


class Tool(Case):
    """The real tool and the real gateway, with a checkout of its own."""

    def setUp(self):
        super().setUp()
        self.tool, gateway = load('workshop'), load('gateway')
        self.here = self.root / 'work/repository'
        (self.here / 'App').mkdir(parents=True), (self.here / 'Tests').mkdir()
        self.git('init', '-q')
        (self.here / 'App/App.swift').write_bytes(APP), (self.here / 'Tests/A.swift').write_bytes(TEST)
        (self.here / '.gitignore').write_text('built\n')
        server = gateway.Server(('127.0.0.1', 0), 'phone')
        server.phone_socket, self.at = str(self.folder / 's'), server.server_address
        threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .02}, daemon=True).start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close()))
        self.enterContext(patch.object(self.tool, 'GATEWAY', self.at)), self.enterContext(patch.object(self.tool, 'REPOSITORY', str(self.here)))

    def git(self, *argv):
        subprocess.run(['git', *argv], cwd=self.here, check=True, capture_output=True)

    def call(self, name, **given):
        got = self.tool.answer({'method': 'tools/call', 'params': {'name': name, 'arguments': given}})
        return got['content'][0]['text'], got['isError']

    def test_from_the_checkout_to_the_mac_and_back(self):
        big = os.urandom(3 * 1024 * 1024)
        (self.here / 'App/picture').write_bytes(big), (self.here / 'built').write_bytes(b'x')
        got = []
        asks = threading.Thread(target=lambda: got.append(self.call('build')))
        asks.start()
        self.until(lambda: self.shops.openings())
        mac = PretendMac(self.port, self.hello())
        asks.join(20)
        self.assertEqual(got, [('The build passed after 2 s. Before you hand in, these files still need a green test.', False)])
        self.assertEqual(mac.has[number(big)], big)
        self.assertNotIn(number(b'x'), mac.has)                # Git ignores it
        os.remove(self.here / 'App/picture')
        self.assertEqual(self.call('test', only=['Tests/A']), ('The test run passed after 2 s. Tests that ran: 3. Exactly these files can be handed in now, once they are committed.', False))
        self.assertNotIn('App/picture', self.shops.seats['s1'].files)
        self.assertEqual(self.shops.record.done(7)[1]['only'], ['Tests/A'])
        self.assertTrue(self.call('test', only=['; ls'])[1])
        self.assertTrue(self.call('wait')[1])

    def test_a_picture_comes_back_and_only_a_build_needs_the_files(self):
        self.open(say=lambda todo, _: seen(todo['n']) if todo['act'] != 'open' else (0, ''))
        with patch.object(self.tool, 'send', lambda: self.fail('it sent the files')):
            got = self.tool.answer({'method': 'tools/call', 'params': {'name': 'tap', 'arguments': {'x': 1, 'y': 2}}})
            self.assertEqual(([c['type'] for c in got['content']], got['content'][1]['data'], got['isError']), (['text', 'image'], JPEG, False))
            for bad in ({'x': 1}, {'x': 1, 'y': '; ls'}, {'x': 1, 'y': 2, 'simulator': 'other'}):
                self.assertTrue(self.call('tap', **bad)[1])

    def test_without_the_mac_it_says_so(self):
        self.why = 'A check waits.'
        self.assertEqual(self.call('build'), ('The Mac is not free for you now: A check waits. Write on, and try again later.', True))

    def test_nothing_from_outside_the_checkout(self):
        secret = self.root / 'work/home/login'
        secret.parent.mkdir()
        secret.write_text('invented login')
        (self.here / 'link').symlink_to(secret), (self.here / 'folder').symlink_to(secret.parent)
        (self.here / 'App/login').write_text('x')
        self.git('add', '-A')
        shutil.rmtree(self.here / 'App'), (self.here / 'App').symlink_to(secret.parent)          # Git still knows App/login
        os.mkfifo(self.here / 'pipe')
        root = os.open(self.here, os.O_RDONLY)
        self.addCleanup(os.close, root)
        self.assertIn('App/login', self.tool.names())
        self.assertEqual(sorted(self.tool.files(root)), ['.gitignore', 'Tests/A.swift'])
        os.link(secret, self.here / 'second')
        with self.assertRaisesRegex(self.tool.Trouble, 'hard link'):
            self.tool.files(root)

    def test_the_checkout_names_no_program(self):
        spy, ran = self.root / 'spy', self.root / 'ran'
        spy.write_text(f'#!/bin/sh\ntouch {ran}\n')
        spy.chmod(0o755)
        self.git('config', 'core.fsmonitor', str(spy))
        self.assertIn('App/App.swift', self.tool.names())
        self.assertFalse(ran.exists())
        self.git('status')                                     # Git by itself would have started it
        self.assertTrue(ran.exists())

    def test_the_gateway_lets_nothing_else_through(self):
        for method, path, size in (('POST', '/next', 2), ('GET', '/files', 0), ('POST', '/file/../act', 2), ('POST', '/file/' + 'g' * 40, 2), ('POST', '/act', 5000), ('POST', '/files', 7 * 1024 * 1024)):
            with self.subTest(path), socket.create_connection(self.at, 5) as peer:
                peer.sendall(f'{method} {path} HTTP/1.1\r\ncontent-length: {size}\r\n\r\n'.encode())
                self.assertIn(b' 403 ', peer.recv(100))

    def test_the_tools_are_the_actions(self):
        some = {'only': [], 'x': 1, 'y': 1, 'tox': 1, 'toy': 1, 'text': 'a', 'on': True}
        for name, (_, fields) in self.tool.TOOLS.items():
            self.assertEqual(action({'act': name, **{f: some[f] for f in fields}})['act'], name)
        self.assertEqual(set(self.tool.TOOLS), {'build', 'test', 'open', 'wait', *actions.ACTIONS})


class Files(unittest.TestCase):
    def setUp(self):
        self.root = Path(mkdtemp(prefix='wr-', dir='/tmp'))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def test_the_number_is_the_one_of_git(self):
        self.assertEqual(number(b'hello\n'), 'ce013625030ba8dba906f756967f9e9ca394464a')

    def test_no_way_out_of_the_checkout(self):
        one = [number(b''), False]
        for path in ('/etc/x', '../x', 'a/../x', 'a//b', './a', 'a/', '', 'a\\b', 'a\nb', '.git/config', 'a/.GIT/hooks/x', '.g\u200bit/config', '.github/workflows/mac.yml', '.GitHub/x', 'x' * 401, 'a\0b'):
            with self.subTest(path), self.assertRaises(Wrong):
                checked({path: one})
        for two in (('a/B', 'a/b'), ('a', 'A/x'), ('é', 'e\u0301')):
            with self.subTest(two), self.assertRaises(Wrong):
                checked(dict.fromkeys(two, one))
        for about in (None, [], ['x', False], [number(b''), 1], [number(b'').upper(), False], number(b'')):
            with self.subTest(about), self.assertRaises(Wrong):
                checked({'a': about})
        self.assertEqual(checked({'a/.gitignore': one, 'Möte 1.swift': one}), {'a/.gitignore': one, 'Möte 1.swift': one})

    def test_the_record_is_private_and_goes_with_its_work(self):
        record = Record(self.root / 'r')
        record.put(1, number(b'a'), b'a'), record.put(2, number(b'a'), b'a')
        record.did(1, {'act': 'build'}, {'x': [number(b'a'), False]})
        for f in (self.root / 'r').rglob('*'):
            self.assertEqual(f.stat().st_mode & 0o077, 0, f)
        with self.assertRaises(Wrong):
            record.put(1, number(b'a'), b'b')
        with patch.object(files, 'ALL', 1), self.assertRaises(Wrong):
            record.put(1, number(b'b'), b'b')
        record.keep([1])
        self.assertEqual([f.name for f in (self.root / 'r').iterdir()], ['1'])
        self.assertEqual(record.counts(2), {'builds': 0, 'tests': 0})


class OnTheMac(Case):
    """The real program of the job, with pretend Xcode programs. It runs in the main thread, as it does there; the builder is another one."""

    def setUp(self):
        super().setUp()
        self.work = load('work', Path(__file__).parents[1] / 'forge/mac/driver')
        self.place, self.temp, self.log = self.root / 'repo', self.root / 'temp', self.root / 'log'
        (self.place / 'App').mkdir(parents=True), (self.place / 'Tests').mkdir(), self.temp.mkdir()
        (self.place / 'App/App.swift').write_bytes(APP), (self.place / 'Tests/A.swift').write_bytes(TEST), (self.place / 'old.swift').write_text('old')
        (self.place / 'link').symlink_to('App')
        for argv in (('init', '-q'), ('add', '-A')):
            subprocess.run(['git', *argv], cwd=self.place, check=True, capture_output=True)
        self.program('xcodebuild', '''case "$*" in *Phone.xcodeproj*test-without*) exec python3 "$(dirname "$0")/driver.py";; *Phone.xcodeproj*) exit 0;; *test-without*) printf "Test Case '%s' passed (0.1 seconds).\\n" a b;; esac
[ -z "$FORGE_KEY$ACTIONS_ID_TOKEN_REQUEST_TOKEN$GITHUB_TOKEN" ] || echo "App/App.swift:9: error: it saw a key"
if grep -q SLOW App/App.swift; then sleep 60 & echo $! > ../child; wait; fi
if grep -q wrong App/App.swift; then echo "$PWD/App/App.swift:1:5: error: that is wrong"; exit 65; fi
app=../temp/forge-derived/Build/Products/Debug-iphonesimulator; mkdir -p $app/App.app $app/AppUITests-Runner.app; cp ../Info.plist $app/App.app''')
        # One file for each simulator that is on. A second one, or one that is dark from before, is written down as wrong.
        self.program('xcrun', '''cd "$(dirname "$0")"
case "$2" in
create) n=$(cat made 2>/dev/null || echo 0); echo $((n + 1)) > made; echo "6B6CE405-0DD8-486C-B571-684C95DAE41$n";;
bootstatus) ls on-* 2>/dev/null >> twice; [ ! -e dark-$3 ] || echo dark >> twice; touch on-$3;;
ui) touch dark-$3;;
shutdown) rm on-$3;;
esac''')
        self.program('ps', f'cat {self.root}/others 2>/dev/null; for one in {self.root}/on-*; do [ ! -e "$one" ] || echo "{os.getuid()} launchd_sim"; done')
        (self.root / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleIdentifier': 'com.example.App'}))
        (self.root / 'driver.py').write_text(DRIVER.replace('PICTURE', JPEG))
        self.enterContext(patch.object(self.work, 'LEAVING', .5))
        for name in ('XCODEBUILD', 'XCRUN'):
            self.enterContext(patch.object(self.work, name, [str(self.root / name.lower())]))
        self.enterContext(patch.object(self.work.others, 'PS', [str(self.root / 'ps')]))
        self.room = self.enterContext(patch.object(self.work.others, 'short', return_value=True))
        self.enterContext(patch.object(self.work.look, 'paper', lambda: f'build {MAIN} 1')), self.enterContext(patch.object(self.work, 'BEAT', .2))
        self.enterContext(patch.dict('os.environ', {'GITHUB_WORKSPACE': str(self.place), 'RUNNER_TEMP': str(self.temp), 'FORGE_PORT': str(self.port), 'FORGE_PROJECT': 'App.xcodeproj', 'FORGE_SCHEME': 'App',
                                                     'FORGE_DEVICE': 'iPhone 17', 'FORGE_PREPARE': 'echo prepared >> ../log', 'FORGE_SOURCES': 'core', 'FORGE_EACH': 'echo each >> ../log', 'GITHUB_TOKEN': 'invented', 'ACTIONS_ID_TOKEN_REQUEST_TOKEN': 'invented'}))

    def program(self, name, text):
        (self.root / name).write_text(f'#!/bin/bash\necho "{name} $*" >> {self.log}\n{text}\n')
        (self.root / name).chmod(0o755)

    def ran(self):
        return [' '.join(w for w in line.split() if w in ('xcodebuild', 'prepared', 'each', 'create', 'bootstatus', 'shutdown', 'delete', 'build-for-testing', 'test-without-building') or w.startswith('-only'))
                for line in self.log.read_text().splitlines() if not line.startswith('ps')]

    def with_a_builder(self, builder):
        """The builder in a thread, the job here. The job ends when the builder's session does."""
        wrong = []

        def go():
            try:
                builder()
            except BaseException as error:
                wrong.append(error)
            finally:
                self.shops.leave(())
        self.shops.seats['s1'].wants = True
        thread = threading.Thread(target=go)
        thread.start()
        self.work.main()
        thread.join(20)
        if wrong:
            raise wrong[0]

    def bring(self, now, *raws):
        got = self.shops.state('s1', now)
        self.assertEqual(got, {'send': sorted(map(number, raws))})
        for raw in raws:
            self.shops.put('s1', number(raw), raw)

    def test_exactly_the_files_of_the_builder_and_only_what_changed(self):
        wrong, core = b'wrong\n', b'fn a() {}\n'

        def builder():
            self.bring(state(**{'App/App.swift': wrong, 'core/a.rs': core}), wrong, core)
            got = self.shops.act('s1', {'act': 'build'})
            self.assertIn('- App/App.swift:1: that is wrong', got['text'].replace(str(self.place.resolve()) + '/', ''))
            self.assertFalse((self.place / 'old.swift').exists())                                  # the builder has it no more
            self.assertTrue((self.place / 'link').is_symlink())
            (self.place / 'Tests/A.swift').write_text('a build changed this')
            self.bring(state(**{'core/a.rs': core, 'new/deep/copy.swift': APP}), TEST)             # Forge has APP already; the changed test is sent again
            got = self.shops.act('s1', {'act': 'test', 'only': ['AppTests/A']})
            self.assertEqual((got['passed'], got['tests']), (True, 2), got)
            self.assertEqual([(self.place / f).read_bytes() for f in ('App/App.swift', 'Tests/A.swift', 'new/deep/copy.swift')], [APP, TEST, APP])
            self.bring(state(new=b'other'), b'other')
            self.assertTrue(self.shops.act('s1', {'act': 'build'})['passed'])
            self.assertFalse((self.place / 'new').is_dir())
        (self.place / 'App/App.swift').write_bytes(b'main\n')
        self.shops.record.put(7, number(APP), APP)
        self.with_a_builder(builder)
        self.assertEqual(self.ran(), ['prepared', 'each', 'create', 'xcodebuild build-for-testing',          # the first build
                                      'each', 'xcodebuild build-for-testing', 'bootstatus', 'xcodebuild -only-testing:AppTests/A test-without-building',
                                      'prepared', 'each', 'xcodebuild build-for-testing', 'shutdown', 'delete'])

    def used(self):
        """Which simulators are on. That there were never two is looked at here, too."""
        self.assertFalse((self.root / 'twice').exists() and (self.root / 'twice').read_text())
        return sorted(f.name[-1] for f in self.root.glob('on-*'))

    def test_the_builder_looks_at_its_app(self):
        def builder():
            act = lambda what, **more: self.shops.act('s1', {'act': what, **more})
            self.bring(state())
            self.assertIn('not opened it', act('look')['text'])
            got = act('open')
            self.assertTrue(got['passed'])
            self.assertEqual(got['picture'], JPEG)
            self.assertIn('Dark mode is off', got['text'])
            got = act('type', text='$(touch x); "Hej"')
            self.assertIn('$(touch x); ', got['text'])
            self.assertIn('Dark mode is on', act('dark')['text'])
            self.until(lambda: (self.root / 'dark-6B6CE405-0DD8-486C-B571-684C95DAE410').exists())
            self.assertEqual(self.used(), ['0'])
            got = act('test', only=['AppTests/A'])             # never in the dark one, and not next to the open app
            self.assertTrue(got['passed'])
            self.assertEqual(self.used(), ['1'])
            self.assertIn('A test ran since', act('tap', x=1, y=2)['text'])
            self.assertIn('Dark mode is off', act('open')['text'])
            self.assertEqual(self.used(), ['1'])
        self.with_a_builder(builder)
        self.assertEqual((self.used(), self.shops.record.counts(7)), ([], {'builds': 2, 'tests': 1}))
        self.assertFalse(list(self.temp.glob('forge-screen.key*')))
        self.assertEqual(self.log.read_text().count('-scheme Phone') - 2, 1)                       # opened twice, built once

    def test_the_simulator_is_off_when_nobody_uses_it(self):
        def builder():
            self.bring(state())
            for ask in ({'act': 'open'}, {'act': 'test', 'only': []}):
                got = self.shops.act('s1', ask)
                self.assertEqual((got['passed'], 'picture' in got), (True, ask['act'] == 'open'), got)
                self.assertEqual(self.used(), ['0'])
                self.until(lambda: not self.used())
                self.assertTrue(self.shops.act('s1', {'act': 'build'})['passed'])
                self.assertEqual(self.used(), [])              # a build needs none
            self.assertIn('turned off', self.shops.act('s1', {'act': 'look'})['text'])
        with patch.object(self.work, 'UNUSED', 1):
            self.with_a_builder(builder)
        self.assertEqual(self.ran().count('shutdown'), 2)

    def test_an_app_that_cannot_be_opened_is_still_built(self):
        def builder():
            self.bring(state())
            (self.root / 'Info.plist').write_text('no list')
            got = self.shops.act('s1', {'act': 'open'})
            self.assertTrue(got['passed'])
            self.assertIn('Info.plist cannot be read', got['text'])
        self.with_a_builder(builder)
        self.assertEqual(self.used(), [])

    def test_somebody_else_has_the_simulator(self):
        def builder():
            self.bring(state())
            (self.root / 'others').write_text(f'{os.getuid() + 1} launchd_sim\n')
            self.assertTrue(self.shops.act('s1', {'act': 'build'})['passed'])
            self.assertIn('Somebody else', self.shops.act('s1', {'act': 'test', 'only': []})['text'])
            (self.root / 'others').write_text(f'{os.getuid()} launchd_sim\n')                       # also one of its own account, such as Pixel's
            self.assertIn('Somebody else', self.shops.act('s1', {'act': 'open'})['text'])
            self.room.return_value = False                                                        # power and memory for both, but never for two of its own account
            self.assertIn('Somebody else', self.shops.act('s1', {'act': 'open'})['text'])
            (self.root / 'others').write_text(f'{os.getuid()} xcodebuild\n{os.getuid() + 1} launchd_sim\n{os.getuid() + 1} xcodebuild\n')
            self.assertTrue(self.shops.act('s1', {'act': 'test', 'only': []})['passed'])
        self.with_a_builder(builder)
        self.assertEqual(self.shops.record.counts(7), {'builds': 1, 'tests': 1})

    def test_when_the_builder_is_gone_a_running_build_ends_with_all_it_started(self):
        slow = b'SLOW\n'

        def builder():
            self.bring(state(**{'App/App.swift': slow}), slow)
            with patch('forge.mac.workshops.ANSWER', .1):
                self.shops.act('s1', {'act': 'build'})
            self.until(lambda: (self.root / 'child').exists() and (self.root / 'child').read_text().strip())
        began = time.monotonic()
        with self.assertRaisesRegex(self.work.look.Enough, 'ended it'):
            self.with_a_builder(builder)
        self.assertLess(time.monotonic() - began, 20)
        with self.assertRaises(ProcessLookupError):
            os.kill(int((self.root / 'child').read_text()), 0)
        self.assertEqual(self.ran()[-1], 'delete')

    def test_no_link_leads_out_of_the_checkout(self):
        outside = self.root / 'outside'
        outside.mkdir()
        checkout = self.work.Checkout(self.place, self.temp)
        self.addCleanup(os.close, checkout.root)
        shutil.rmtree(self.place / 'App')
        (self.place / 'App').symlink_to(outside)
        with self.assertRaises(self.work.Trouble):
            checkout.become({'App/App.swift': [number(APP), False]}, lambda one: APP)
        self.assertEqual(list(outside.iterdir()), [])
        with self.assertRaises(self.work.Trouble):
            checkout.become({'a': [number(APP), False]}, lambda one: b'something else')

    @unittest.skipUnless(Path('/usr/bin/xcrun').exists(), 'needs a Mac')
    def test_the_macs_own_python_can_read_it(self):
        done = subprocess.run(['/usr/bin/python3', '-I', str(Path(self.work.__file__))], env={'PATH': '/usr/bin:/bin', 'GITHUB_WORKSPACE': str(self.place)}, capture_output=True, text=True, timeout=60)
        self.assertEqual((done.stdout, done.stderr), ('The workflow does not say what to build.\n', ''))

    def test_nobody_waits(self):
        with self.assertRaisesRegex(self.work.look.Enough, 'does not want'):
            self.work.main()
        for name, value in (('FORGE_PROJECT', 'App'), ('FORGE_SCHEME', '-version'), ('FORGE_PORT', '1; ls')):
            with self.subTest(name), patch.dict('os.environ', {name: value}), self.assertRaisesRegex(self.work.look.Enough, 'does not say'):
                self.work.main()
        self.assertFalse(self.log.exists())


if __name__ == '__main__':
    unittest.main()
