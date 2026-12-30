"""The tools of a builder that works with a Mac: a small MCP server on standard input and output, started by the model program.

It has no key and knows no address but the gateway's. It runs outside the sandbox of the model's own commands, and the checkout is theirs:
so it follows no link in it, and lets nothing in it say which program runs.
"""
import hashlib
import http.client
import json
import os
import stat
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import phone

GATEWAY, REPOSITORY = ('forge-egress', 8083), '/work/repository'
BIGGEST, PATIENCE = 20 * 1024 * 1024, 60
TESTS = {'only': {'type': 'array', 'items': {'type': 'string'}, 'description': 'Such as AppTests, AppTests/LoginTests or AppTests/LoginTests/testEmpty. An empty list runs all of them, which takes long.'}}
TOOLS = {
    'build': ('Build the app and its tests on a Mac, with your files as they are now. Errors come back with file and line. The first build takes longest; after a small change it takes seconds.', {}),
    'test': ('Build, then run the tests you name in the iPhone simulator, with your files as they are now.', TESTS),
    'open': ('Build, then open the app in the iPhone simulator, with your files as they are now. Answers with a picture and the list of what is on the screen, and so do all tools below.', {}),
    'wait': ('The answer to what was still running.', {}),
    **{**phone.TOOLS, 'dark': ('Switch the open app to dark mode. `open` brings light mode back, which takes about two minutes, so look at everything in light first.', {})},
}


class Trouble(Exception):
    """One plain sentence for the builder."""


def ask(path, body):
    peer = http.client.HTTPConnection(*GATEWAY, timeout=100)
    try:
        peer.request('POST', path, body, {'Content-Type': 'application/octet-stream'})
        answer = peer.getresponse()
        raw = answer.read()
        if answer.status != 200:
            raise Trouble('Forge refused this request.')
        got = json.loads(raw)
    except (OSError, ValueError, http.client.HTTPException):
        raise Trouble('The Mac cannot be reached.') from None
    finally:
        peer.close()
    if got.get('wrong'):
        raise Trouble(got['text'])
    return got


def names():
    """What Git knows or would add. Settings of the checkout can name a program for this; that one is not started."""
    done = subprocess.run(['/usr/bin/git', '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=/dev/null', 'ls-files', '-z', '--cached', '--others', '--exclude-standard'],
                          cwd=REPOSITORY, env={'PATH': '/usr/bin:/bin', 'HOME': '/nonexistent', 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null'}, capture_output=True, timeout=60)
    if done.returncode:
        raise Trouble('Git cannot list your files.')
    try:
        return sorted({n for n in done.stdout.decode().split('\0') if n})
    except UnicodeDecodeError:
        raise Trouble('The name of a file is not UTF-8.') from None


def read(root, path):
    """-> (content, can it be run), or None for a link, a folder or nothing. Every folder on the way has to be a real one."""
    here, more = os.dup(root), path.split('/')
    try:
        for part in more[:-1]:
            below = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=here)
            os.close(here)
            here = below
        file = os.open(more[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=here)
    except OSError:
        return None
    finally:
        os.close(here)
    with os.fdopen(file, 'rb') as stream:
        about = os.fstat(stream.fileno())
        if not stat.S_ISREG(about.st_mode):
            return None
        if about.st_nlink > 1:                                 # a second name of a file that may lie outside
            raise Trouble(f'{path} is a hard link. Make it a file of its own.')
        if about.st_size > BIGGEST:
            raise Trouble(f'{path} is larger than 20 MB. If it is made by a build, let Git ignore it.')
        return stream.read(BIGGEST + 1), bool(about.st_mode & 0o100)


def number(raw):
    return hashlib.sha1(b'blob %d\0' % len(raw) + raw, usedforsecurity=False).hexdigest()


def files(root):
    out = {}
    for path in names():
        if path.split('/')[0].casefold() != '.github' and (got := read(root, path)):
            out[path] = [number(got[0]), got[1]]
    return out


def send():
    """Bring the Mac to the state of the checkout. -> None, or what the builder has to know."""
    root, began = os.open(REPOSITORY, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW), time.monotonic()
    try:
        now = files(root)
        got = ask('/files', json.dumps({'files': now}))
        if 'send' not in got:
            return got['text']
        where = {n: p for p, (n, _) in now.items()}
        for one in got['send']:
            raw = read(root, where[one]) if one in where else None
            if raw is None or number(raw[0]) != one:
                raise Trouble('Your files changed while they were sent. Try again.')
            ask('/file/' + one, raw[0])
            if time.monotonic() - began > PATIENCE:
                return 'Your files are still being sent. Ask for the same again; it goes on where it stopped.'
    finally:
        os.close(root)


def do(name, given):
    """-> what the builder sees, and whether something is wrong. Only a build needs the files: what is open stays as it was built."""
    try:
        if name in ('build', 'test', 'open') and (text := send()):
            return phone.shown({'text': text}), True
        got = ask('/act', json.dumps({**given, 'act': name}))
        return phone.shown(got), not any(got.get(k) for k in ('passed', 'running', 'picture'))
    except Trouble as why:
        return phone.shown({'text': str(why)}), True


def answer(message):
    what, given = message.get('method'), message.get('params') or {}
    if what == 'initialize':
        return {'protocolVersion': given.get('protocolVersion', '2025-06-18'), 'capabilities': {'tools': {}}, 'serverInfo': {'name': 'mac', 'version': '1'}}
    if what == 'ping':
        return {}
    if what == 'tools/list':
        # They change nothing but one throwaway checkout on the Mac, so nobody has to be asked.
        return {'tools': [{'name': n, 'description': d, 'inputSchema': {'type': 'object', 'properties': f, 'required': list(f), 'additionalProperties': False},
                           'annotations': {'readOnlyHint': True, 'destructiveHint': False, 'openWorldHint': False}} for n, (d, f) in TOOLS.items()]}
    if what == 'tools/call' and given.get('name') in TOOLS:
        content, wrong = do(given['name'], given.get('arguments') or {})
        return {'content': content, 'isError': wrong}
    return None


def main():
    for line in sys.stdin:
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if not isinstance(message, dict) or 'id' not in message:
            continue
        result = answer(message)
        out = {'jsonrpc': '2.0', 'id': message['id'], **({'result': result} if result is not None else {'error': {'code': -32601, 'message': 'There is no such thing.'}})}
        print(json.dumps(out), flush=True)


if __name__ == '__main__':
    main()
