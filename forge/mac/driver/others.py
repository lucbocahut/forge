"""Whether an app build has to wait for those of other accounts on this Mac. Runs as a step of the Mac build of a project, and in the workshop.

There is room for both unless power or memory is short: the rule is in forge/machines/power.py. One commit waits in any case: one that
failed beside somebody else's simulator is built once more alone. The workflow wrote that down in the file `forge-alone`, see docs/mac.md.
"""
import os
from pathlib import Path
import subprocess
import sys
import time

sys.path[:0] = [str(Path(__file__).resolve().parents[3])]
from forge.mac import reader
from forge.machines import power

PS = ['/bin/ps', '-axo', 'uid=,ucomm=']
LONGEST, LOOK = 15 * 60, 15


def programs():
    """[(account, program)] of all app builds and simulators."""
    lines = (line.split() for line in subprocess.run(PS, stdout=subprocess.PIPE, universal_newlines=True, timeout=30).stdout.splitlines())
    return [(int(x[0]), x[1]) for x in lines if len(x) == 2 and x[1] in reader.THEIRS]


def anybody():
    return any(uid != os.getuid() for uid, _ in programs())


def short(folder):
    """`folder` keeps how fast this Mac was at its best."""
    speed = reader.speed(reader.calculate(), Path(folder) / 'forge-fastest')
    return power.short(reader.free(reader.run(*reader.MEMORY)), reader.battery(reader.run('pmset', '-g', 'batt')), speed is not None and speed < power.HELD)


def main():
    folder, head = Path(os.environ['RUNNER_WORKSPACE']), os.environ.get('FORGE_HEAD', '')
    note = folder / 'forge-alone'                      # beside the checkout, so it is still there for the next build
    alone, begun = bool(head) and note.is_file() and note.read_text().strip() == head, time.monotonic()
    while anybody() and (alone or short(folder)):
        if time.monotonic() - begun > LONGEST:
            return print('Somebody else still builds an app. This build goes on beside it.')
        time.sleep(LOOK)
    if alone:
        note.unlink()
    print(f'Waited {(time.monotonic() - begun) / 60:.0f} minutes for others.' + (' Somebody else builds an app too, and there is room for both.' if anybody() else ''))


if __name__ == '__main__':
    main()
