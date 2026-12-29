"""Sign-ins. One place holds and renews them; everybody else gets a key that ends soon.

The code that renews a sign-in works once. When several agents held it, one got the new sign-in and the others were signed out. So:
- an agent gets a copy without that code, valid for its whole time, or waits;
- only `Keeper` renews, in a container of its own, one at a time, also when two programs run by mistake;
- what a renewal gives is on disk before anybody uses it, and after a crash in between it is found back;
- an empty, foreign or shortened sign-in never replaces the saved one.
"""
import base64
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import logging
from pathlib import Path
import subprocess
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from forge.box.package import leaves
from forge.box.runner import Away, NotYet, write

LOG = logging.getLogger('forge')
MARGIN = 300                   # seconds a key must outlive the work it is given for


class Lost(Exception):
    """Only a person can bring this sign-in back."""


class Claude:
    NAME, FILE, HOME, CONFIG = 'claude', '.credentials.json', '/work/home/.claude', {}
    # There is no command that only renews. The smallest request does it, and proves that the new key works. Nothing it prints is kept.
    SCRIPT = r'''
import json, os, subprocess, sys
env = {**os.environ, 'CLAUDE_CONFIG_DIR': '/work/home/.claude', 'DISABLE_AUTOUPDATER': '1', 'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1',
       'PATH': '/opt/forge/claude-tools:/usr/local/bin:/usr/bin:/bin'}
try:
    subprocess.run(['claude', '-p', '--model', 'haiku', '--tools', '', '--setting-sources', '', '--strict-mcp-config', '--mcp-config', '{"mcpServers":{}}',
                    '--no-session-persistence', 'Reply with OK.'], env=env, cwd='/tmp', stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=80)
    login = json.load(open('/work/home/.claude/.credentials.json'))['claudeAiOauth']
except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
    sys.exit(1)
sys.exit(0 if login.get('refreshToken') and login.get('expiresAt', 0) > 1 else 1)
'''

    @staticmethod
    def problem(login):
        """Why nobody can renew it, or None. Claude Code empties both keys when a renewal is refused."""
        inner = login.get('claudeAiOauth') if isinstance(login, dict) else None
        if not isinstance(inner, dict) or type(inner.get('expiresAt')) not in (int, float):
            return 'This is not a Claude subscription sign-in.'
        return None if inner.get('refreshToken') and inner.get('accessToken') else 'It holds no code to renew it.'

    @staticmethod
    def ends(login):
        return login['claudeAiOauth']['expiresAt'] / 1000

    @staticmethod
    def owner(login):
        return None                                            # the file does not say whose it is

    @staticmethod
    def old(login):
        """Claude Code renews only what is about to end, so the copy says that it has ended."""
        return {**login, 'claudeAiOauth': {**login['claudeAiOauth'], 'expiresAt': 1}}

    @staticmethod
    def short(login):
        out = deepcopy(login)
        out['claudeAiOauth']['refreshToken'] = ''
        return out


