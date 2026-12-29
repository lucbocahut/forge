"""Prove that a capability really works in an image, and write down what this machine offers.

The proof runs the way an agent does: no internet, no special rights, nothing writable but its own work folder.
"""
import argparse
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import tempfile
import time

from .build import ORDER, docker, on_a_mac, plan, versions
from .capabilities import CONNECTED, Offer, dump
from .files import read

# The same limits as forge/box/boundary.py gives an agent.
LIMITS = ('--rm', '--network', 'none', '--read-only', '--user', '1000:1000', '--cap-drop', 'ALL', '--ipc', 'private', '--init',
          '--security-opt', 'no-new-privileges', '--pids-limit', '512', '--memory', '2g', '--memory-swap', '2g', '--env', 'HOME=/work/home',
          '--tmpfs', '/work:rw,exec,nosuid,nodev,size=1g,uid=1000,gid=1000,mode=0700',
          '--tmpfs', '/tmp:rw,nosuid,nodev,size=256m')


def prove(name, image, run=docker, extra=()):
    """The seconds a passed proof took, or an error with what went wrong."""
    began = time.monotonic()
    done = run('run', *LIMITS, *extra, image, '/opt/forge/proofs/' + name, timeout=180)
    if done.returncode or not done.stdout.endswith('proof-ok\n'):
        raise RuntimeError(f'{name}: ' + (done.stdout + done.stderr)[-3000:])
    return round(time.monotonic() - began, 1)


def prove_code(image, run=docker):
    """Not a layer but a promise of the runner: code handed over read-only stays unchanged."""
    with tempfile.TemporaryDirectory() as folder:
        code = Path(folder, 'code')
        code.mkdir()
        (code / 'file.txt').write_text('original\n')
        git = ('git', '-C', str(code), '-c', 'user.name=proof', '-c', 'user.email=proof@example.invalid')
        for step in (('init', '-q'), ('add', '.'), ('commit', '-qm', 'start')):
            subprocess.run((*git, *step), check=True)
        # Everyone may write according to the file system, so only the read-only mount can stop it.
        subprocess.run(('chmod', '-R', 'a+rwX', folder), check=True)
        return prove('code', image, run, ('--volume', f'{code}:/code:ro'))


def offers(agents, run=docker, now=lambda: datetime.now(timezone.utc)):
    found, seconds, today = {}, {}, versions()
    for agent in agents.values():
        if on_a_mac(agent):
            continue
        image = plan(agent)[-1][0]
        if ('program', image) not in seconds:          # every image: the model program with its rules
            seconds['program', image] = prove('program', image, run)
        for name in agent.needs:
            if name in ORDER and (name, image) not in seconds:
                seconds[name, image] = prove(name, image, run)
                found[name] = Offer(name, 'image', today[name], today[name], now().isoformat(timespec='seconds'))
    return found, seconds


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    agents = read(parser.parse_args().folder, known=(*ORDER, *CONNECTED))
    found, seconds = offers(agents)
    for (name, image), took in seconds.items():
        print(name, image, took)
    print('code', prove_code(plan(next(iter(agents.values())))[0][0]))
    print(dump(found))


if __name__ == '__main__':
    main()
