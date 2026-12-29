"""Sign-ins, all invented: who may renew one, and what is left when things go wrong in between."""
import base64
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest

from forge.box.runner import Away, NotYet
from forge.service.logins import App, Claude, Codex, Keeper, Logins, Lost

HOUR = 3600


def claude(n, ends):
    return {'claudeAiOauth': {'accessToken': f'invented-access-{n}', 'refreshToken': f'invented-code-to-renew-{n}', 'expiresAt': int(ends * 1000), 'scopes': ['x']}}


def codex(n, ends, account='account-1'):
    key = base64.urlsafe_b64encode(json.dumps({'exp': ends}).encode()).rstrip(b'=').decode()
    return {'auth_mode': 'chatgpt', 'tokens': {'access_token': f'h{n}.{key}.s', 'refresh_token': f'invented-code-to-renew-{n}', 'id_token': 'id', 'account_id': account}}


class Killed(BaseException):
    pass


class Service:
    """The model's service: a code to renew works once. It renews the copy in the folder, as the program in its container does."""

    def __init__(self, make, ends):
        self.make, self.ends, self.n, self.uses, self.then = make, ends, 1, [], None

    def code(self, login):
        return (login.get('claudeAiOauth') or login.get('tokens')).get('refreshToken') or login['tokens']['refresh_token']

    def __call__(self, kind, folder):
        if folder is None:
            return None
        path = Path(folder) / kind.FILE
        used = self.code(json.loads(path.read_text()))
        self.uses.append(used)
        if self.then == 'silent':
            return False
        if used != f'invented-code-to-renew-{self.n}':                          # used up: Claude Code then empties its file
            path.write_text(json.dumps({'claudeAiOauth': {'accessToken': '', 'refreshToken': '', 'expiresAt': 0}}))
            return False
        self.n += 1
        path.write_text(json.dumps(self.make(self.n, self.ends)))
        if self.then == 'killed':
            self.then = None
            raise Killed()
        return True


