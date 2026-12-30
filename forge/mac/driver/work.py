"""Runs in the workshop job of a project, on the Mac. Asks Forge for one action after the other: which files the builder has now, a build,
a test. The commands stand in the project's workflow on its main branch and here; Forge only says which files, and which tests by name.

Everything that touches the project's code goes through `Checkout`, so that it can move to an account of its own.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[3])]
import look
from forge.mac.phones import Mac, Over, Phones

XCODEBUILD, XCRUN, PS = ['/usr/bin/xcodebuild'], ['/usr/bin/xcrun'], ['/bin/ps', '-axo', 'uid=,ucomm=']
LONGEST = 85 * 60
SLOWEST, START = 28 * 60, 4 * 60
UNUSED = 2 * 60                    # seconds until the simulator is turned off
LEAVING = 15                       # seconds that the one before may take to end
SILENT, BEAT = 60, 10
SAID = 2 * 1024 * 1024 - 1000
UDID = re.compile('[0-9A-F]{8}(-[0-9A-F]{4}){3}-[0-9A-F]{12}')
TEST = re.compile(r'[A-Za-z_]\w*(/[A-Za-z_]\w*(/[A-Za-z_]\w*(\(\))?)?)?', re.A)


class Trouble(Exception):
    """It could not be built. One sentence, as if a compiler had said it."""


class Busy(Exception):
    """The Mac's one simulator is in use."""


class Closed(Exception):
    """The app is not open. One sentence why."""


def number(raw):
    return hashlib.sha1(b'blob %d\0' % len(raw) + raw, usedforsecurity=False).hexdigest()


class Checkout:
    """The project's files, and the programs that run with them. No link is followed on the way to a file."""

    def __init__(self, place, temp):
        self.place, self.temp, self.root = Path(place), Path(temp), os.open(place, os.O_RDONLY | os.O_DIRECTORY)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(('ACTIONS_', 'FORGE_')) and k != 'GITHUB_TOKEN'}
        out = subprocess.run(['/usr/bin/git', 'ls-files', '-z'], cwd=place, capture_output=True, check=True).stdout.decode()
        self.known = {p for p in out.split('\0') if p and not p.startswith('.github/')}

    def folder(self, path, make=False):
        """An open folder around this path. The caller closes it."""
        here = os.dup(self.root)
        for part in path.split('/')[:-1]:
            try:
                if make:
                    try:
                        os.mkdir(part, dir_fd=here)
                    except FileExistsError:
                        pass
                below = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=here)
            finally:
                os.close(here)
            here = below
        return here

    def read(self, path):
        try:
            here = self.folder(path)
        except OSError:
            return None
        try:
            with os.fdopen(os.open(path.split('/')[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=here), 'rb') as stream:
                return stream.read() if stat.S_ISREG(os.fstat(stream.fileno()).st_mode) else None
        except OSError:
            return None
        finally:
            os.close(here)

    def remove(self, path):
        """A file, and the folders that are empty then. A link of the project stays."""
        try:
            here, name = self.folder(path), path.split('/')[-1]
        except OSError:
            return
        try:
            if stat.S_ISREG(os.stat(name, dir_fd=here, follow_symlinks=False).st_mode):
                os.unlink(name, dir_fd=here)
        except OSError:
            return
        finally:
            os.close(here)
        above = path.rpartition('/')[0]
        while above:
            try:
                around = self.folder(above)
                try:
                    os.rmdir(above.split('/')[-1], dir_fd=around)
                finally:
                    os.close(around)
            except OSError:
                return
            above = above.rpartition('/')[0]

    def write(self, path, raw, runs):
        name = path.split('/')[-1]
        try:
            here = self.folder(path, make=True)
            try:
                new = f'.forge-{os.getpid()}'
                with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o755 if runs else 0o644, dir_fd=here), 'wb') as stream:
                    stream.write(raw)
                os.replace(new, name, src_dir_fd=here, dst_dir_fd=here)
            finally:
                os.close(here)
        except OSError as error:
            raise Trouble(f'{path} could not be written: {error.strerror}') from None

    def runs(self, path):
        try:
            here = self.folder(path)
            try:
                return bool(os.stat(path.split('/')[-1], dir_fd=here, follow_symlinks=False).st_mode & 0o100)
            finally:
                os.close(here)
        except OSError:
            return False

    def has(self):
        """What is there now -> {number: path}. Looked at anew each time: a build may change files too."""
        out = {}
        for path in self.known:
            raw = self.read(path)
            if raw is not None:
                out[number(raw)] = path
        return out

    def become(self, files, fetch):
        """Exactly these files. What a build made beside them stays, so the next one is fast."""
        there, new = self.has(), {}
        now = {path: one for one, path in there.items()}
        for path, (one, runs) in files.items():
            if now.get(path) != one and ((raw := self.read(path)) is None or number(raw) != one) or self.runs(path) != runs:
                raw = self.read(there[one]) if one in there else fetch(one)
                if raw is None or number(raw) != one:
                    raise Trouble(f'{path} did not arrive')
                new[path] = raw, runs
        for path in self.known - set(files):
            self.remove(path)
        for path, (raw, runs) in new.items():
            self.write(path, raw, runs)
        self.known |= set(files)

    def run(self, argv, seconds, each):
        """-> (its number, None when it took too long; the end of what it said)"""
        with open(self.temp / 'forge-said', 'w+b') as said:
            code = look.run(argv, seconds, each, env=self.env, cwd=self.place, stdout=said, stderr=subprocess.STDOUT)
            size = said.seek(0, 2)
            said.seek(max(0, size - SAID))
            return code, said.read().decode(errors='replace')


