"""The iPhone simulators that are there for an inspector now, and the two doors to them.

The Mac's door: a build that has passed says who it is (`hello`), gets a key, and its driver asks for one action after the other
(`next`). Forge never connects to the Mac. The inspector's door: a socket of one session, which only its gateway sees, for one
action at a time (`act`). Nothing else crosses. Everything here is lost when Forge stops: then the phones end by themselves.
"""
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from pathlib import Path
import secrets
import shutil
import socketserver
import threading
import time

from . import actions

LOG = logging.getLogger('forge')
PORT = 8792
COMING = 300                       # seconds until the driver must have started
SILENT = 90                        # seconds without a word from it
PATIENCE = 15 * 60                 # a phone waits this long for its inspector; it holds the Mac's one place
TIME = 20 * 60                     # with its inspector
HOLD, SLOWEST = 20, 60             # one question of the driver waits this long; one action may take this long
HELLO, MOST = 16 * 1024, 5 * 1024 * 1024
MANY = 8                           # connections at a time


class Over(Exception):
    """There is no phone, or no longer. Its words are for the inspector."""


class Phone:
    def __init__(self, repo, head, run, now):
        self.repo, self.head, self.run, self.key = repo, head, run, secrets.token_hex(32)
        self.made = self.heard = now
        self.there, self.over, self.fence, self.end, self.asking = False, None, None, now + COMING + PATIENCE, False
        self.count, self.todo, self.got, self.shown = 0, None, None, None


