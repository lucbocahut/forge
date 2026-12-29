"""Which phones and computers may use the screens. Only they see anything, answer questions, stop or start.

A command on the server makes a link that signs in one device, once, within ten minutes. The device keeps a long random key as a cookie;
the server keeps only its hash. Nobody gets in by guessing, by being in the same network, or by another website's page.
"""
from contextlib import contextmanager
import fcntl
import hashlib
from html import escape
import json
import os
from pathlib import Path
import re
import secrets
import time

PAGE = Path(__file__).with_name('page') / 'door.html'

MINUTES, DAYS = 10, 180        # how long a link works, and a device that was not used


def number(key):
    return hashlib.sha256(key.encode()).hexdigest()


class Door:
    def __init__(self, path, clock=time.time):
        self.path, self.clock, self.known, self.changed = Path(path), clock, None, None

    @contextmanager
    def change(self):
        """The command and the server are two programs."""
        lock = os.open(self.path.with_suffix('.lock'), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            all, now = self.read(), self.clock()
            all['links'] = {k: end for k, end in all['links'].items() if end > now}
            all['devices'] = {k: d for k, d in all['devices'].items() if d['seen'] > now - DAYS * 86400}
            yield all
            new = self.path.with_suffix('.new')
            with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as stream:
                json.dump(all, stream); stream.flush(); os.fsync(stream.fileno())
            os.rename(new, self.path)
        finally:
            os.close(lock)

    def read(self):
        try:
            return json.loads(self.path.read_text())
        except FileNotFoundError:
            return {'links': {}, 'devices': {}}

    def link(self):
        """A code that signs in one device."""
        code = secrets.token_urlsafe(24)
        with self.change() as all:
            all['links'][number(code)] = self.clock() + 60 * MINUTES
        return code

    def enter(self, code, name):
        """The key for this device, or None. The code is used up."""
        key = secrets.token_urlsafe(32)
        with self.change() as all:
            if all['links'].pop(number(code), None) is None:
                return None
            all['devices'][number(key)] = {'name': name[:80], 'since': self.clock(), 'seen': self.clock()}
        return key

    def knows(self, key):
        if not key:
            return False
        try:
            changed = self.path.stat().st_mtime_ns, self.path.stat().st_ino
        except OSError:
            return False
        known = self.known if changed == self.changed else self.read()
        self.known, self.changed = known, changed
        device = known['devices'].get(number(key))
        if not device or device['seen'] <= self.clock() - DAYS * 86400:
            return False
        if device['seen'] < self.clock() - 86400:
            with self.change() as all:
                if number(key) in all['devices']:
                    all['devices'][number(key)]['seen'] = self.clock()
        return True

    def devices(self):
        return [{'id': k[:8], **d} for k, d in self.read()['devices'].items()]

    def remove(self, id):
        with self.change() as all:
            gone = [k for k in all['devices'] if id == 'all' or k.startswith(id)]
            for k in gone:
                del all['devices'][k]
        return len(gone)


def key(cookies):
    found = re.search(r'(?:^|;\s*)forge=([A-Za-z0-9_-]{20,100})(?:;|$)', cookies or '')
    return found and found[1]


def device(agent):
    """What a person calls this browser."""
    return next((name for name in ('iPhone', 'iPad', 'Android', 'Macintosh', 'Windows', 'Linux') if name in (agent or '')), 'A browser')


def page(title, text, code=None):
    """What somebody sees who is not signed in. `text` may hold one command, between backticks."""
    words = re.sub('`([^`]+)`', r'<code>\1</code>', escape(text))
    button = f'<form method="post" action="/in"><input type="hidden" name="code" value="{escape(code)}"><button class="pill yellow">Sign in this device</button></form>' if code else ''
    parts = {'TITLE': escape(title), 'TEXT': words, 'BUTTON': button}
    return re.sub('TITLE|TEXT|BUTTON', lambda m: parts[m[0]], PAGE.read_text()).encode()
