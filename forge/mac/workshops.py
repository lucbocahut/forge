"""The Mac for a builder of iPhone apps while it works: its files go there, and it gets back what a build or a test says.

A workshop is one job on the Mac, open for many actions, with the same door and the same signed paper as a phone (`phones.py`). A seat is
a builder's session here. It outlives its workshops: when the Mac is needed for a check the workshop ends, the seat keeps its files and
its last result, and the next action asks for a new workshop. That is nobody's failure.
"""
from dataclasses import dataclass, field
import hashlib
import logging
from pathlib import Path
import re
import shutil
import time

from . import actions, log
from .files import BIGGEST, NUMBER, Record, Wrong, checked
from .phones import Answers, Door, Over, Phone, Phones

LOG = logging.getLogger('forge')
IDLE = 10 * 60                     # seconds without an action: the Mac is for somebody else
TIME = 85 * 60                     # the job itself may last 90 minutes
SLOWEST = {'files': 5 * 60, 'build': 30 * 60, 'test': 30 * 60, 'open': 30 * 60, **dict.fromkeys(actions.ACTIONS, 2 * 60)}
ANSWER = 45                        # one question of the builder waits this long, then it is told to ask again
NAMES, SAID = 50, 2 * 1024 * 1024
FILES = 6 * 1024 * 1024            # the longest list of files
TEST = re.compile(r'[A-Za-z_]\w{0,99}(?:/[A-Za-z_]\w{0,199}(?:/[A-Za-z_]\w{0,199}(?:\(\))?)?)?', re.A)      # Target/Class/test
RAN, SWIFT = re.compile(r"^Test [Cc]ase '([^'\n]+)' (?:passed|failed)", re.M), re.compile(r'Test run with (\d+) tests?\b')
READY = 'Exactly these files can be handed in now, once they are committed.'
WAIT = 'Write on meanwhile, and ask again with `wait`.'


def action(value):
    """A clean copy of what a builder asks for, or Wrong."""
    what = value.get('act') if isinstance(value, dict) else None
    if what in ('build', 'open', 'wait') and set(value) == {'act'}:
        return dict(value)
    if what == 'test' and set(value) == {'act', 'only'}:
        only = value['only']
        if isinstance(only, list) and len(only) <= NAMES and all(isinstance(t, str) and TEST.fullmatch(t) for t in only):
            return {'act': what, 'only': list(only)}
        raise Wrong(f'`only` is a list of up to {NAMES} tests such as AppTests, AppTests/LoginTests or AppTests/LoginTests/testEmpty. An empty list means all of them.')
    if isinstance(what, str) and what in actions.ACTIONS:
        try:
            return actions.action(value)
        except actions.Wrong as why:
            raise Wrong(str(why)) from None
    raise Wrong('There is `build`, `test` with `only`, `open`, `wait`, and for the open app: ' + ', '.join(actions.ACTIONS) + '.')


def seen(said):
    """What the app shows, or why it is not open -> what the builder reads."""
    if 'closed' in said:
        return {'text': f'The app is not open. {actions.plain(said["closed"])} `open` starts it with your files as they are now.'}
    return actions.answer(said['seen'])


def result(asked, said):
    """What the Mac said about a build or a test -> what the builder reads. Raises ValueError when it cannot be read."""
    code, text, seconds = said['code'], said['said'], said['seconds']
    if type(code) is not int or not isinstance(text, str) or len(text) > SAID or type(seconds) not in (int, float) or not 0 <= seconds < 86400:
        raise ValueError('not a result')
    read, tests = log.read(text), 0
    if asked['act'] == 'test':
        tests = len(set(RAN.findall(text))) + sum(map(int, SWIFT.findall(text)))       # Xcode's own sums are for each part of the tests
    passed = code == 0 and (asked['act'] != 'test' or tests > 0)
    head = f'{"The test run" if asked["act"] == "test" else "The build"} {"passed" if passed else "failed"} after {seconds:.0f} s.'
    if asked['act'] == 'test':
        head += f' Tests that ran: {tests}.' + (' No test has these names.' if code == 0 and not tests else '')
    lines = [head]
    if not passed:
        found = [*read.code, *read.waited]
        if read.broken:
            lines.append('The Mac itself could not do it. That is not your code: try once more.')
        lines += [f'- {f}' for f in found[:log.FINDINGS]]
        if len(found) > log.FINDINGS:
            lines.append(f'- and {len(found) - log.FINDINGS} more')
        if not found and code:
            lines += ['The end of what it said:', read.tail]
    out = {'passed': passed, 'tests': tests, 'seconds': round(seconds), 'text': '\n'.join(lines)}
    if asked['act'] == 'open' and passed:
        shown = seen(said)
        out.update(shown, text=out['text'] + '\n' + shown['text'])
    return out


