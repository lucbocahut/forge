"""Forge on a server: one program, and the commands for the person who looks after it. See docs/service.md."""
import argparse
from contextlib import closing, contextmanager
import fcntl
import json
import logging
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

from forge.engine import Engine, Store
from forge.engine.account import UNKNOWN, account
from forge.engine.store import Newer, back
from forge.github.store import Store as Remembered
from forge.mac import built, minutes
from forge.machines import power
from forge.web.door import MINUTES, Door

from . import backup
from .logins import KINDS, Keeper, Logins, Lost
from .settings import Refused, read

LOG = logging.getLogger('forge')


def long(minutes):
    return f'{minutes / 60:.1f} h' if minutes >= 90 else f'{minutes:.0f} min'


def sqlite_problem(version=sqlite3.sqlite_version_info, package=None):
    """Older versions can damage a database that several programs write at once (the WAL-reset bug). Ubuntu repaired it under the old number."""
    if version >= (3, 51, 3) or version[:2] == (3, 50) and version >= (3, 50, 7) or version[:2] == (3, 44) and version >= (3, 44, 6):
        return None
    if package is None:
        try:
            package = subprocess.run(['dpkg-query', '-W', '-f', '${Version}', 'libsqlite3-0'], capture_output=True, text=True, timeout=20).stdout
        except OSError:
            package = ''
    found = re.fullmatch(r'3\.45\.1-1ubuntu2\.(\d+)', package.strip())
    if found and int(found[1]) >= 13:
        return None
    return f'SQLite {".".join(map(str, version))} ({package.strip() or "unknown package"}) can damage the database. Ubuntu 24.04 repaired it in libsqlite3-0 3.45.1-1ubuntu2.13: sudo apt-get install libsqlite3-0'


def problems(s):
    """Everything that would stop it from working, before it is started."""
    out = [sqlite_problem()]
    if s.app is None:
        out.append('No GitHub App is set: [github] app, key and me.')
    elif not os.access(s.key, os.R_OK):
        out.append(f'The key of the GitHub App cannot be read: {s.key}')
    needed = {a.program for a in s.crew.values() if a.kind != 'deployer'}
    for name in sorted(needed):
        if name not in s.logins:
            out.append(f'There is no place for the sign-in of {name}: [logins] {name}.')
    for name, path in s.logins.items():
        try:
            Keeper(KINDS[name], path).read()
        except Lost as why:
            out.append(f'{name}: {why} Its agents wait. ({path})')
    for path in filter(None, [s.key, *s.logins.values()]):
        if path.exists() and path.stat().st_mode & 0o077:
            out.append(f'Others can read {path}: sudo chmod 400 {path}, and it must belong to the account of Forge.')
    done = subprocess.run(['docker', 'version', '--format', '{{.Server.Version}}'], capture_output=True, text=True) if any(os.access(os.path.join(p, 'docker'), os.X_OK) for p in os.environ.get('PATH', '').split(':')) else None
    if done is None or done.returncode:
        out.append('Docker does not answer, or this account may not use it.')
    return [p for p in out if p]


def other_form(root):
    """The databases here that this version of Forge cannot use, so it is not started. Changing an older form is tried on a copy; nothing here is touched."""
    def tables(path):
        db = sqlite3.connect(path)
        try:
            return sorted(r[0] for r in db.execute('SELECT sql FROM sqlite_master WHERE sql IS NOT NULL'))
        finally:
            db.close()
    out = []
    with tempfile.TemporaryDirectory() as folder:
        for kind, found in ((Store, [root / 'engine.sqlite']), (Remembered, sorted(root.glob('projects/*/github.sqlite')))):
            new, tried = Path(folder) / f'{kind.__module__}.sqlite', Path(folder) / 'copy.sqlite'
            kind(str(new)).db.close()
            for path in filter(Path.exists, found):
                if tables(path) != tables(new):
                    backup.copy(path, tried)
                    try:
                        kind(str(tried)).db.close()
                        same = tables(tried) == tables(new)
                    except (Newer, sqlite3.Error):
                        same = False
                    for left in Path(folder).glob('copy.sqlite*'):
                        left.unlink()
                    if same:
                        continue
                    out.append(str(path))
    return out