class Codex:
    NAME, FILE, HOME, CONFIG = 'codex', 'auth.json', '/work/home/.codex', {'config.toml': 'cli_auth_credentials_store = "file"\n'}
    # Its own server renews when asked for the account. No model is asked. Answers are never printed.
    SCRIPT = r'''
import json, os, selectors, subprocess, sys, time
p = subprocess.Popen(['codex', 'app-server', '--stdio'], env={**os.environ, 'CODEX_HOME': '/work/home/.codex'}, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
def send(value):
    p.stdin.write((json.dumps(value) + '\n').encode()); p.stdin.flush()
end, rest, good, done = time.monotonic() + 60, b'', False, False
try:
    send({'id': 1, 'method': 'initialize', 'params': {'clientInfo': {'name': 'forge', 'version': '1'}}})
    with selectors.DefaultSelector() as wait:
        wait.register(p.stdout, selectors.EVENT_READ)
        while not done and time.monotonic() < end and wait.select(max(.01, end - time.monotonic())):
            block = os.read(p.stdout.fileno(), 65536)
            rest += block
            if not block or len(rest) > 1048576:
                break
            while b'\n' in rest:
                line, rest = rest.split(b'\n', 1)
                value = json.loads(line)
                if value.get('id') == 1 and 'error' not in value:
                    send({'method': 'initialized'}); send({'id': 2, 'method': 'account/read', 'params': {'refreshToken': True}})
                elif value.get('id') in (1, 2):
                    done, good = True, 'error' not in value and bool((value.get('result') or {}).get('account'))
finally:
    p.terminate()
    try:
        p.wait(5)
    except subprocess.TimeoutExpired:
        p.kill(); p.wait(5)
sys.exit(0 if good else 1)
'''

    @staticmethod
    def problem(login):
        tokens = login.get('tokens') if isinstance(login, dict) else None
        if not isinstance(tokens, dict) or login.get('auth_mode', 'chatgpt') != 'chatgpt':
            return 'This is not a ChatGPT sign-in that Forge can renew.'
        if not all(isinstance(tokens.get(k), str) and tokens[k].strip() for k in ('refresh_token', 'id_token', 'access_token', 'account_id')):
            return 'It holds no code to renew it.'
        try:
            return None if Codex.ends(login) > 0 else 'It does not say when it ends.'
        except (ValueError, KeyError, IndexError, TypeError):
            return 'It does not say when it ends.'

    @staticmethod
    def ends(login):
        """Written in the key itself. Only for planning: the service checks every use."""
        return float(json.loads(base64.urlsafe_b64decode(login['tokens']['access_token'].split('.')[1] + '==='))['exp'])

    @staticmethod
    def owner(login):
        return login['tokens']['account_id']

    old = staticmethod(deepcopy)

    @staticmethod
    def short(login):
        out = {'auth_mode': 'chatgptAuthTokens', 'tokens': deepcopy(login['tokens']), 'last_refresh': datetime.now(timezone.utc).isoformat()}
        out['tokens']['refresh_token'] = ''
        return out


KINDS = {'claude': Claude, 'codex': Codex}


