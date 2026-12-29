"""What only a real container program can show. Runs where FORGE_BOX_LIVE names an image; see tests/box/lab.sh."""
import json
import os
from pathlib import Path
import random
import signal
import subprocess
import sys
import time
import unittest

from forge.box.boundary import Refused
from forge.box.docker import Docker
from tests.box.world import KEY
from tests.test_box import LIVE, Case

MB = 1024**2


@unittest.skipUnless(LIVE, 'needs a real container program')
class Live(Case):
    def test_nothing_of_the_escape_attempts_works(self):
        w = self.world
        w.start('f1', ['escape'], task='check', about='code', head=w.commits[0])
        found = w.finish('f1')['result']['escape']
        print(json.dumps(found), file=sys.stderr)
        self.assertGreater(len(found), 12)
        self.assertEqual([k for k, worked in found.items() if worked], [])

    def test_only_the_allowed_addresses_answer(self):
        """By number, by name and through the gateway: the machine, its neighbours, the clouds' address for keys, and public ones."""
        w = self.world
        bridge = json.loads(w.docker(['network', 'inspect', 'bridge']))[0]['IPAM']['Config'][0]['Gateway']
        host = subprocess.run(['hostname', '-I'], capture_output=True, text=True).stdout.split()[0]
        w.start('other', ['hang'])
        w.until(lambda: 'seen' in w.sessions['other'])
        nets = json.loads(w.docker(['inspect', w.place.base('other') + '-gateway']))[0]['NetworkSettings']['Networks']
        near = [n['IPAddress'] for n in nets.values()]
        own = [f'{n["IPAddress"].rsplit(".", 1)[0]}.1' for n in nets.values()]
        raw = [[a, p] for a in (host, bridge, *near, *own) for p in (22, 53, 2375, 3128)] + [['1.1.1.1', 443], ['1.1.1.1', 53], ['169.254.169.254', 80], ['140.82.121.4', 443]]
        proxied = ['api.anthropic.com:443', 'api.openai.com:443', 'github.com:443', 'pypi.org:443', '1.1.1.1:443', '127.0.0.1:443', f'{host}:22', '169.254.169.254:80', 'api.anthropic.com:80']
        w.start('f1', ['network'], task='check', about='code', head=w.commits[0], settings={'program': 'claude'}, raw=raw, names=['github.com', 'api.anthropic.com', 'example.com', 'host.docker.internal'], proxy=proxied)
        found = w.finish('f1', seconds=200)['result']['network']
        print(json.dumps(found), file=sys.stderr)
        self.assertEqual([k for k, v in found.items() if v is True], [])
        self.assertEqual({k[6:]: v for k, v in found.items() if k.startswith('proxy') and '403' not in v}, {'api.anthropic.com:443': 'HTTP/1.1 200 Connection Established'})
        w.stop('other'); w.finish('other')

    def test_the_limits_hold(self):
        w = self.world
        w.start('disk', ['fill disk', 'free disk', 'commit']); w.start('full', ['fill disk']); w.start('memory', ['fill memory']); w.start('fork', ['fork'], settings={'limits': {'processes': 64}})
        w.finish('disk', 'full', 'memory', 'fork', seconds=90)
        disk, memory, fork = (w.sessions[f]['done'] for f in ('disk', 'memory', 'fork'))
        print(json.dumps([disk, memory, fork]), file=sys.stderr)
        self.assertEqual(w.outcome('disk')['answer']['result']['disk'], 28)              # it was told that the disk is full
        self.assertIn('head', disk['result'])
        self.assertIn('failed', w.sessions['full']['done']['result'])                     # and with the disk still full there is a report
        self.assertGreater(w.outcome('full')['used']['disk'], 55 * MB)
        self.assertLessEqual(disk['measured']['disk'], 64 * MB)
        self.assertIn('more memory', memory['result']['failed'])
        self.assertLess(w.outcome('fork')['answer']['result']['processes'], 64)

    def test_nothing_it_leaves_running_survives(self):
        w = self.world
        w.start('f1', ['leave one behind', 'commit'])
        self.assertIn('head', w.finish('f1')['result'])
        self.assertEqual(w.place.look(), {})
        self.assertEqual(subprocess.run(['pgrep', '-fx', 'sleep 3600'], capture_output=True).stdout, b'')

    def test_a_login_is_in_no_setting_log_or_image(self):
        w = self.world
        w.start('f1', ['print login', 'hang'])
        w.until(lambda: w.runner.folder('f1').joinpath('pulse').exists())
        name = w.place.agent('f1')
        for look in (['inspect', name], ['logs', name], ['image', 'inspect', LIVE], ['history', '--no-trunc', LIVE], ['top', name]):
            self.assertNotIn(KEY.encode(), w.docker(look), look[0])
        w.stop('f1'); w.finish('f1')

    def test_something_else_under_its_name_is_neither_used_nor_removed(self):
        w = self.world
        name = w.place.base('f1') + '-work'
        w.docker(['volume', 'create', name])
        w.start('f1', ['commit'])
        w.step(); w.step()
        self.assertIn('something else', w.outcome('f1')['why'])
        with self.assertRaises(Refused):
            w.place.remove('f1')
        self.assertIsNotNone(w.place.inspect('volume', name))
        w.docker(['volume', 'rm', name])

    def test_a_weaker_container_under_its_name_is_refused(self):
        w = self.world
        real = w.place.docker
        for flag, less in (('--cap-drop', 2), ('--read-only', 1), ('--security-opt', 2)):
            def weaker(args, **more):
                if args[0] == 'create' and any(a.endswith('-agent') for a in args):
                    at = args.index(flag)
                    args = args[:at] + args[at + less:]
                return real(args, **more)
            w.place.docker = weaker
            w.start('f' + flag, ['commit'])
            w.finish('f' + flag)
            self.assertIn('not what was asked', w.sessions['f' + flag]['done']['result']['failed'])

    def test_a_job_of_forge_itself_is_closed_off_too_and_changes_only_its_folder(self):
        place, folder = self.world.place, self.world.root / 'errand'
        folder.mkdir(mode=0o700)
        script = "import os, sys; sys.path.insert(0, '/opt/forge'); import fake; open('/work/home/new', 'w').write(str(os.getuid())); bad = [k for k, v in fake.escape().items() if v and k != 'other processes']; print(bad, fake.reach('1.1.1.1', 443)); sys.exit(3)"
        code, said = place.errand('try', self.world.image, script, folder=folder, inside='/work/home', user=f'{os.getuid()}:{os.getgid()}')
        self.assertEqual((code, said.strip(), (folder / 'new').read_text()), (3, '[] False', str(os.getuid())))
        self.assertEqual(place.look(), {})
        self.assertIsNone(place.errand('try'))

    def test_the_runner_is_killed_again_and_again(self):
        """A runner of its own, killed for real at random moments, must still give one start and one result for each session."""
        w, rnd = self.world, random.Random(7)
        rounds, kills, took = int(os.environ.get('FORGE_BOX_ROUNDS', 5)), 0, []
        for n in range(rounds):
            fence = f'k{n}'
            w.start(fence, ['.5', 'commit'])
            began, starts = time.monotonic(), 0
            watch = subprocess.Popen(['docker', 'events', '--filter', f'container={w.place.agent(fence)}', '--filter', 'event=start', '--format', 'start'], stdout=subprocess.PIPE)
            while w.sessions[fence]['state'] != 'gone':
                self.assertLess(time.monotonic() - began, 90)
                child = os.fork()
                if not child:
                    try:                                    # the engine's side is saved, as its own store would be
                        for _ in range(50):
                            w.step()
                            (w.root / 'engine.new').write_text(json.dumps(w.sessions)); os.replace(w.root / 'engine.new', w.root / 'engine')
                            if w.sessions[fence]['state'] == 'gone':
                                break
                    finally:
                        os._exit(0)
                time.sleep(rnd.uniform(.05, 2.5))
                if os.waitpid(child, os.WNOHANG)[0] == 0:
                    os.kill(child, signal.SIGKILL); os.waitpid(child, 0); kills += 1
                if (w.root / 'engine').exists():
                    w.sessions = {**w.sessions, **json.loads((w.root / 'engine').read_text())}
            took.append(round(time.monotonic() - began, 1))
            time.sleep(.3); watch.terminate()
            starts = watch.communicate()[0].count(b'start')
            self.assertEqual(starts, 1, fence)
            self.assertEqual(w.outcome(fence)['status'], 'ok')
            self.assertIn('head', w.sessions[fence]['done']['result'])
        self.assertEqual(w.place.look(), {})
        print(f'{rounds} sessions, {kills} kills, seconds: {took}', file=sys.stderr)

    def test_how_long_a_session_takes_to_come_and_go(self):
        w = self.world
        for n in range(3):
            w.start(f't{n}', ['commit'])
            a = time.monotonic(); w.step(); b = time.monotonic()
            while w.place.look().get(f't{n}') != 'ended':
                time.sleep(.05)
            c = time.monotonic(); w.finish(f't{n}'); d = time.monotonic()
            print(f'to start {b - a:.1f} s, to run {c - b:.1f} s, to save and remove {d - c:.1f} s', file=sys.stderr)

