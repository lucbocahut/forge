#!/usr/bin/python3
"""Says how much power this Mac has: one small message of numbers to Forge, then it ends. It is copied to the Mac and started every two minutes.

    python3 -I reader.py FOLDER ACCOUNT [PORT]

FOLDER has the file `key`, which only the owner may read, and the reader keeps there how fast this Mac was at its best.
ACCOUNT is the one that GitHub's builds run in: only builds and simulators of others are somebody else's.
It needs no special rights, asks nothing, and does nothing with the answer. Only Python's own library, also that of an old Python.
"""
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

THEIRS = ('xcodebuild', 'launchd_sim')
MEMORY = 'sysctl', '-n', 'hw.memsize', 'kern.memorystatus_level'


def run(*command):
    try:
        return subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20, env={'LC_ALL': 'C', 'PATH': '/usr/bin:/bin:/usr/sbin:/sbin'}).stdout.decode('utf-8', 'replace')
    except (OSError, subprocess.SubprocessError):
        return ''


def battery(text):
    """`pmset -g batt` -> 0..1, or None without a battery."""
    found = re.search(r'InternalBattery.*?\b(\d{1,3})%', text)
    return min(int(found.group(1)), 100) / 100 if found else None


def charger(ac, batt):
    """`pmset -g ac` -> watts; 0: not connected; None: connected, and nobody says how strong it is."""
    found = re.search(r'^\s*Wattage\s*=\s*(\d{1,4})\s*W', ac, re.M)
    return int(found.group(1)) if found else None if "'AC Power'" in batt else 0


def used(text):
    """What the whole Mac uses, in watts, from `ioreg -rn AppleSmartBattery`. (`BatteryPower` there is of no use: a negative one is shown as a huge number.)"""
    found = re.search(r'"SystemLoad"\s*=\s*(\d+)', text)
    watts = int(found.group(1)) / 1000 if found else None
    return round(watts, 1) if watts is not None and 0 < watts < 1000 else None


def theirs(text, own):
    """`ps -axo uid=,comm=` -> how many app builds and simulators run in other accounts."""
    rows = (line.split(None, 1) for line in text.splitlines())
    return sum(1 for r in rows if len(r) == 2 and r[0] != str(own) and r[1].strip().rsplit('/', 1)[-1] in THEIRS)


def free(text):
    """`sysctl` with MEMORY -> GB that programs can still get. The second number is the percentage that `memory_pressure` shows."""
    found = re.match(r'(\d+)\n(\d{1,3})\n', text)
    return round(int(found.group(1)) / 2 ** 30 * min(int(found.group(2)), 100) / 100, 1) if found else None


def calculate():
    """The time of a tiny fixed calculation, in seconds of the processor: other programs do not make it longer, a processor that is held back does."""
    best = None
    for _ in range(5):
        start, x = time.process_time(), 1
        for i in range(150000):
            x = (x * 1103515245 + i) & 0xffffffff
        took = time.process_time() - start
        best = took if best is None else min(best, took)
    return best


def speed(took, file):
    """Compared with the best this Mac ever did: 1 is normal."""
    if not took or took <= 0:
        return None
    try:
        best = float(file.read_text())
    except (OSError, ValueError):
        best = took
    if not best > 0 or took <= best:
        best = took
        file.write_text(repr(best))
    return round(best / took, 3)


def send(said, port, key):
    ask = Request('http://127.0.0.1:%d/power' % port, json.dumps(said).encode(), {'Authorization': 'Bearer ' + key})
    build_opener(ProxyHandler({})).open(ask, timeout=20).close()


def main(folder, account, port='8793'):
    folder, batt = Path(folder), run('pmset', '-g', 'batt')
    if not batt:
        raise SystemExit('pmset does not answer.')            # better no word than a wrong one
    said = {'battery': battery(batt), 'charger_w': charger(run('pmset', '-g', 'ac'), batt), 'used_w': used(run('ioreg', '-rn', 'AppleSmartBattery')),
            'speed': speed(calculate(), folder / 'fastest'), 'theirs': theirs(run('ps', '-axo', 'uid=,comm='), pwd.getpwnam(account).pw_uid), 'free_gb': free(run(*MEMORY))}
    port, key = int(port), (folder / 'key').read_text().strip()
    try:
        try:
            send(said, port, key)
        except HTTPError as no:
            if no.code != 400:
                raise
            del said['free_gb']                              # a Forge from before this number refuses it
            send(said, port, key)
    except OSError as error:                                 # Forge or the tunnel is away: the next one comes in two minutes
        raise SystemExit('Forge did not take it: %s' % error)


if __name__ == '__main__':
    os.umask(0o077)
    main(*sys.argv[1:])
