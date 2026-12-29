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
