"""Runs in the Mac build of a project, after its tests passed. Asks Forge whether an inspector wants to try this app. If so, it starts the
driver (Phone.swift) in the simulator of this job and waits until that ends. Nothing that Forge says becomes part of a command."""
import json
import os
from pathlib import Path
import plistlib
import re
import signal
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener, urlopen

LONGEST = 40 * 60
LOCAL = build_opener(ProxyHandler({}))


class Enough(Exception):
    """There is nothing to do, or it cannot be done. Never a reason to call the build a failure."""


def paper():
    """GitHub's signed word about which build this is. It works once and only for Forge."""
    try:
        where, token = os.environ['ACTIONS_ID_TOKEN_REQUEST_URL'], os.environ['ACTIONS_ID_TOKEN_REQUEST_TOKEN']
    except KeyError:
        raise Enough('The workflow does not allow this step to say who it is: permissions, id-token: write.') from None
    with urlopen(Request(where + '&audience=forge-phone', headers={'Authorization': 'Bearer ' + token}), timeout=30) as answer:
        return json.load(answer)['value']


def hello(port, text):
    try:
        with LOCAL.open(Request(f'http://127.0.0.1:{port}/hello', data=json.dumps({'paper': text}).encode()), timeout=60) as answer:
            key = json.loads(answer.read(4096)).get('key')
    except HTTPError as no:
        raise Enough(f'Forge did not let this build in ({no.code}).') from None
    if key is None:
        raise Enough('Forge does not want to try this app.')
    if not re.fullmatch('[0-9a-f]{64}', key):
        raise Enough('That was not Forge.')
    return key


def run(argv, seconds, each=None, **more):
    """In a group of its own, so that all of it can be ended. `each` is done now and then meanwhile."""
    child = subprocess.Popen(argv, start_new_session=True, stdin=subprocess.DEVNULL, **more)

    def end(*_):
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    before = {s: signal.signal(s, lambda *_: (end(), sys.exit(0))) for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
    try:
        end_at = time.monotonic() + seconds
        while time.monotonic() < end_at:
            try:
                return child.wait(.1 if each else seconds)
            except subprocess.TimeoutExpired:
                each and each()
        return None
    finally:
        end()
        child.wait()
        for s, what in before.items():
            signal.signal(s, what)


def style(simulator, file, env):
    """The driver wishes for a dark or a light screen: two words, nothing else. It hears what the simulator says afterwards."""
    wish, done = Path(f'{file}.wish'), Path(f'{file}.done')
    try:
        want = wish.read_text()
        wish.unlink()
    except (OSError, ValueError):
        return
    if want not in ('dark', 'light'):
        return
    ask = ['/usr/bin/xcrun', 'simctl', 'ui', simulator, 'appearance']
    try:
        subprocess.run([*ask, want], env=env, timeout=15, capture_output=True)
        said = subprocess.run(ask, env=env, timeout=5, capture_output=True, text=True).stdout.strip()
    except subprocess.TimeoutExpired:
        return
    Path(f'{done}.new').write_text(said)
    Path(f'{done}.new').replace(done)


def main():
    here, place = Path(__file__).resolve().parent, Path(os.environ['RUNNER_TEMP'])
    port, simulator, app = os.environ['FORGE_PORT'], os.environ['FORGE_SIMULATOR'], Path(os.environ['FORGE_APP'])
    if not re.fullmatch(r'\d{4,5}', port) or not re.fullmatch('[0-9A-F]{8}(-[0-9A-F]{4}){3}-[0-9A-F]{12}', simulator) or app.suffix != '.app' or not app.is_dir():
        raise Enough('The app or the simulator is not there.')
    bundle = plistlib.loads((app / 'Info.plist').read_bytes())['CFBundleIdentifier']
    key = hello(port, paper())
    file, built = place / 'forge-phone.key', place / 'forge-phone'
    base = ['/usr/bin/xcodebuild', '-quiet', '-project', str(here / 'Phone.xcodeproj'), '-scheme', 'Phone', '-destination', f'platform=iOS Simulator,id={simulator}', '-derivedDataPath', str(built)]
    clean = {k: v for k, v in os.environ.items() if not k.startswith('ACTIONS_')}
    try:
        if run([*base, '-jobs', '4', 'build-for-testing'], 280, env=clean):
            raise Enough('The driver could not be built.')
        for argv in (['bootstatus', simulator, '-b'], ['install', simulator, str(app)]):
            if run(['/usr/bin/xcrun', 'simctl', *argv], 240, env=clean):
                raise Enough('The app could not be put on the simulator.')
        file.unlink(missing_ok=True)
        with os.fdopen(os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), 'w') as stream:
            stream.write(key)
        print('Forge may use the app now.', flush=True)
        run([*base, '-parallel-testing-enabled', 'NO', 'test-without-building'], LONGEST, lambda: style(simulator, file, clean),
            env={**clean, 'TEST_RUNNER_FORGE_APP': bundle, 'TEST_RUNNER_FORGE_PORT': port, 'TEST_RUNNER_FORGE_KEY_FILE': str(file)})
        print('Forge is done.')
    finally:
        for left in (file, Path(f'{file}.wish'), Path(f'{file}.done')):
            left.unlink(missing_ok=True)


if __name__ == '__main__':
    try:
        main()
    except Enough as why:
        print(why)
    except Exception as error:
        print(f'Forge could not look: {type(error).__name__}.')       # its words could hold more than belongs in a log
