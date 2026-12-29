#!/usr/bin/python3
"""with-database postgres redis mongodb -- command: fresh, empty databases for one command, gone afterwards."""
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time

PORTS = {'postgres': 5432, 'redis': 6379, 'mongodb': 27017}
ADDRESS = {'postgres': ('DATABASE_URL', 'postgresql://agent@127.0.0.1:5432/postgres'),
           'redis': ('REDIS_URL', 'redis://127.0.0.1:6379/0'),
           'mongodb': ('MONGODB_URI', 'mongodb://127.0.0.1:27017/agent')}


def command(name, data):
    if name == 'postgres':
        subprocess.run(['initdb', '-D', data, '-U', 'agent', '-A', 'trust', '--no-locale', '-E', 'UTF8'],
                       check=True, stdout=subprocess.DEVNULL)
        return ['postgres', '-D', data, '-h', '127.0.0.1', '-p', '5432', '-k', data]
    if name == 'redis':
        return ['redis-server', '--bind', '127.0.0.1', '--port', '6379', '--save', '', '--appendonly', 'no', '--dir', data]
    return ['mongod', '--bind_ip', '127.0.0.1', '--port', '27017', '--dbpath', data,
            '--wiredTigerCacheSizeGB', '0.25', '--nounixsocket']


def main(argv):
    if '--' not in argv or not argv[:argv.index('--')] or not argv[argv.index('--') + 1:]:
        sys.exit(__doc__)
    split = argv.index('--')
    names, run = argv[:split], argv[split + 1:]
    if set(names) - set(PORTS):
        sys.exit('known databases: ' + ', '.join(PORTS))
    environment, running = dict(os.environ), []
    with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR', '/work')) as folder:
        try:
            for name in names:
                data = Path(folder, name)
                data.mkdir(mode=0o700)
                with open(Path(folder, name + '.log'), 'w') as log:
                    process = subprocess.Popen(command(name, str(data)), stdout=log, stderr=log, start_new_session=True)
                running.append(process)
                until = time.monotonic() + 30
                while True:
                    if process.poll() is not None or time.monotonic() > until:
                        sys.exit(f'{name} did not start: ' + Path(folder, name + '.log').read_text()[-2000:])
                    try:
                        socket.create_connection(('127.0.0.1', PORTS[name]), timeout=.2).close()
                        break
                    except OSError:
                        time.sleep(.05)
                environment.update([ADDRESS[name]])
            return subprocess.run(run, env=environment).returncode
        finally:
            for process in reversed(running):
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                    process.wait(10)
                except ProcessLookupError:
                    pass
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