class Phones:
    """`wanted(paper)` -> (repo, commit, number of the build) when a check waits for exactly this build, or None. `proofs.read(text)` -> the paper.
    `saw(fence, repo, commit, build, action)`: this session was shown the app. Never what was on the screen or typed.
    `note(repo, build, what)`: a phone is `ready`, `taken` by its inspector, or over (`left_at`)."""

    def __init__(self, folder, proofs, wanted, clock=time.monotonic, saw=lambda *_: None, note=lambda *_: None):
        self.note, self.saw, self.folder, self.proofs, self.wanted, self.clock = note, saw, Path(folder), proofs, wanted, clock
        self.all, self.change, self.doors = [], threading.Condition(threading.RLock()), {}
        self.clear()

    def clear(self):
        """Doors of an earlier life lead nowhere."""
        shutil.rmtree(self.folder, ignore_errors=True)
        self.folder.mkdir(mode=0o700, parents=True)

    # ---- the Mac's side

    def hello(self, says):
        """`says`: what its paper said. -> the key of a new phone, or None when nobody wants it."""
        found = self.wanted(says)
        if not found:
            return None
        repo, head, run = found
        with self.change:
            for old in [p for p in self.all if (p.repo, p.head) == (repo, head) and not p.over]:
                if old.run >= run:
                    return None                                # one connection for each build
                self.close(old, 'A newer build took its place.')
            phone = Phone(repo, head, run, self.clock())
            self.all.append(phone)
            LOG.info('%s: a simulator with %s is coming', repo, head[:9])
            return phone.key

    def known(self, key):
        with self.change:
            return sum(hmac.compare_digest(p.key.encode(), key.encode()) and not p.over for p in self.all) == 1     # all of them, so that the time says nothing

    def next(self, key, said):
        """The driver hands in what it saw and gets the next action -> ('do', action), ('wait', None) or ('over', None)."""
        with self.change:
            phone = next((p for p in self.all if p.key == key and not p.over), None) if self.known(key) else None
            if not phone:
                return 'over', None
            if phone.asking:
                self.close(phone, 'Two programs used its key.')
                return 'over', None
            if not phone.there:
                self.note(phone.repo, phone.run, 'ready')
            phone.heard, phone.there, phone.asking = self.clock(), True, True
            self.change.notify_all()
            try:
                n, sent = said.get('n'), bool(phone.todo and phone.todo.get('sent'))
                if type(n) is not int or n not in (0, phone.count, phone.count - 1) or n == phone.count and phone.todo and not sent:
                    self.close(phone, 'It answered something that nobody asked.')
                elif sent and n == phone.count and not phone.got:
                    try:
                        phone.got = self.read(phone, said)
                    except (ValueError, KeyError, TypeError, AttributeError) as error:
                        self.close(phone, f'It gave an answer that cannot be read ({type(error).__name__}).')
                    self.change.notify_all()
                elif sent and not phone.got:
                    phone.todo['sent'] = False                 # our last answer was lost on the way, so it is said again
                end = self.clock() + HOLD
                while not phone.over:
                    if phone.todo and not phone.todo.get('sent') and not phone.got:
                        phone.todo['sent'] = True
                        return 'do', {k: v for k, v in phone.todo.items() if k != 'sent'}
                    left = end - self.clock()
                    if left <= 0:
                        return 'wait', None
                    self.change.wait(left)
                return 'over', None
            finally:
                phone.asking, phone.heard = False, self.clock()

    def read(self, phone, said):
        got = actions.answer(said)
        phone.shown = said['front'] and (phone.todo['act'] if not said.get('problem') else 'look')      # what did not work still showed the app
        return got

    def file(self, key, one):
        return None                                            # a phone needs none

    def alive(self, key):
        """A word in between, while something takes long. -> whether to go on."""
        with self.change:
            phone = next((p for p in self.all if p.key == key and not p.over), None) if self.known(key) else None
            if phone:
                phone.heard = self.clock()
            return bool(phone)

    # ---- the inspector's side

    def there(self, repo, head):
        with self.change:
            return next((p for p in self.all if (p.repo, p.head) == (repo, head) and p.there and not p.over and p.fence is None), None)

    def coming(self, repo, head):
        with self.change:
            return any((p.repo, p.head) == (repo, head) and not p.over for p in self.all)

    def take(self, fence, repo, head):
        """This session gets the phone with this commit, and a door to it -> the folder with the door, or None."""
        with self.change:
            phone = self.there(repo, head)
            if not phone:
                return None
            phone.fence, phone.end = fence, self.clock() + TIME
            self.note(repo, phone.run, 'taken')
            if fence not in self.doors:
                self.doors[fence] = Door(self, fence, self.folder / hashlib.sha256(fence.encode()).hexdigest()[:16], None)
            return self.doors[fence].folder

    def act(self, fence, asked):
        """One action, done -> {'text', 'picture'}. actions.Wrong or Over have a sentence for the inspector."""
        asked = actions.action(asked)
        with self.change:
            phone = next((p for p in reversed(self.all) if p.fence == fence), None)
            if not phone:
                raise Over('There is no phone for you.')
            if phone.over:
                raise Over(phone.over)
            if phone.todo:
                raise actions.Wrong('One thing at a time: the last action is not done yet.')
            phone.count += 1
            phone.todo, phone.got, phone.shown = {**asked, 'n': phone.count}, None, None
            self.change.notify_all()
            end = self.clock() + SLOWEST
            try:
                while not phone.got and not phone.over:
                    left = end - self.clock()
                    if left <= 0:
                        self.close(phone, 'The phone did not answer for a minute.')
                        break
                    self.change.wait(left)
                if not phone.got:
                    raise Over(phone.over)
                if phone.shown:
                    self.saw(fence, phone.repo, phone.head, phone.run, phone.shown)
                return phone.got
            finally:
                phone.todo = phone.got = None

    def leave(self, fences):
        """Only these sessions are still there."""
        with self.change:
            for p in self.all:
                if p.fence is not None and p.fence not in fences:
                    self.close(p, 'Its session is over.')
            gone = [self.doors.pop(f) for f in list(self.doors) if f not in fences]
        for door in gone:
            door.shut()

    # ---- the end

    def close(self, phone, why):
        with self.change:
            if not phone.over:
                phone.over = why
                self.note(phone.repo, phone.run, 'left_at')
                LOG.info('%s: the simulator with %s ended: %s', phone.repo, phone.head[:9], why)
                self.change.notify_all()

    def tidy(self, wanted=lambda repo, head: True):
        """Now and then: whoever is late, silent or not wanted any more."""
        with self.change:
            now, waiting = self.clock(), [p for p in self.all if not p.over]
        unwanted = {p.key for p in waiting if p.fence is None and not wanted(p.repo, p.head)}
        with self.change:
            for p in waiting:
                if now > p.end:
                    self.close(p, 'Its time is up.' if p.fence else 'Nobody came.')
                elif now - p.heard > (SILENT if p.there else COMING) and not p.asking:
                    self.close(p, 'The connection to the Mac was lost.')
                elif p.key in unwanted:
                    self.close(p, 'Nobody needs it any more.')
            self.all = [p for p in self.all if not p.over or p.fence in self.doors]

    def shut(self):
        with self.change:
            for p in self.all:
                self.close(p, 'Forge stops.')
        self.leave(())


# ---- the doors