class Renewing(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.now = time.time()

    def keeper(self, kind=Claude, make=claude, ends=1):
        path = self.root / kind.NAME / 'login.json'
        service = Service(make, self.now + 8 * HOUR)
        keeper = Keeper(kind, path, service)
        keeper.save(make(1, self.now + ends * HOUR))
        return keeper, service

    def both(self):
        for kind, make in ((Claude, claude), (Codex, codex)):
            with self.subTest(kind.NAME):
                yield kind, make, *self.keeper(kind, make)

    def test_a_good_key_is_left_alone_and_a_short_one_renewed(self):
        for kind, make, keeper, service in self.both():
            keeper.keep(self.now + HOUR / 2)
            self.assertEqual(service.uses, [])
            keeper.keep(self.now + 2 * HOUR)
            self.assertEqual((service.uses, keeper.read()), (['invented-code-to-renew-1'], make(2, self.now + 8 * HOUR)))
            self.assertEqual(keeper.path.stat().st_mode & 0o777, 0o600)

    def test_several_at_once_renew_it_once(self):
        for kind, make, keeper, service in self.both():
            others = [Keeper(kind, keeper.path, service) for _ in range(6)]
            threads = [threading.Thread(target=k.keep, args=(self.now + 2 * HOUR,)) for k in others]
            for t in threads:
                t.start()
            for t in threads:
                t.join(20)
            self.assertEqual(service.uses, ['invented-code-to-renew-1'])

    def test_a_crash_after_the_renewal_does_not_lose_it(self):
        for kind, make, keeper, service in self.both():
            service.then = 'killed'
            with self.assertRaises(Killed):
                keeper.keep(self.now + 2 * HOUR)
            self.assertEqual(keeper.read(), make(1, self.now + HOUR))
            Keeper(kind, keeper.path, service).keep(self.now + 2 * HOUR)
            self.assertEqual((service.uses, keeper.read()), (['invented-code-to-renew-1'], make(2, self.now + 8 * HOUR)))

    def test_a_refused_renewal_says_so_and_keeps_what_there_is(self):
        keeper, service = self.keeper()
        service.n = 5                                          # somebody else renewed it
        with self.assertRaises(Lost):
            keeper.keep(self.now + 2 * HOUR)
        self.assertEqual(keeper.read(), claude(1, self.now + HOUR))
        keeper.save(claude(5, self.now + HOUR))                # the person signs in again
        keeper.keep(self.now + 2 * HOUR)
        self.assertEqual(keeper.read(), claude(6, self.now + 8 * HOUR))

    def test_no_answer_is_not_a_refusal(self):
        for kind, make, keeper, service in self.both():
            service.then = 'silent'
            with self.assertRaises(RuntimeError):
                keeper.keep(self.now + 2 * HOUR)
            self.assertEqual(keeper.read(), make(1, self.now + HOUR))

    def test_another_account_never_takes_its_place(self):
        keeper, service = self.keeper(Codex, codex)
        service.make = lambda n, ends: codex(n, ends, 'account-2')
        with self.assertRaises(RuntimeError):
            keeper.keep(self.now + 2 * HOUR)
        self.assertEqual(keeper.read(), codex(1, self.now + HOUR))

    def test_a_new_sign_in_wins_from_an_old_renewal(self):
        keeper, service = self.keeper()
        service.then = 'killed'
        with self.assertRaises(Killed):
            keeper.keep(self.now + 2 * HOUR)
        keeper.save(claude(9, self.now + 8 * HOUR))
        keeper.keep(self.now + 2 * HOUR)
        self.assertEqual(keeper.read(), claude(9, self.now + 8 * HOUR))

    def test_only_a_sign_in_that_can_be_renewed_is_saved(self):
        keeper, _ = self.keeper()
        for bad in ({}, {'claudeAiOauth': {'accessToken': 'x', 'refreshToken': '', 'expiresAt': 5}}, {'apiKey': 'x'}, []):
            with self.assertRaises(Lost):
                keeper.save(bad)
        self.assertEqual(keeper.read(), claude(1, self.now + HOUR))


class Giving(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.now = time.time()
        self.logins = Logins(SimpleNamespace(logins={'claude': self.root / 'claude/login.json', 'codex': self.root / 'codex/login.json'}, app=None), app=None)
        self.logins.keepers['claude'].save(claude(1, self.now + 2 * HOUR)), self.logins.keepers['codex'].save(codex(1, self.now + 2 * HOUR))

    def test_an_agent_gets_no_code_to_renew(self):
        for name in ('claude', 'codex'):
            given = json.dumps(self.logins.login(name, self.now + HOUR))
            self.assertNotIn('invented-code-to-renew-1', given)
        self.assertIn('invented-access-1', json.dumps(self.logins.login('claude', self.now + HOUR)))
        self.assertIn('invented-code-to-renew-1', self.logins.secrets())        # but it is known, so that it can never be published

    def test_a_key_that_ends_too_soon_or_was_refused_is_not_given(self):
        with self.assertRaises(NotYet):
            self.logins.login('claude', self.now + 2 * HOUR)
        self.logins.doubted.add('claude')
        with self.assertRaises(NotYet):
            self.logins.login('claude', self.now + HOUR)
        (self.root / 'codex/login.json').unlink()
        with self.assertRaises(Away) as away:
            self.logins.login('codex', self.now + HOUR)
        self.assertEqual(away.exception.state, 'signed out')


class GitHubApp(unittest.TestCase):
    def test_one_short_token_for_one_project(self):
        root, asked = Path(self.enterContext(tempfile.TemporaryDirectory())), []
        subprocess.run(['openssl', 'genrsa', '-out', str(root / 'key.pem'), '2048'], check=True, capture_output=True)
        subprocess.run(['openssl', 'rsa', '-in', str(root / 'key.pem'), '-pubout', '-out', str(root / 'public.pem')], check=True, capture_output=True)

        class Hub(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do(self):
                body = json.loads(self.rfile.read(int(self.headers.get('Content-Length') or 0)) or 'null')
                asked.append((self.path, body, self.headers['Authorization'].removeprefix('Bearer ')))
                more = body and 'statuses' in body['permissions']         # this App may not see those
                raw = json.dumps({'id': 7, 'permissions': {'checks': 'write', 'actions': 'read', 'contents': 'write'}} if not body else {} if more else {'token': f't{len(asked)}', 'expires_at': datetime.fromtimestamp(time.time() + HOUR, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}).encode()
                self.send_response(422 if more else 200); self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)
            do_GET = do_POST = do
        server = HTTPServer(('127.0.0.1', 0), Hub)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close), self.addCleanup(server.shutdown)
        app = App(12, root / 'key.pem', f'http://127.0.0.1:{server.server_port}')
        first = app.token('someone/thing')
        self.assertEqual((first, app.token('someone/thing'), len(asked)), ('t2', 't2', 2))
        self.assertEqual((asked[1][0], asked[1][1]['repositories']), ('/app/installations/7/access_tokens', ['thing']))
        self.assertEqual({k: asked[1][1]['permissions'].get(k) for k in ('contents', 'checks', 'actions', 'statuses')}, {'contents': 'write', 'checks': 'read', 'actions': 'read', 'statuses': None})
        self.assertNotEqual(app.token('someone/thing', fresh=True), first)
        head, body, signature = asked[0][2].split('.')
        (root / 'signature').write_bytes(base64.urlsafe_b64decode(signature + '=='))
        good = subprocess.run(['openssl', 'dgst', '-sha256', '-verify', str(root / 'public.pem'), '-signature', str(root / 'signature')], input=f'{head}.{body}'.encode(), capture_output=True)
        self.assertEqual(good.returncode, 0)
        said = json.loads(base64.urlsafe_b64decode(body + '=='))
        self.assertEqual((said['iss'], said['exp'] - said['iat'] <= 600), ('12', True))


if __name__ == '__main__':
    unittest.main()