class Screen(Phones):
    """The app, open in the simulator, with the same driver as Pixel's (Phone.swift). It asks this job for its next action, as it would
    ask Forge. So there is one connection to Forge, and Forge looks at whatever comes back."""

    def __init__(self, checkout):
        super().__init__(checkout.temp / 'forge-screen', None, lambda _: ('', '', 0))
        self.checkout, self.file, self.built, self.child, self.phone = checkout, checkout.temp / 'forge-screen.key', None, None, None
        self.server, self.dark, self.why = Mac([self], 0), False, 'You have not opened it since the last test.'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def read(self, phone, said):
        return said

    def open(self, simulator, app, each):
        self.shut('')
        base = look.driver(simulator, self.checkout.temp / 'forge-phone')
        if not self.built and self.checkout.run([*XCODEBUILD, *base, '-jobs', '4', 'build-for-testing'], 280, each)[0] != 0:
            raise Closed('The program that uses it could not be built.')
        self.built = True
        if self.checkout.run([*XCRUN, 'simctl', 'install', simulator, str(app)], 240, each)[0] != 0:
            raise Closed('It could not be put on the simulator.')
        key = self.hello(None)
        self.phone = self.all[-1]
        self.phone.fence = 'here'
        try:
            about = look.started(app, self.server.server_port, key, self.file)
        except Exception:                                      # the Info.plist is the builder's
            look.forget(self.file)
            self.close(self.phone, 'over')
            raise Closed('Its Info.plist cannot be read.') from None
        self.child = subprocess.Popen([*XCODEBUILD, *base, '-parallel-testing-enabled', 'NO', 'test-without-building'], start_new_session=True, env={**self.checkout.env, **about},
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        threading.Thread(target=self.watch, args=(self.child, simulator), daemon=True).start()
        end = time.monotonic() + START
        while not self.phone.there:
            if self.child.poll() is not None or time.monotonic() > end:
                self.shut('It did not start.')
                raise Closed(self.why)
            each()
            time.sleep(.1)

    def watch(self, child, simulator):
        while child.poll() is None:
            look.darken(simulator, self.file, self.checkout.env, XCRUN)
            time.sleep(.2)

    def do(self, todo):
        if not self.child:
            raise Closed(self.why)
        self.dark = self.dark or todo['act'] == 'dark'
        try:
            return self.act('here', {k: v for k, v in todo.items() if k != 'n'})
        except Over:
            self.shut('It was open for a long time, or its simulator stopped.')
            raise Closed(self.why) from None

    def shut(self, why):
        """The driver ends by itself when it is told so. If not, it is ended."""
        self.why = why or self.why
        if self.child:
            self.close(self.phone, 'over')
            try:
                self.child.wait(10)
            except subprocess.TimeoutExpired:
                pass
            try:
                os.killpg(self.child.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            self.child.wait()
            self.child, self.all = None, []
            look.forget(self.file)


class Simulator:
    """One of its own. It is there from the first build, starts at the first test or look, and is off when nobody needs it."""

    def __init__(self, device, checkout):
        self.device, self.checkout, self.udid, self.on, self.used = device, checkout, None, False, 0
        self.screen = Screen(checkout)

    def simctl(self, *argv, seconds=60):
        return subprocess.run([*XCRUN, 'simctl', *argv], env=self.checkout.env, capture_output=True, text=True, timeout=seconds)

    def there(self):
        if not self.udid:
            said = self.simctl('create', 'forge-workshop', self.device, seconds=120).stdout.split()
            if not said or not UDID.fullmatch(said[-1]):
                raise Trouble('Unable to find a device matching the one in the workflow')
            self.udid = said[-1]
        return self.udid

    def start(self, each):
        if self.screen.dark:                                   # a simulator that was dark once does not come back to light: the next one is new
            self.stop('')
        if not self.on:
            end = time.monotonic() + LEAVING
            while self.taken():                                # the last one takes a moment to end
                if time.monotonic() > end:
                    raise Busy
                each()
                time.sleep(.5)
            self.on = True
            if self.checkout.run([*XCRUN, 'simctl', 'bootstatus', self.there(), '-b'], START, each)[0]:
                raise Trouble('Unable to boot the simulator')
        self.used = time.monotonic()

    def taken(self):
        """Whether any simulator is on, whoever has it, or somebody else builds."""
        lines = [line.split() for line in subprocess.run(PS, capture_output=True, text=True, timeout=30).stdout.splitlines()]
        return any(line[1:] == ['launchd_sim'] or line[1:] == ['xcodebuild'] and line[0] != str(os.getuid()) for line in lines)

    def rest(self):
        if self.on and time.monotonic() - self.used > UNUSED:
            self.stop('Nobody used it for two minutes, so the simulator was turned off.')

    def stop(self, why):
        if self.on:
            try:
                self.screen.shut(why)
            finally:
                self.on = False
                self.simctl('shutdown', self.udid)
        if self.screen.dark:
            self.screen.dark = False
            self.delete()

    def delete(self):
        if self.udid:
            udid, self.udid = self.udid, None
            self.simctl('delete', udid)

    def end(self):
        try:
            self.stop('')
        finally:
            self.delete()
            self.screen.server.shutdown(), self.screen.server.server_close()


class Workshop:
    def __init__(self, port, key, checkout, given):
        self.port, self.key, self.checkout, self.given = port, key, checkout, given
        self.simulator, self.files, self.prepared, self.heard = Simulator(given['device'], checkout), None, None, time.monotonic()
        self.beat = 0

    def post(self, path, value, seconds=60):
        """-> (status, content). Forge may be away for a minute."""
        request = Request(f'http://127.0.0.1:{self.port}{path}', data=json.dumps(value).encode(), headers={'Authorization': 'Bearer ' + self.key})
        while True:
            try:
                with look.LOCAL.open(request, timeout=seconds) as answer:
                    got = answer.status, answer.read()
                self.heard = time.monotonic()
                return got
            except HTTPError as no:
                return no.code, b''
            except OSError:
                if time.monotonic() - self.heard > SILENT:
                    raise look.Enough('Forge is away.') from None
                time.sleep(2)

    def alive(self):
        """Now and then while something runs. When Forge does not want it any more, it ends."""
        if time.monotonic() - self.beat > BEAT:
            self.beat = time.monotonic()
            if self.post('/alive', {}, 10)[0] != 204:
                raise look.Enough('Forge ended it.')

    def fetch(self, one):
        self.alive()
        status, raw = self.post('/file', {'file': one})
        return raw if status == 200 else None

    def serve(self):
        said, end = {'n': 0}, time.monotonic() + LONGEST
        while time.monotonic() < end:
            status, raw = self.post('/next', said)
            said = {'n': 0}
            if status == 200:
                said = self.do(json.loads(raw))
            elif status != 204:
                return
            self.simulator.rest()

    def do(self, todo):
        if todo['act'] == 'files':
            self.files = todo['files']
            return {'n': todo['n'], 'lacks': sorted({one for one, _ in self.files.values()} - set(self.checkout.has()))}
        if todo['act'] not in ('build', 'test', 'open'):
            return {'n': todo['n'], **self.look(todo)}
        began, more = time.monotonic(), {}
        try:
            self.checkout.become(self.files, self.fetch)
            code, said = self.test(todo['only']) if todo['act'] == 'test' else self.build()
            if todo['act'] == 'open' and code == 0:
                more, said = self.open(), ''
        except Busy:
            return {'n': todo['n'], 'busy': True}
        except Trouble as why:
            code, said = 1, f'error: {why}'
        if code is None:
            code, said = 1, said + '\nerror: It took too long and was ended.'
        return {'n': todo['n'], 'code': code, 'said': said, 'seconds': round(time.monotonic() - began, 1), **more}

    def xcodebuild(self, *more):
        return self.checkout.run([*XCODEBUILD, *self.given['project'], '-scheme', self.given['scheme'], '-destination', f'platform=iOS Simulator,id={self.simulator.there()}',
                                  '-derivedDataPath', str(self.checkout.temp / 'forge-derived'), '-jobs', '4', 'CODE_SIGNING_ALLOWED=NO', *more], SLOWEST, self.alive)

    def build(self):
        about = [f'{p} {one}' for p, (one, _) in sorted(self.files.items()) if any(p == x or p.startswith(x.rstrip('/') + '/') for x in self.given['sources'])]
        if self.given['prepare'] and (not self.given['sources'] or about != self.prepared):
            code, said = self.checkout.run(['/bin/bash', '-euo', 'pipefail', '-c', self.given['prepare']], SLOWEST, self.alive)
            if code != 0:
                return code, said
            self.prepared = about
        if self.given['each']:
            code, said = self.checkout.run(['/bin/bash', '-euo', 'pipefail', '-c', self.given['each']], SLOWEST, self.alive)
            if code != 0:
                return code, said
        return self.xcodebuild('-quiet', 'build-for-testing')

    def test(self, only):
        if not all(TEST.fullmatch(t) for t in only):
            raise Trouble('These are no names of tests')
        code, said = self.build()
        if code != 0:
            return code, said
        self.simulator.start(self.alive)
        self.simulator.screen.shut('A test ran since.')
        try:
            # Without the third one, a test that fails takes a minute longer: Xcode then gathers what nobody reads here.
            return self.xcodebuild('-parallel-testing-enabled', 'NO', '-collect-test-diagnostics', 'never', *('-only-testing:' + t for t in only), 'test-without-building')
        finally:
            self.simulator.used = time.monotonic()

    def app(self):
        """The one that the last build made."""
        found = [f for f in (self.checkout.temp / 'forge-derived/Build/Products').glob('*-iphonesimulator/*.app')
                 if not f.name.endswith('-Runner.app') and self.given['app'] in ('', f.name) and f.is_dir() and not f.is_symlink()]
        if len(found) != 1:
            raise Closed('The workflow has to say which app it is.' if found else 'The build made no app.')
        return found[0]

    def open(self):
        try:
            app = self.app()
            self.simulator.start(self.alive)
            self.simulator.screen.open(self.simulator.udid, app, self.alive)
        except Closed as why:
            return {'closed': str(why)}
        finally:
            self.simulator.used = time.monotonic()
        return self.look({'act': 'look'})

    def look(self, todo):
        try:
            return {'seen': self.simulator.screen.do(todo)}
        except Closed as why:
            return {'closed': str(why)}
        finally:
            self.simulator.used = time.monotonic()


def main():
    given = {name: os.environ.get('FORGE_' + name.upper(), '') for name in ('port', 'project', 'scheme', 'device', 'app', 'prepare', 'sources', 'each')}
    place = Path(os.environ['GITHUB_WORKSPACE'])
    kind = {'.xcodeproj': '-project', '.xcworkspace': '-workspace'}.get(Path(given['project']).suffix)
    if not re.fullmatch(r'\d{4,5}', given['port']) or not kind or not given['scheme'] or given['scheme'].startswith('-') or not given['device']:
        raise look.Enough('The workflow does not say what to build.')
    given.update(project=[kind, given['project']], sources=given['sources'].split())
    key = look.hello(given['port'], look.paper())
    shop = Workshop(given['port'], key, Checkout(place, os.environ['RUNNER_TEMP']), given)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0)), signal.signal(signal.SIGINT, lambda *_: sys.exit(0))
    print('A builder may use this Mac now.', flush=True)
    try:
        shop.serve()
    finally:
        shop.simulator.end()
        print('The workshop is over.')


if __name__ == '__main__':
    try:
        main()
    except look.Enough as why:
        print(why)
    except Exception as error:
        print(f'The workshop could not go on: {type(error).__name__}.')       # its words could hold more than belongs in a log
        sys.exit(1)
