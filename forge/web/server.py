"""A small web server for one person on this computer. It sends the newest picture and takes what the person decides.

It listens on 127.0.0.1 only, answers only requests meant for that address or for the private one in front of it, and takes decisions only
from its own page. With a `door` it knows only the devices that were signed in; without one it is for a person at this computer.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
from urllib.parse import parse_qs
import queue
import socketserver
import sys
import threading
import time

from forge.engine import Engine, Store

from .door import device, key, page
from .picture import take

PAGE = Path(__file__).with_name('page')
FILES = {'/': ('index.html', 'text/html; charset=utf-8'), '/style.css': ('style.css', 'text/css; charset=utf-8'), '/nunito.woff2': ('nunito.woff2', 'font/woff2'),
         **{f'/{n}.js': (f'{n}.js', 'text/javascript; charset=utf-8') for n in ('app', 'draw', 'figures', 'move', 'windows')}}
SAFE = {'Content-Security-Policy': "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
        'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer', 'Cache-Control': 'no-store'}
LONGEST = 4000


def fact(ask):
    """What the person did, as the engine wants to hear it. Anything else is refused."""
    def number(name):
        if type(ask.get(name)) is not int or not 0 <= ask[name] < 2 ** 53:
            raise ValueError(name)
        return ask[name]
    if ask['do'] == 'answer':
        text = ask.get('text')
        if text is None:
            return {'kind': 'answer', 'question': number('question'), 'choice': number('choice')}
        if not isinstance(text, str) or not text.strip() or len(text) > LONGEST:
            raise ValueError('text')
        return {'kind': 'answer', 'question': number('question'), 'text': text.strip()}
    if ask['do'] == 'switch':
        project = ask.get('project')
        if not isinstance(ask.get('on'), bool) or not (project is None or isinstance(project, str)):
            raise ValueError('switch')
        return {'kind': 'switch', 'project': project, 'state': 'on' if ask['on'] else 'stopped'} if project else {'kind': 'switch', 'state': 'running' if ask['on'] else 'stopped'}
    if ask['do'] == 'stop':
        return {'kind': 'stop', 'work': number('work')}
    if ask['do'] == 'give':
        if not isinstance(ask.get('agent'), str):
            raise ValueError('agent')
        return {'kind': 'give', 'work': number('work'), 'agent': ask['agent']}
    raise ValueError('do')


class Host(threading.Thread):
    """Owns the store: one thread reads and writes it. The others only pass on its newest picture."""
    PAUSE = .5                   # between two looks

    def __init__(self):
        super().__init__(daemon=True)
        self.asks, self.changed = queue.Queue(), threading.Condition()
        self.number, self.text, self.last, self.watching, self.over = 0, None, None, 0, False
        self.run_id = f'{time.time():.3f}'       # another one after a restart, so a page knows that it starts afresh

    # ---- for the web threads

    def ask(self, ask, wait=20):
        reply = queue.Queue(1)
        self.asks.put((ask, reply))
        out = reply.get(timeout=wait)
        if isinstance(out, Exception):
            raise out
        return out

    def next(self, after, wait=10):
        """The newest picture, once it is newer than `after`. A slow page misses the ones between, never the last."""
        with self.changed:
            self.changed.wait_for(lambda: self.over or (self.text is not None and self.number != after), wait)
            return (self.number, self.text) if self.text is not None and self.number != after else (after, None)

    def stop(self):
        self.over = True
        with self.changed:
            self.changed.notify_all()

    # ---- its own thread

    def run(self):
        self.open()
        self.publish()
        while not self.over:
            try:
                ask, reply = self.asks.get(timeout=self.PAUSE)
            except queue.Empty:
                self.tick()
                continue
            try:
                out = self.do(ask)
            except Exception as error:
                out = error
            self.publish()
            reply.put(out)

    def publish(self):
        picture = {**take(self.db), 'run': self.run_id, **self.extra()}
        if picture == self.last:
            return
        self.last = picture
        with self.changed:
            self.number, self.text = self.number + 1, json.dumps(picture, separators=(',', ':'))
            self.changed.notify_all()

    def extra(self):
        return {'sim': None, 'ready': None}

    def do(self, ask):
        if ask['do'] == 'hide':
            return self.hide(ask['project'], ask['on'])
        order = fact(ask)
        return self.tell({**order, 'by': 'page'} if order['kind'] == 'switch' else order)

    def hide(self, project, on):
        """Only what is seen changes, on every device. The engine does not read this setting, and a backup keeps it."""
        if not isinstance(project, str) or not isinstance(on, bool):
            raise ValueError('hide')
        if not self.db.value('SELECT 1 FROM project WHERE name = ?', project):
            return 'gone'
        self.db.set(f'hidden:{project}', int(on))
        return 'taken'


class Live(Host):
    """The store of a running engine, which may live in another process."""

    def __init__(self, path, progress=lambda: None):
        """`progress()` -> [how many images are ready, how many there are], or None when nobody waits for one."""
        super().__init__()
        self.path, self.seen, self.progress = Path(path), None, progress
        if not self.path.is_file():
            raise FileNotFoundError(f'there is no store at {path}')

    def open(self):
        self.db = Store(str(self.path))
        self.engine = Engine(self.db)

    def extra(self):
        return {'sim': None, 'ready': self.progress()}

    def tick(self):
        version = self.db.value('PRAGMA data_version'), self.progress()
        if version != self.seen:
            self.seen = version
            self.publish()

    def tell(self, fact):
        return self.engine.report(time.time(), fact)


class Handler(BaseHTTPRequestHandler):
    protocol_version, server_version, sys_version = 'HTTP/1.1', 'Forge', ''

    def log_message(self, *_):
        pass

    def answer(self, code, body=b'', kind='text/plain; charset=utf-8', **more):
        self.send_response(code)
        for name, value in {**SAFE, 'Content-Type': kind, 'Content-Length': str(len(body)), **{k.replace('_', '-'): v for k, v in more.items()}}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def mine(self):
        """Another website may point its name at this address, or send a form here."""
        places = {f'http://{h}:{self.server.server_port}' for h in ('127.0.0.1', 'localhost')} | {self.server.address}
        origin, host = self.headers.get('Origin'), self.headers.get('Host')
        return bool(host) and host in {p.split('//')[-1] for p in places} and (origin is None or origin in places and origin.split('//')[-1] == host)

    def welcome(self):
        return self.server.door is None or self.server.door.knows(key(self.headers.get('Cookie')))

    def enter(self, code=None):
        """The page behind a link, and its button. Opening the link alone changes nothing, because programs that show a preview open it too."""
        secure = "default-src 'none'; style-src 'self' 'unsafe-inline'; font-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
        more = {'Content_Security_Policy': secure, 'Referrer_Policy': 'same-origin'}
        if code is not None:
            return self.answer(200, page('Sign in to Forge', 'This device will see everything Forge does. It can answer questions, and stop and start the work.', code), 'text/html; charset=utf-8', **more)
        size = self.headers.get('Content-Length', '')
        if not size.isdigit() or int(size) > 1000:
            self.close_connection = True
            return self.answer(400)
        new = self.server.door.enter(parse_qs(self.rfile.read(int(size)).decode(errors='replace')).get('code', [''])[0], device(self.headers.get('User-Agent')))
        if not new:
            return self.answer(403, page('This link no longer works', 'Each link works once, for ten minutes. You make a new one on the server with `forge device`.'), 'text/html; charset=utf-8', **more)
        away = '; Secure' if self.headers.get('Origin', '').startswith('https:') else ''
        self.answer(303, Location='/', Set_Cookie=f'forge={new}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Lax{away}')

    def do_GET(self):
        path = self.path.split('?')[0]
        if not self.mine():
            return self.answer(403)
        if self.server.door and path.startswith('/in/'):
            return self.enter(path[4:])
        if not self.welcome() and path not in ('/style.css', '/nunito.woff2'):
            return self.answer(401, page('This device is not signed in', 'Open a sign-in link on it. You make one on the server with `forge device`.'), 'text/html; charset=utf-8', Content_Security_Policy="default-src 'none'; style-src 'self' 'unsafe-inline'; font-src 'self'")
        if path == '/events':
            return self.events()
        if path not in FILES:
            return self.answer(404)
        name, kind = FILES[path]
        self.answer(200, (PAGE / name).read_bytes(), kind)

    def events(self):
        host, number = self.server.host, None
        self.send_response(200)
        for name, value in {**SAFE, 'Content-Type': 'text/event-stream', 'Connection': 'close'}.items():
            self.send_header(name, value)
        self.end_headers()
        self.close_connection = True
        with host.changed:
            host.watching += 1
        try:
            while not host.over and self.welcome():
                number, text = host.next(number)
                self.wfile.write(f'data: {text}\n\n'.encode() if text else b': still here\n\n')
                self.wfile.flush()
        except OSError:
            pass
        finally:
            with host.changed:
                host.watching -= 1

    def do_POST(self):
        if self.server.door and self.path == '/in' and self.mine() and self.headers.get('Origin'):
            return self.enter()
        size = self.headers.get('Content-Length', '')
        if not self.mine() or not self.welcome() or self.headers.get('Origin') is None or self.headers.get('Content-Type') != 'application/json' or not size.isdigit() or int(size) > 20000:
            self.close_connection = True
            return self.answer(403)
        body = self.rfile.read(int(size))
        if self.path != '/act':
            return self.answer(404)
        try:
            ask = json.loads(body)
            out = self.server.host.ask(ask)
        except (ValueError, KeyError, TypeError):
            return self.answer(400)
        except Exception:
            return self.answer(500)
        self.answer(200, json.dumps({'result': out}).encode(), 'application/json')


class Server(ThreadingHTTPServer):
    daemon_threads, request_queue_size = True, 32

    def __init__(self, host, port=0, door=None, address=None):
        """`address`: where a phone finds these screens, such as https://forge.example.net, when something private passes them on."""
        super().__init__(('127.0.0.1', port), Handler)
        self.host, self.door, self.address = host, door, address or f'http://127.0.0.1:{self.server_port}'

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)       # the usual one also asks the network for this computer's name, which can take half a minute
        self.server_name, self.server_port = self.server_address

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], ConnectionError):       # a page that was closed is no error
            super().handle_error(request, client_address)