class Answers(BaseHTTPRequestHandler):
    timeout = 30
    server_version, sys_version = 'phone', ''

    def log_message(self, *_):
        pass                                                   # no key and no text of an app in a log

    def body(self, most):
        size = self.headers.get('Content-Length', '')
        if not size.isdecimal() or int(size) > most or self.headers.get('Transfer-Encoding'):
            raise ValueError('too long')
        raw = self.rfile.read(int(size))
        if len(raw) != int(size):
            raise ValueError('it broke off')
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError('not an object')
        return value

    def reply(self, status, value=None):
        self.send(status, b'' if value is None else json.dumps(value).encode())

    def send(self, status, raw):
        self.send_response(status)
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class FromMac(Answers):
    def do_POST(self):
        books = self.server.books
        try:
            if self.headers.get('Host', '').partition(':')[0] != '127.0.0.1' or self.headers.get('Origin'):
                return self.reply(403)                         # a page in somebody's browser
            if self.path == '/hello':
                says = books[0].proofs.read(str(self.body(HELLO).get('paper')))        # a paper counts once, so it is read once
                return self.reply(200, {'key': next((key for b in books if (key := b.hello(says))), None)})
            if self.path == '/needed' and self.server.unneeded:
                says = books[0].proofs.read(str(self.body(HELLO).get('paper')))
                return self.reply(200, {'not_needed': self.server.unneeded(says)})
            if self.path not in ('/next', '/alive', '/file'):
                return self.reply(404)
            kind, _, key = self.headers.get('Authorization', '').partition(' ')
            phones = next((b for b in books if b.known(key)), None) if kind == 'Bearer' else None
            if not phones:                                     # before a single byte of it is read
                return self.reply(403)
            if self.path == '/alive':
                self.body(HELLO)
                return self.reply(204 if phones.alive(key) else 410)
            if self.path == '/file':
                raw = phones.file(key, self.body(HELLO).get('file'))
                return self.reply(404) if raw is None else self.send(200, raw)
            what, action = phones.next(key, self.body(MOST))
            self.reply({'do': 200, 'wait': 204, 'over': 410}[what], action)
        except (ValueError, RecursionError):
            self.reply(400)
        except OSError:
            pass
        except Exception as error:                             # GitHub does not answer, or the like: the build may ask again
            LOG.info('a simulator could not be let in: %s', type(error).__name__)
            self.reply(503)


class Mac(ThreadingHTTPServer):
    daemon_threads, request_queue_size = True, 16

    def __init__(self, books, port, answers=FromMac, unneeded=None):
        """`books`: the Phones, and the Workshops. `unneeded(paper)` -> why nobody needs a build that is about to begin, or None."""
        self.books, self.unneeded, self.room = books, unneeded, threading.BoundedSemaphore(MANY)
        super().__init__(('127.0.0.1', port), answers)

    def server_bind(self):                                     # without asking the network for the name of 127.0.0.1, which can take half a minute
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def process_request(self, request, address):
        if not self.room.acquire(blocking=False):
            return self.shutdown_request(request)
        super().process_request(request, address)

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.room.release()

    def handle_error(self, request, address):
        pass


class FromAgent(Answers):
    def address_string(self):
        return 'agent'

    def do_POST(self):
        door = self.server.door
        try:
            if self.path != '/act':
                return self.reply(404)
            try:
                self.reply(200, door.phones.act(door.fence, self.body(4096)))
            except actions.Wrong as why:
                self.reply(200, {'text': str(why)})
            except Over as why:
                self.reply(200, {'text': f'There is no iPhone (any more). {why} Judge only what you saw; if that is not enough, answer `blocked`.', 'over': True})
        except (ValueError, RecursionError):
            self.reply(400)
        except OSError:
            pass


class Local(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def handle_error(self, request, address):
        pass


class Door:
    """A socket in a folder of its own. Only the gateway of this one session has that folder."""

    def __init__(self, phones, fence, folder, why, answers=FromAgent):
        self.phones, self.fence, self.folder, self.why = phones, fence, folder, why
        folder.mkdir(mode=0o755, exist_ok=True)
        (folder / 's').unlink(missing_ok=True)                 # of an earlier life of Forge
        folder.chmod(0o755)                                    # the gateway has another user; nobody else gets past the folder around it
        self.server = Local(str(folder / 's'), answers)
        (folder / 's').chmod(0o666)
        self.server.door = self
        threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .2}, daemon=True).start()

    def shut(self, keep=False):
        self.server.shutdown(), self.server.server_close()
        if not keep:
            shutil.rmtree(self.folder, ignore_errors=True)