@dataclass
class Seat:
    fence: str
    repo: str
    work: int
    wants: bool = False            # it asked for the Mac and has none
    files: dict | None = None      # the state it named last
    lacks: set = field(default_factory=set)
    running: dict | None = None    # what it asked for and has no answer to
    result: dict | None = None     # an answer nobody fetched yet
    why: str = ''                  # why its last workshop ended


class Workshops(Phones):
    """`wanted(says)` -> (repo, commit, number of the build) when GitHub's paper is that of a workshop, or None.
    `may(repo, what)` -> None, or in one sentence why no workshop may be there now: a check waits, or the battery is low. `what`: 'new', or 'open' for
    one that is there already. `call(repo)`: a builder waits for a new one.

    A builder's session goes on when Forge starts again, and its gateway holds the folder of its door. So the folders stay until `leave`."""

    def __init__(self, folder, record, proofs, wanted, may=lambda repo, what: None, call=lambda repo: None, clock=time.monotonic):
        Path(folder).mkdir(mode=0o700, parents=True, exist_ok=True)
        super().__init__(folder, proofs, wanted, clock)
        self.record, self.may, self.call, self.seats = record if isinstance(record, Record) else Record(record), may, call, {}
        self.stopped = False

    def clear(self):
        pass

    # ---- the Mac's side

    def hello(self, says):
        found = self.wanted(says)
        if not found or self.may(found[0], 'new'):
            return None
        repo, head, run = found
        with self.change:
            for old in [p for p in self.all if p.repo == repo and not p.over]:
                if old.run >= run:
                    return None
                self.close(old, 'A newer workshop took its place.')
            seat = next((s for s in self.seats.values() if s.repo == repo and s.wants), None)
            if not seat:
                return None
            shop = Phone(repo, head, run, self.clock())
            shop.fence, shop.end, shop.used, shop.files, shop.until = seat.fence, self.clock() + TIME, self.clock(), None, None
            self.all.append(shop)
            LOG.info('%s: a workshop for work %s is coming', repo, seat.work)
            return shop.key

    def read(self, shop, said):
        """The answer to the action it was given. It is kept at its seat, so that it is not lost when nobody waits for it."""
        seat, asked = self.seats[shop.fence], shop.todo
        shop.used, shop.until = self.clock(), None
        if asked['act'] == 'files':
            lacks = said['lacks']
            if not isinstance(lacks, list) or not all(isinstance(x, str) for x in lacks) or not set(lacks) <= {n for n, _ in shop.files.values()}:
                raise ValueError('it lacks what nobody has')
            seat.lacks = {n for n in lacks if not self.record.has(seat.work, n)}
            seat.result = {'send': sorted(seat.lacks)}
        elif said.get('busy') is True:                         # nothing was tried, so nothing is written down
            seat.result = {'busy': True, 'text': 'Somebody else uses the simulator of this Mac now, so nothing was tried there. `build` still works. Write on, and try again later.'}
        elif asked['act'] in actions.ACTIONS:
            seat.result = seen(said)
        else:
            got = result(asked, said)
            self.record.did(seat.work, {'act': 'test' if asked['act'] == 'test' else 'build', 'only': asked.get('only', []), 'at': int(time.time()), **{k: got[k] for k in ('passed', 'tests', 'seconds')}}, shop.files)
            if got['passed']:
                there = self.green(seat.work, shop.files)
                lacks = [name for name in ('build', 'test') if not there[name]]
                first, _, rest = got['text'].partition('\n')
                got['text'] = f'{first} {READY if not lacks else f"Before you hand in, these files still need a green {lacks[0]}."}' + (rest and '\n' + rest)
            seat.result = got
        seat.running = None
        return seat.result

    def file(self, key, one):
        """A file it lacks, and only one of the state it was given."""
        with self.change:
            shop = next((p for p in self.all if p.key == key and not p.over), None)
            if not shop or not shop.files or not isinstance(one, str) or one not in {n for n, _ in shop.files.values()}:
                return None
            shop.heard, work = self.clock(), self.seats[shop.fence].work
        try:
            return self.record.get(work, one)
        except KeyError:
            return None

    # ---- the builder's side

    def take(self, fence, repo, work):
        """A seat for this session, and the folder with its door."""
        folder = self.folder / hashlib.sha256(fence.encode()).hexdigest()[:16]
        with self.change:
            if self.stopped:                                   # the next Forge opens the door in it
                folder.mkdir(mode=0o755, exist_ok=True)
            elif fence not in self.seats:
                self.seats[fence] = Seat(fence, repo, work)
                self.doors[fence] = Door(self, fence, folder, None, FromBuilder)
        return folder

    def seat(self, fence):
        if fence not in self.seats:
            raise Over('Your session is over.')
        return self.seats[fence]

    def shop(self, seat):
        return next((p for p in self.all if p.fence == seat.fence and not p.over), None)

    def free(self, seat):
        """Neither a build nor a test runs, and none has an answer that nobody read."""
        if seat.running and seat.running['act'] != 'files':
            raise Wrong(f'`{seat.running["act"]}` still runs. {WAIT}')
        if seat.result and 'send' not in seat.result:
            raise Wrong('What you asked for before is done. Read its answer first, with `wait`.')

    def begin(self, seat, todo):
        shop = self.shop(seat)
        shop.count += 1
        shop.todo, shop.got, seat.running, seat.result = {**todo, 'n': shop.count}, None, todo, None
        shop.used, shop.until = self.clock(), self.clock() + SLOWEST[todo['act']]
        self.change.notify_all()

    def fetch(self, seat):
        """The answer to what is running -> a dict. Without one in time, `running`."""
        end = time.monotonic() + ANSWER
        while True:
            shop = self.shop(seat)
            if seat.result is not None:
                got, seat.result = seat.result, None
                if shop:
                    shop.todo = shop.got = None
                return got
            if seat.running is None:
                raise Wrong('Nothing is running.')
            if not shop:
                seat.running = None
                return {'again': True, 'text': f'The Mac stopped before it was done: {seat.why} This is no failure of your code. Ask again; your files are kept.'}
            left = end - time.monotonic()
            if left <= 0:
                return {'running': True, 'text': f'`{seat.running["act"]}` still runs. {WAIT}'}
            self.change.wait(left)

    def state(self, fence, value):
        """The builder names all its files -> {'send': the numbers Forge does not have yet}, or `text` when the Mac is not there yet."""
        value = checked(value)
        with self.change:
            seat = self.seat(fence)
            self.free(seat)
        why = self.may(seat.repo, 'open' if self.shop(seat) else 'new')
        with self.change:
            call = not why and not self.shop(seat)
            seat.wants = seat.wants or call
        if call:
            self.call(seat.repo)
        with self.change:
            end = time.monotonic() + ANSWER
            while not why and not ((shop := self.shop(seat)) and shop.there) and (left := end - time.monotonic()) > 0:
                self.change.wait(left)
            shop = self.shop(seat)
            if why or not shop or not shop.there:
                return {'away': True, 'text': f'The Mac is not free for you now: {why} Write on, and try again later.' if why else 'The Mac is being made ready. Write on, and try again in a minute.'}
            seat.wants = False
            if seat.files == value and (seat.running or seat.result):
                return self.fetch(seat)                        # this very list is being compared already
            if seat.running:
                raise Wrong('Your files are still being compared. Try again in a minute.')
            if shop.files != value or seat.lacks:
                shop.files, seat.files, seat.lacks = value, value, set()
                self.begin(seat, {'act': 'files', 'files': value})
                return self.fetch(seat)
            return {'send': []}

    def put(self, fence, one, raw):
        with self.change:
            seat = self.seat(fence)
            if one not in seat.lacks:
                raise Wrong('Nobody asked for this file.')
        self.record.put(seat.work, one, raw)
        with self.change:
            seat.lacks.discard(one)

    def act(self, fence, asked):
        """A build or a test of the state that was named last."""
        asked = action(asked)
        with self.change:
            seat = self.seat(fence)
            if asked['act'] != 'wait':
                self.free(seat)
                shop = self.shop(seat)
                if asked['act'] in actions.ACTIONS and not shop:
                    return seen({'closed': seat.why or 'You have not opened it yet.'})
                if not shop or not shop.files or seat.lacks or seat.running:
                    return {'again': True, 'text': f'The Mac does not have your files{": " + seat.why if seat.why else "."} Ask again; they are kept.'}
                self.begin(seat, asked)
            got = self.fetch(seat)
            repo = seat.repo
        self.make_way(repo)
        return got

    def leave(self, fences):
        super().leave(fences)
        with self.change:
            if self.stopped:                                   # no door is left to tell whose folder is still needed
                return
            self.seats = {f: s for f, s in self.seats.items() if f in fences}
            for folder in set(self.folder.iterdir()) - {d.folder for d in self.doors.values()}:
                shutil.rmtree(folder, ignore_errors=True)

    def shut(self):
        """Forge stops, and the builders do not. Its runner may still be at work for a moment."""
        with self.change:
            self.stopped = True
            for p in self.all:
                self.close(p, 'Forge started again.')
            doors, self.doors = self.doors, {}
        for door in doors.values():
            door.shut(keep=True)

    # ---- for whoever opens and ends them

    def openings(self):
        """Projects where a builder waits and no workshop is there or coming: start one."""
        with self.change:
            repos = {s.repo for s in self.seats.values() if s.wants and not any(p.repo == s.repo and not p.over for p in self.all)}
        return sorted(r for r in repos if not self.may(r, 'new'))

    def green(self, work, files):
        """Did exactly these files build, and did a test of them pass? For the hand-in."""
        files, record = checked(files), self.record
        name = hashlib.sha256(record.text(files)).hexdigest()
        last = {}
        for d in record.done(work):
            if d['files'] == name:
                last[d['act'], tuple(d['only'])] = d['passed']
        tested = any(ok for (act, _), ok in last.items() if act == 'test')                        # each test run builds everything first
        return {'build': tested or last.get(('build', ()), False), 'test': any(act == 'test' for act, _ in last) and all(ok for (act, _), ok in last.items() if act == 'test')}

    def close(self, shop, why):
        with self.change:
            if not shop.over and shop.fence in self.seats:
                self.seats[shop.fence].why = why
            super().close(shop, why)

    def make_way(self, repo):
        """A check waits, or the battery is low: the workshop ends as soon as it does nothing."""
        why = self.may(repo, 'open')
        if why:
            with self.change:
                for shop in [p for p in self.all if p.repo == repo and not p.over]:
                    if not shop.todo or shop.got:
                        self.close(shop, why)

    def tidy(self, wanted=None):
        super().tidy()
        with self.change:
            now, open_ = self.clock(), [p for p in self.all if not p.over]
            for shop in open_:
                if shop.until and now > shop.until:
                    self.close(shop, f'The {shop.todo["act"]} took more than {SLOWEST[shop.todo["act"]] // 60} minutes.')
                elif not shop.until and shop.there and now - shop.used > IDLE:
                    self.close(shop, 'Nothing was asked of it for ten minutes.')
        for repo in {p.repo for p in open_}:
            self.make_way(repo)


class FromBuilder(Answers):
    def address_string(self):
        return 'agent'

    def do_POST(self):
        door = self.server.door
        shops, fence = door.phones, door.fence
        try:
            try:
                if self.path == '/files':
                    return self.reply(200, shops.state(fence, self.body(FILES).get('files')))
                if self.path == '/act':
                    return self.reply(200, shops.act(fence, self.body(16 * 1024)))
                if self.path.startswith('/file/') and NUMBER.fullmatch(self.path[6:]):
                    size = self.headers.get('Content-Length', '')
                    if not size.isdecimal() or int(size) > BIGGEST or self.headers.get('Transfer-Encoding'):
                        raise ValueError('too long')
                    shops.put(fence, self.path[6:], self.rfile.read(int(size)))
                    return self.reply(200, {})
                self.reply(404)
            except (Wrong, Over) as why:
                self.reply(200, {'wrong': True, 'text': str(why)})
        except (ValueError, RecursionError):
            self.reply(400)
        except OSError:
            pass
