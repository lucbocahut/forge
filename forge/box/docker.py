"""The container program, with a fixed address, a clean environment, and an end to every answer."""
import os
import selectors
import subprocess
import tempfile
import time


class Unclear(RuntimeError):
    """Nobody knows whether it happened. The next pass looks again; nothing is taken for gone."""


class Docker:
    def __init__(self, socket='/run/docker.sock', program='docker'):
        self.socket, self.program = socket, program

    def __call__(self, args, *, input=None, timeout=30, limit=4 * 1024**2, check=True):
        """-> what it printed, as bytes. With check=False: None when it refused."""
        env = {k: os.environ[k] for k in ('PATH', 'HOME') if k in os.environ}     # no contexts, logins or loader settings
        with tempfile.TemporaryFile() as source:
            source.write(input or b''); source.seek(0)
            try:
                child = subprocess.Popen([self.program, '--host', 'unix://' + self.socket, *args], stdin=source, stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT if args[0] == 'logs' else subprocess.DEVNULL, env=env, close_fds=True)
            except OSError:
                raise Unclear('the container program does not start') from None
            out, end = bytearray(), time.monotonic() + timeout
            try:
                with selectors.DefaultSelector() as wait:
                    wait.register(child.stdout, selectors.EVENT_READ)
                    while True:
                        if not wait.select(max(0, end - time.monotonic())):
                            raise Unclear(f'docker {args[0]} took too long')
                        block = os.read(child.stdout.fileno(), 65536)
                        if not block:
                            break
                        out += block
                        if len(out) > limit:
                            raise Unclear(f'docker {args[0]} said too much')
                code = child.wait(max(.1, end - time.monotonic()))
            except subprocess.TimeoutExpired:
                raise Unclear(f'docker {args[0]} took too long') from None
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait()
                child.stdout.close()
        if code:
            if check:
                raise Unclear('docker ' + ' '.join(args[:2] if args[0] in ('network', 'volume', 'container') else args[:1]) + ' did not work')
            return None
        return bytes(out)

    def child(self, args):
        return subprocess.Popen([self.program, '--host', 'unix://' + self.socket, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env={k: os.environ[k] for k in ('PATH', 'HOME') if k in os.environ}, close_fds=True)

    def lines(self, args, seconds):
        """Each line as it comes, until the time is over."""
        child, end, rest = self.child(args), time.monotonic() + seconds, b''
        try:
            with selectors.DefaultSelector() as wait:
                wait.register(child.stdout, selectors.EVENT_READ)
                while wait.select(max(0, end - time.monotonic())):
                    block = os.read(child.stdout.fileno(), 65536)
                    if not block:
                        return
                    *whole, rest = (rest + block).split(b'\n')
                    yield from whole
                    rest = rest[-4096:]
        finally:
            child.kill(); child.wait(); child.stdout.close()

    def save(self, args, path, limit, seconds):
        """What it prints, into a new file. True when it was complete and not too big."""
        child, end, size = self.child(args), time.monotonic() + seconds, 0
        try:
            with open(path, 'xb') as target, selectors.DefaultSelector() as wait:
                wait.register(child.stdout, selectors.EVENT_READ)
                while wait.select(max(0, end - time.monotonic())):
                    block = os.read(child.stdout.fileno(), 1024**2)
                    if not block:
                        target.flush(); os.fsync(target.fileno())
                        return child.wait(10) == 0 and size > 0
                    size += len(block)
                    if size > limit:
                        return False
                    target.write(block)
            return False
        except subprocess.TimeoutExpired:
            return False
        finally:
            child.kill(); child.wait(); child.stdout.close()