class Command:
    def __init__(self, path):
        self.path, self.settings = Path(path), read(path)
        self.store = self.settings.root / 'engine.sqlite'
        self.door = Door(self.settings.root / 'devices.json')

    def engine(self):
        if not self.store.exists():
            raise SystemExit('Forge has never run with these settings.')
        db = Store(str(self.store))
        db.db.execute('PRAGMA busy_timeout = 60000')
        return db, Engine(db)

    def run(self, _):
        from forge.web.server import Live, Server

        from .sandbox import Sandboxes
        from .service import Forge
        if problem := sqlite_problem():
            raise SystemExit(problem)
        if old := other_form(self.settings.root):
            raise SystemExit('These were made by a version of Forge that keeps things differently: ' + ', '.join(old))
        s = self.settings
        forge = Forge(s, Logins(s), None, seccomp=s.filter)
        forge.sandboxes = Sandboxes(forge.place)
        over = threading.Event()
        for number in (signal.SIGTERM, signal.SIGINT):
            signal.signal(number, lambda *_: over.set())
        with forge.alone():
            forge.start()
            host = Live(forge.path, forge.images.progress)
            server = Server(host, s.screens, door=self.door, address=s.address or None)
            host.start()
            threading.Thread(target=server.serve_forever, daemon=True).start()
            LOG.info('Forge runs. Screens: http://127.0.0.1:%s', s.screens)
            while not over.wait(10):
                dead = [p.name for p in forge.parts if not p.is_alive()]
                if dead or not host.is_alive():                # systemd starts it again, and it goes on where it was
                    raise SystemExit(f'A part of Forge ended: {", ".join(dead) or "screens"}')
                (s.root / 'parts.json').write_text(json.dumps({'at': time.time(), 'ready': forge.images.progress(), 'failed': {p.name: p.failed for p in forge.parts if p.failed}}))
            host.stop(), server.shutdown(), forge.stop()

    def check(self, _):
        found = problems(self.settings)
        print('\n'.join(found) or 'Everything is there.')
        return bool(found)

    def fits(self, _):
        """For the installer: can this version go on with what is here?"""
        old = other_form(self.settings.root)
        print('\n'.join(['This version cannot read:', *old]) if old else 'This version can go on with what is here.')
        return bool(old)

    def unform(self, args):
        """For the installer: give the store the form that it has in this copy, and keep all that was written since."""
        with self.alone(), closing(sqlite3.connect(f'{(Path(args.copy) / "data/engine.sqlite").as_uri()}?mode=ro', uri=True)) as copy:
            back(self.store, copy.execute('PRAGMA user_version').fetchone()[0])
        print('The store has its earlier form again. Nothing in it was lost.')

    def alive(self, args):
        """For the installer: did the program begin after this moment, and does it run well?"""
        try:
            parts = json.loads((self.settings.root / 'parts.json').read_text())
        except (OSError, ValueError):
            return True
        return parts['at'] <= args.since

    def status(self, _):
        db, _ = self.engine()
        try:
            parts = json.loads((self.settings.root / 'parts.json').read_text())
        except (OSError, ValueError):
            parts = {'at': 0, 'failed': {}}
        alive = time.time() - parts['at'] < 40
        states = [json.loads(r[0]) for r in db.all('SELECT power FROM machine WHERE power IS NOT NULL')]
        slow = next(filter(None, (power.waits(s, db.setting('time', 0)) for s in states if 'on' not in s)), None)
        print(f'The program {"runs" if alive else "does not run"}. New work: {slow or "allowed" if db.setting("mode") == "running" else "stopped"}.')
        for p in db.all('SELECT * FROM project ORDER BY rank'):
            works = db.value('SELECT count(*) FROM work WHERE project = ? AND merged IS NULL AND dropped IS NULL', p['id'])
            print(f'  {p["name"]}: {p["state"]}, {works} works, main {p["tip"][:9] or "not read yet"}')
        ready = alive and parts.get('ready')
        if ready:
            print(f'  getting ready: {ready[0]} of {ready[1]}')
        busy = db.value('SELECT count(*) FROM session WHERE released_at IS NULL AND (seen IS NOT NULL OR on_mac)')
        if busy or not ready:
            print(f'  {busy} agents at work')
        for m in db.all("SELECT * FROM model WHERE state <> 'ok'"):
            print(f'  {m["name"]}: {m["state"]}')
        for name, why in parts['failed'].items():
            print(f'  {name} has trouble: {why}')
        return not alive

    def mac(self, args):
        """Where the Mac's minutes of one day went."""
        try:
            name, begin, end = minutes.day_of(args.day)
        except ValueError:
            raise SystemExit('Write the day like 2026-12-31.') from None
        path = self.settings.root / built.FILE
        if not path.exists():
            raise SystemExit('Nothing about a Mac is written down here yet.')
        db, _ = self.engine()
        with closing(built.opened(path)) as rows:
            print('\n'.join(minutes.words(name, minutes.count(rows, db.db, begin, end), args.builds)))

    def time(self, args):
        """Where the time of each job of one issue went."""
        db, _ = self.engine()
        works = db.all('SELECT w.id, w.title FROM work w JOIN work_issue x ON x.work = w.id JOIN project p ON p.id = x.project WHERE p.name = ? AND x.number = ? ORDER BY w.id', args.project, args.issue)
        if not works:
            raise SystemExit(f'Forge has no job for issue {args.issue} of {args.project}.')
        for w in works:
            a = account(db, w['id'])
            print(f'{w["title"]}: {long(a["minutes"])}, {"merged" if a["merged"] else "dropped" if a["over"] else "still going on"}')
            for what, spent in a['parts']:
                if spent >= .1 or what == UNKNOWN:
                    print(f'  {long(spent):>9}  {what}')

    def say(self, fact):
        _, engine = self.engine()
        return engine.report(time.time(), fact)

    def on(self, args):
        db, engine = self.engine()
        p = db.row('SELECT * FROM project WHERE name = ?', args.project)
        if not p or args.project not in self.settings.projects:
            raise SystemExit(f'There is no project {args.project} in the settings.')
        if not p['tip']:
            raise SystemExit('Forge has not read this project on GitHub yet. Is the program running, and may its GitHub App see the project?')
        engine.report(time.time(), {'kind': 'switch', 'project': args.project, 'state': 'on', 'by': 'command'})
        print(f'{args.project} is on.' + ('' if db.setting('mode') == 'running' else ' New work is still stopped: forge start'))

    def off(self, args):
        if args.project not in self.settings.projects:
            raise SystemExit(f'There is no project {args.project} in the settings.')
        self.say({'kind': 'switch', 'project': args.project, 'state': 'stopped', 'by': 'command'})
        print(f'{args.project} is off.')

    def start(self, _):
        self.say({'kind': 'switch', 'state': 'running', 'by': 'command'})
        print('New work may begin.')

    def stop(self, _):
        self.say({'kind': 'switch', 'state': 'stopped', 'by': 'command'})
        print('Nothing new begins. The screens and the program go on.')

    def device(self, _):
        base = self.settings.address or f'http://127.0.0.1:{self.settings.screens}'
        print(f'Open this on the device, within {MINUTES} minutes. It works once.\n{base}/in/{self.door.link()}')

    def devices(self, _):
        for d in self.door.devices():
            print(d['id'], d['name'], 'last seen', time.strftime('%Y-%m-%d', time.gmtime(d['seen'])))

    def forget(self, args):
        print(self.door.remove(args.device), 'removed')

    def login(self, args):
        """From standard input, so that it is in no command and no history."""
        if args.program not in self.settings.logins:
            raise SystemExit(f'There is no place for it: [logins] {args.program}.')
        try:
            Keeper(KINDS[args.program], self.settings.logins[args.program]).save(json.loads(sys.stdin.read()))
        except (ValueError, Lost) as why:
            raise SystemExit(f'Not saved. {why if isinstance(why, Lost) else "This is not the content of a sign-in file."}') from None
        print('Saved. From now on only Forge may use this sign-in: do not use the same file anywhere else.')

    def backup(self, args):
        print(backup.make(self.settings, self.path, args.folder or self.settings.root / 'backups', args.note))

    @contextmanager
    def alone(self):
        with open(self.settings.root / 'forge.lock', 'a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise SystemExit('Forge is running. End the program first.') from None
            yield

    def restore(self, args):
        with self.alone():
            aside = backup.back(self.settings, args.folder, stop=not args.keep_switch)
            print('Done.' + ('' if args.keep_switch else ' New work is stopped.'), 'What was there is kept in', aside)


def main():
    parser = argparse.ArgumentParser(prog='forge', description='Forge on this server.')
    parser.add_argument('--settings', default=os.environ.get('FORGE_SETTINGS', '/etc/forge/forge.toml'))
    do = parser.add_subparsers(dest='do', required=True)
    for name, words in dict(run='the program itself; the service starts it', check='say what is missing', status='what is going on', start='allow new work', stop='begin nothing new, at once',
                            device='make a link that signs in one phone or computer', devices='which ones are signed in').items():
        do.add_parser(name, help=words)
    for name, words in dict(on='let Forge work on a project', off='stop work on a project').items():
        do.add_parser(name, help=words).add_argument('project')
    m = do.add_parser('mac', help="where the Mac's minutes of a day went")
    m.add_argument('day', nargs='?', help='such as 2026-12-31, in UTC; today when left out'), m.add_argument('--builds', action='store_true', help='each build too')
    t = do.add_parser('time', help='where the time of one issue went')
    t.add_argument('project'), t.add_argument('issue', type=int)
    do.add_parser('forget', help='sign out a device').add_argument('device', help='its number, or all')
    do.add_parser('login', help='save a sign-in, read from standard input').add_argument('program', choices=sorted(KINDS))
    b = do.add_parser('backup', help='copy what cannot be made again')
    b.add_argument('folder', nargs='?'), b.add_argument('--note', default='')
    r = do.add_parser('restore', help='go back to a copy')
    r.add_argument('folder'), r.add_argument('--keep-switch', action='store_true', help='only right after an update')
    do.add_parser('fits', help='for the installer')
    do.add_parser('unform', help='for the installer').add_argument('copy')
    do.add_parser('alive', help='for the installer').add_argument('since', type=float)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(name)s: %(message)s')
    try:
        return int(bool(getattr(Command(args.settings), args.do)(args)))
    except Refused as why:
        raise SystemExit(str(why)) from None


if __name__ == '__main__':
    sys.exit(main())