class Keeper:
    """The one saved sign-in of a program. `renew(kind, folder)` lets the program itself renew the copy in this folder and is back when that is over;
    with folder None it only waits for one that a crash left behind."""

    def __init__(self, kind, path, renew=None):
        self.kind, self.path, self.renew = kind, Path(path), renew
        self.folder = self.path.with_name(kind.NAME + '-renewal')

    def read(self):
        try:
            login = json.loads(self.path.read_text())
        except (OSError, ValueError):
            raise Lost('There is no sign-in.') from None
        if problem := self.kind.problem(login):
            raise Lost(problem)
        return login

    def number(self):
        try:
            return hashlib.sha256(self.path.read_bytes()).hexdigest()
        except OSError:
            return ''

    @contextmanager
    def alone(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with open(self.path.with_name(self.kind.NAME + '.lock'), 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def save(self, login):
        """A new sign-in by a person."""
        if problem := self.kind.problem(login):
            raise Lost(problem)
        with self.alone():
            write(self.path, login)

    def left(self):
        """What the program made of its copy, unread by anybody yet."""
        try:
            return json.loads((self.folder / 'home' / self.kind.FILE).read_text())
        except (OSError, ValueError):
            return None

    def renewed(self):
        """The same, if it can take the place of the saved sign-in."""
        try:
            if (self.folder / 'began-from').read_text() != self.number():
                return None                                    # a person signed in since
        except OSError:
            return None
        saved, login = self.read(), self.left()
        good = login and not self.kind.problem(login) and self.kind.owner(login) == self.kind.owner(saved) and login != self.kind.old(saved)
        return login if good else None

    def keep(self, until, force=False):
        """Make sure that the saved key is good until then. Lost: the service refuses to renew it. RuntimeError: that is not known yet."""
        with self.alone():
            if self.folder.exists():                           # a crash may have come between the renewal and saving it
                self.renew(self.kind, None)
                if login := self.renewed():
                    write(self.path, login)
                    LOG.info('found the renewed sign-in of %s back', self.kind.NAME)
                    force = False
            saved = self.read()
            if not force and self.kind.ends(saved) > until + MARGIN:
                return
            home = self.folder / 'home'
            home.mkdir(mode=0o700, parents=True, exist_ok=True)
            (self.folder / 'began-from').unlink(missing_ok=True)
            for name, text in {**self.kind.CONFIG, self.kind.FILE: json.dumps(self.kind.old(saved))}.items():
                write(home / name, text.encode())
            write(self.folder / 'began-from', self.number().encode())
            good, login = self.renew(self.kind, home), self.renewed()
            if login:
                write(self.path, login)                        # the old code is used up, so this is saved whatever else is wrong
            elif (left := self.left()) is not None and self.kind.problem(left):
                raise Lost('The service does not renew this sign-in any more.')      # the program emptied it itself
            if not login or not good:
                raise RuntimeError(f'{self.kind.NAME} could not renew its sign-in')
            if self.kind.ends(login) <= until + MARGIN:
                raise RuntimeError(f'the new key of {self.kind.NAME} is too short')


class App:
    """The GitHub App. It signs in with its own key and gets a token for one project and one hour."""
    NEEDS = {'contents': 'write', 'pull_requests': 'write', 'issues': 'write', 'metadata': 'read'}
    LIKES = {'checks': 'read', 'statuses': 'read', 'actions': 'read'}

    def __init__(self, number, key, address='https://api.github.com', clock=time.time):
        self.number, self.key, self.address, self.clock, self.tokens = number, Path(key), address, clock, {}

    def signed(self):
        def part(value):
            return base64.urlsafe_b64encode(value).rstrip(b'=')
        now = int(self.clock())
        text = part(b'{"alg":"RS256","typ":"JWT"}') + b'.' + part(json.dumps({'iat': now - 60, 'exp': now + 540, 'iss': str(self.number)}).encode())
        done = subprocess.run(['openssl', 'dgst', '-sha256', '-sign', str(self.key)], input=text, capture_output=True, timeout=20)
        if done.returncode:
            raise RuntimeError('the key of the GitHub App cannot be used')
        return (text + b'.' + part(done.stdout)).decode()

    def ask(self, method, path, data=None):
        request = Request(self.address + path, method=method, data=json.dumps(data).encode() if data else None, headers={
            'Authorization': 'Bearer ' + self.signed(), 'Accept': 'application/vnd.github+json', 'User-Agent': 'forge', 'Content-Type': 'application/json'})
        with urlopen(request, timeout=20) as answer:
            return json.loads(answer.read(1024 * 1024))

    def token(self, repo, fresh=False):
        token, ends = self.tokens.get(repo, (None, 0))
        if token and not fresh and ends - self.clock() > 600:
            return token
        installation = self.ask('GET', f'/repos/{repo}/installation')['id']
        place, want = f'/app/installations/{installation}/access_tokens', {'repositories': [repo.split('/')[1]], 'permissions': {**self.NEEDS, **self.LIKES}}
        try:
            got = self.ask('POST', place, want)
        except HTTPError as error:
            if error.code != 422:
                raise
            got = self.ask('POST', place, {**want, 'permissions': self.NEEDS})      # the App was not given the others
        self.tokens[repo] = got['token'], datetime.fromisoformat(got['expires_at'].replace('Z', '+00:00')).timestamp()
        return got['token']


class Logins:
    """What the others ask for: the runner, and the part that talks to GitHub."""

    def __init__(self, settings, app=None):
        self.keepers = {name: Keeper(KINDS[name], path) for name, path in settings.logins.items()}
        self.app = app or (App(settings.app, settings.key) if settings.app else None)
        self.doubted = set()                                   # a service refused a key before its time: nobody gets it until it was renewed

    def login(self, program, until):
        try:
            saved = self.keepers[program].read()
        except (KeyError, Lost):
            raise Away('signed out') from None
        kind = KINDS[program]
        if program in self.doubted or kind.ends(saved) <= until + MARGIN:
            raise NotYet(f'the sign-in of {program} is being renewed')
        return {'login': kind.short(saved)}

    def github(self, repo):
        return lambda fresh: self.app.token(repo, fresh)

    def secrets(self):
        """Whatever may never be written on GitHub."""
        out = [token for token, _ in list(self.app.tokens.values())] if self.app else []
        for keeper in self.keepers.values():
            try:
                out += leaves(json.loads(keeper.path.read_text()))
            except (OSError, ValueError):
                pass
        return out
