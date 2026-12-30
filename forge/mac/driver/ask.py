"""Runs in the Mac build of a project, before anything is built. Asks Forge whether this commit is still needed. Only a clear no counts:
then the other steps of the job are left out. In every other case, also when Forge is away, it says nothing and the build goes on."""
import json
import os
from pathlib import Path
import re
import signal
import sys
import time
from urllib.request import Request

sys.path[:0] = [str(Path(__file__).resolve().parent)]
import look

LONGEST, AGAIN = 10, 2             # seconds for all of it, and before a second try: GitHub may say a moment late that this job runs
WHY = {
    'over': 'its work was merged or dropped',
    'replaced': 'a newer commit took its place',
    'refused': 'it was sent back',
    'behind': 'the main branch has moved past it, so it is brought up to date first',
}


def late(*_):
    raise TimeoutError


def ask(port):
    with look.LOCAL.open(Request(f'http://127.0.0.1:{port}/needed', data=json.dumps({'paper': look.paper()}).encode()), timeout=LONGEST) as answer:
        return json.loads(answer.read(4096)).get('not_needed')


def main():
    port, note = os.environ['FORGE_PORT'], os.environ['GITHUB_ENV']
    if not re.fullmatch(r'\d{4,5}', port):
        raise ValueError(port)
    signal.signal(signal.SIGALRM, late)
    signal.setitimer(signal.ITIMER_REAL, LONGEST)
    try:
        try:
            why = ask(port)
        except (OSError, ValueError) as error:
            if isinstance(error, TimeoutError):
                raise
            time.sleep(AGAIN)
            why = ask(port)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
    if why in WHY:
        with open(note, 'a') as stream:
            stream.write('FORGE_NEEDED=no\n')
        print(f'Forge does not need this commit now: {WHY[why]}. It is not built, and that says nothing about it.')
    else:
        print('Forge needs this commit.')


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(f'Forge did not say whether it needs this commit ({type(error).__name__}), so it is built.')       # its words could hold more than belongs in a log
