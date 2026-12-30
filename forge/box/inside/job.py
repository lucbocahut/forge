"""The first program in a session's container. It prepares the code, runs the model program or the tests, and saves the outcome.

It belongs to the image and imports nothing from the repository. What it prints is only signs of life. The outcome is a
file in /work/home, which the model program's own sandbox hides from every command the model runs.
"""
import hashlib
import json
import os
from pathlib import Path
import runpy
import selectors
import shutil
import signal
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
CODES = {'ok': 0, 'failed': 1, 'red': 3, 'conflict': 4, 'refused': 5, 'late': 6, 'stopped': 7}
TAIL, BEAT, RESERVE = 2 * 1024**2, 2, 4 * 1024**2
ALONE = os.path.exists('/.dockerenv') and os.getppid() == 1    # Really in a container of its own, not in a test.


class Trouble(Exception):
    pass


class Job:
    def __init__(self, work, given):
        self.work, self.given, self.home = Path(work), Path(given), Path(work) / 'home'
        self.repository, self.stop, self.seen = self.work / 'repository', False, 0
        self.task = json.loads((self.given / 'assignment.json').read_text())
        self.env = {'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': str(self.home), 'LANG': 'C.UTF-8', 'GIT_TERMINAL_PROMPT': '0',
                    'GIT_CONFIG_GLOBAL': str(HERE / 'gitconfig'), 'GIT_CONFIG_NOSYSTEM': '1', **self.task.get('environment', {})}

    def git(self, *args, check=True, **more):
        done = subprocess.run(['git', '-C', str(self.repository), *args], env={**self.env, **more}, capture_output=True, text=True, timeout=300)
        if check and done.returncode:
            raise Trouble(f'git {args[0]} did not work: {done.stderr[-300:]}')
        return done.stdout.strip() if check else done

    # ---- the code

    def checkout(self):
        """The commits come in as one read-only file. There is no way from here to a Git server."""
        task, bundle = self.task, self.given / 'source.bundle'
        if not bundle.exists():
            self.repository.mkdir(exist_ok=True)
            return
        subprocess.run(['git', 'init', '-q', str(self.repository)], env=self.env, check=True, timeout=60)
        self.git('-c', 'protocol.file.allow=always', 'fetch', '-q', str(bundle), 'refs/forge/in/*:refs/forge/in/*')
        self.git('checkout', '-q', '--detach', task['base'])
        kept = self.given / 'kept.bundle'
        if kept.exists():                                    # a shortcut only: without it the work starts from the commit again
            try:
                self.git('-c', 'protocol.file.allow=always', 'fetch', '-q', str(kept), 'refs/forge/kept/*:refs/forge/kept/*')
                self.git('checkout', '-q', '--detach', 'refs/forge/kept/files~1')
                self.git('read-tree', '-u', '--reset', 'refs/forge/kept/files')
                self.git('reset', '-q', '--mixed', 'refs/forge/kept/files~1')
            except Trouble:
                self.git('checkout', '-q', '-f', '--detach', task['base'])
                self.git('clean', '-qfd')
        if task.get('code') == 'write':
            self.git('checkout', '-q', '-B', 'work')
            for name in ('user.name', 'user.email'):         # in the checkout itself: Claude Code hides our own Git settings from the commands it runs
                self.git('config', name, self.git('config', '--get', name))
        if task.get('merge'):
            done = self.git('merge', '-q', '--no-edit', task['merge'], check=False)
            if done.returncode:
                self.git('merge', '--abort', check=False)
                return 'conflict'

    def unpack(self):
        """Ready packages, when this code asks for exactly these. The copy is this session's own; what it does to it stays here."""
        ready, pack = self.task.get('ready'), self.given / 'ready.tar'
        if not ready or not pack.exists():
            return False
        lock, folder = self.repository / ready['lock'], self.repository / ready['folder']
        if not lock.is_file() or lock.is_symlink() or hashlib.sha256(lock.read_bytes()).hexdigest() != ready['number'] or folder.exists() or folder.is_symlink():
            return False
        if self.task.get('program') and pack.stat().st_size * 2 > shutil.disk_usage(self.work).free:
            return False                                       # an agent needs room to work more than it needs these
        if subprocess.run(['tar', '-xf', str(pack), '-C', str(folder.parent)], env=self.env, capture_output=True).returncode:
            shutil.rmtree(folder, ignore_errors=True)
            return False
        with open(self.repository / '.git/info/exclude', 'a') as stream:
            stream.write('/' + ready['folder'] + '\n')
        return True

    def save_work(self):
        """The commits, and what was not committed yet, in one file. The host decides what becomes of it."""
        if self.task.get('code') != 'write' or not (self.repository / '.git').is_dir():
            return None
        head = self.git('rev-parse', 'HEAD')
        index = str(self.home / 'index')
        self.git('read-tree', 'HEAD', GIT_INDEX_FILE=index)
        self.git('add', '-A', GIT_INDEX_FILE=index)
        files = self.git('commit-tree', self.git('write-tree', GIT_INDEX_FILE=index), '-p', head, '-m', 'files not committed yet')
        self.git('update-ref', 'refs/forge/kept/head', head)
        self.git('update-ref', 'refs/forge/kept/files', files)
        self.git('bundle', 'create', '-q', str(self.home / 'output.bundle'), 'refs/forge/kept/head', 'refs/forge/kept/files', '^' + self.task['base'])
        return head

    # ---- one program, watched

    def run(self, argv, text='', env=None, cwd=None):
        """-> (exit code or 'late' or 'stopped', the last part of its output)"""
        with open(self.home / 'said', 'w+b') as source:
            source.write(text.encode()); source.seek(0)
            child = subprocess.Popen(argv, stdin=source, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=cwd or self.repository,
                                     env=env or self.env, start_new_session=True, close_fds=True)
        tail, beat, why = b'', 0, None
        os.set_blocking(child.stdout.fileno(), False)
        with selectors.DefaultSelector() as wait:
            wait.register(child.stdout, selectors.EVENT_READ)
            while child.poll() is None and not why:
                if wait.select(.2):
                    block = child.stdout.read(65536) or b''
                    if not block:
                        time.sleep(.1)
                    self.seen += len(block)
                    tail = (tail + block)[-TAIL:]
                if time.monotonic() - beat > BEAT:
                    beat = time.monotonic()
                    print(json.dumps({'alive': time.time(), 'said': self.seen, **self.used()}), flush=True)
                why = 'stopped' if self.stop else 'late' if time.time() > self.task['deadline'] else None
        if why:
            self.end(child)
        try:
            os.killpg(child.pid, signal.SIGKILL)               # whatever it left behind
        except (ProcessLookupError, PermissionError):
            pass
        child.wait()
        while block := child.stdout.read(65536):
            self.seen += len(block)
            tail = (tail + block)[-TAIL:]
            if self.seen > 1024**3:
                break
        self.alone()
        return why or child.returncode, tail

    def end(self, child):
        for sign, seconds in ((signal.SIGTERM, self.task.get('grace', 10)), (signal.SIGKILL, 5)):
            try:
                os.killpg(child.pid, sign)
                child.wait(seconds)
                return
            except ProcessLookupError:
                return
            except subprocess.TimeoutExpired:
                pass

    @staticmethod
    def alone():
        """Nothing may change the outcome after this program has read it."""
        if ALONE:
            for name in os.listdir('/proc'):
                if name.isdigit() and int(name) not in (1, os.getpid()):
                    try:
                        os.kill(int(name), signal.SIGKILL)
                    except OSError:
                        pass

    def used(self):
        """What this container used, as the kernel counts it."""
        out = {}
        try:
            out['memory'] = int(Path('/sys/fs/cgroup/memory.peak').read_text())
            out['processor'] = int(Path('/sys/fs/cgroup/cpu.stat').read_text().split()[1]) / 1e6
        except (OSError, ValueError, IndexError):
            pass
        disk = os.statvfs(self.work)
        return {**out, 'disk': (disk.f_blocks - disk.f_bfree) * disk.f_frsize}

    # ---- from start to outcome

    def go(self):
        login = self.work / 'login.json'
        secret = json.loads(login.read_text()) if login.exists() else {}
        login.unlink(missing_ok=True)
        self.home.mkdir(mode=0o700, exist_ok=True)
        (self.home / 'reserve').write_bytes(b'\0' * RESERVE)    # so that a full disk can still say so
        if self.checkout() == 'conflict':
            return {'status': 'conflict'}
        unpacked = self.unpack()
        if not self.task.get('program'):
            code, tail = self.run(['bash', '-c', self.task['test']])
            said = tail[-8000:].decode(errors='replace') + ('\nIt was still running when its time was up.' if code == 'late' else '')
            return {'status': code if code in ('late', 'stopped') else 'red' if code else 'ok', 'ready': unpacked, 'said': said}
        program = runpy.run_path(str(HERE / (self.task['program'] + '.py')))
        kept = program['restore'](self, self.given / 'conversation') if self.task.get('conversation') else None
        argv, text, env, cwd = program['command'](self, secret, kept)
        code, tail = self.run(argv, text, env, cwd)
        out = {'status': code} if code in ('late', 'stopped') else program['outcome'](self, code, tail)
        try:
            out['conversation'] = program['conversation'](self)
        except OSError:                                        # no room for it: that costs the conversation, not the report
            out['conversation'] = None
        out.update(continued=bool(kept), ready=unpacked)
        return out

    def finish(self, out):
        (self.home / 'reserve').unlink(missing_ok=True)
        try:
            out['head'] = self.save_work()
        except (Trouble, OSError, subprocess.SubprocessError) as error:
            out.update(head=None, status='failed' if out['status'] == 'ok' else out['status'], why=f'Its work could not be saved: {error}'[:600])
        out.update(fence=self.task['fence'], used=self.used())
        raw = json.dumps(out)
        if len(raw) > 128 * 1024:
            out = {'status': 'failed', 'why': 'Its answer was too long.', 'fence': self.task['fence'], 'head': out['head'], 'used': out['used']}
            raw = json.dumps(out)
        (self.home / 'outcome.tmp').write_text(raw)
        os.replace(self.home / 'outcome.tmp', self.home / 'outcome.json')
        return CODES[out['status']]


def main(work='/work', given='/run/forge-input'):
    job = Job(work, given)

    def stop(*_):
        job.stop = True
    signal.signal(signal.SIGTERM, stop)
    try:
        out = job.go()
    except Exception as error:                                 # said in the outcome, never in the open
        out = {'status': 'failed', 'why': f'It could not run: {type(error).__name__}: {error}'[:600]}
    return job.finish(out)


if __name__ == '__main__':
    raise SystemExit(main(*sys.argv[1:]))
