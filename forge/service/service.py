"""One process, one thread for each part, one store.

Every part reports to the engine's store by itself: a report is one transaction and may come twice. The deciding thread asks the engine
what should happen and wakes the others; they read the commands from the store and do them. Nothing is passed from hand to hand, so the
program may die anywhere: each part goes on from its own files, and the engine repeats what nobody has answered.
"""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import subprocess
import threading
import time
from types import SimpleNamespace

from forge.agents import build, prove
from forge.agents.files import parse
from forge.box.boundary import Boundary
from forge.box.docker import Docker
from forge.box.runner import Equipment, NotYet, Runner
from forge.box.source import Source
from forge.engine import Engine, Store
from forge.github import project as github
from forge.github.store import Store as Remembered
from forge.github.wire import Away
from forge.mac import built, check as mac, power
from forge.mac.phones import Mac as Door
from forge.machines import inventory

from . import briefs
from .logins import Lost
from .proofs import Proofs, ground
from .sandbox import HOURS
from .settings import MAC, furnish, on_a_phone, on_the_mac
from .simulator import Bridge, not_needed
from .workshop import Shop

LOG = logging.getLogger('forge')
LOOK = 10                      # seconds: everybody looks around at least this often
READ = 30                      # seconds between two looks at GitHub
SLOWEST = 300                  # seconds between two tries of a part that keeps failing


def version():
    """The folder that the installer made for this version. It has the name of the commit."""
    here = Path(__file__).resolve().parents[2]
    return here.name if here.parent.name == 'releases' else 'not installed'


class Part(threading.Thread):
    """One thread with its own connection to the store. A mistake stops only this pass; the next one comes later and later."""

    def __init__(self, forge, name):
        super().__init__(name=name, daemon=True)
        self.forge, self.poked, self.failed = forge, threading.Event(), None

    def poke(self):
        self.poked.set()

    def open(self):
        self.db = Store(self.forge.path)
        self.db.db.execute('PRAGMA busy_timeout = 60000')
        self.engine = Engine(self.db)

    def tell(self, fact):
        """When this returns, the engine has it on disk."""
        self.engine.report(time.time(), fact)
        self.forge.decider.poke()

    def commands(self):
        """What should be happening now, all from one moment."""
        self.db.db.execute('BEGIN')
        try:
            return self.engine.commands()
        finally:
            self.db.db.execute('COMMIT')

    def run(self):
        tries, opened, said = 0, False, None
        while not self.forge.over.is_set():
            self.poked.clear()
            try:
                if not opened:
                    self.open()
                    opened = True
                again = self.turn()
                tries, self.failed, said = 0, None, None
            except NotYet as why:
                again, self.failed = 1, None
                if str(why) != said:
                    said = str(why)
                    LOG.info('%s waits: %s', self.name, why)
            except Exception as error:
                tries += 1
                again, self.failed = min(SLOWEST, 2 ** min(tries, 9)), f'{type(error).__name__}: {error}'[:500]
                if tries in (1, 5) or not tries % 50:
                    LOG.exception('%s: try %s', self.name, tries)
            if not self.forge.over.is_set():
                self.poked.wait(LOOK if again is None else max(.05, min(again, SLOWEST)))
        self.close()

    def close(self):
        if hasattr(self, 'db'):
            self.db.db.close()


class Decider(Part):
    """Asks the engine, whenever something was reported, here or by another program such as the screens."""

    def open(self):
        super().open()
        self.last, self.next, self.before = None, 0, None
        self.forge.hands.first.wait()                          # what runs here is known before anything is decided

    def turn(self):
        version = self.db.value('PRAGMA data_version')
        if version == self.last and time.monotonic() < self.next:
            return .5
        self.last, self.next = version, time.monotonic() + LOOK
        commands = json.dumps(self.engine.step(time.time()), sort_keys=True)
        if commands != self.before:                            # one decision may lead to the next
            self.before, self.next = commands, 0
            self.forge.wake()
            return .05
        return .5


class Hands(Part):
    """The runner: starts, stops and finds back the agents' containers."""

    def __init__(self, forge):
        super().__init__(forge, 'agents')
        self.first = threading.Event()

    def open(self):
        super().open()
        f = self.forge
        self.runner = Runner(f.root / 'runner', f.settings.machine, f.place, f.source, self.prepare, f.logins.login,
                             form=self.form, offers=self.offers, proven=lambda c, files: f.shop and f.shop.proven(c, files), **f.more)
        f.runner = self.runner
        Watcher(f, self).start()

    def turn(self):
        self.runner.step(self.commands(), self.hear)
        here = [s for s in self.runner.all() if not s.has('gone')]
        if self.forge.bridge:
            self.forge.bridge.leave({s.fence for s in here})
        if self.forge.shop:
            self.forge.shop.stay(here)
        self.first.set()
        return LOOK

    def offers(self):
        """What the images can do, and the one place for a builder on the Mac."""
        found = self.forge.images.offers
        return found if found is None or not self.forge.shop else {**found, 'workshop': 1}

    def hear(self, fact):
        """An agent whose key was refused says nothing yet about the sign-in: that is found out by renewing it."""
        if fact['kind'] == 'model' and fact['state'] == 'signed out' and fact['name'] in self.forge.logins.keepers:
            self.forge.doubt(fact['name'])
            fact = {**fact, 'state': 'limit', 'seconds': None}
        self.tell(fact)

    def prepare(self, c):
        f = self.forge
        project = f.settings.projects.get(c['project'])
        if project is None:
            raise NotYet(f'{c["project"]} is not in the settings')
        agent = f.agent(c, project)
        image = f.images.of(agent)
        if not image:
            raise NotYet(f'the image of {agent.name} is being made or proven', free=f.images.coming(agent))
        if c['task'] != 'scan' and not f.hubs[c['project']].has(*[x for x in (c['head'], c['tip']) if x]):
            raise NotYet('its commits are being fetched')
        phone = f.bridge.folder(c) if c['about'] == 'simulator' else None
        given = briefs.assignment(self.db, c, agent, project, image, f.hubs[c['project']].text, self.said, lambda: self.failed_release(c['project']), f.images.of(f.tester(project)))
        if phone:
            given['settings']['phone'] = str(phone)
        if c['task'] == 'build' and f.shop and on_the_mac(f.settings, agent):
            given['settings']['mac'] = str(f.shop.take(c))
        return given

    def form(self, c, answer):
        """What the engine reads. Whoever passes an app must have seen it: the phone knows, not the agent."""
        result = briefs.form(c, answer)
        if c['task'] == 'check' and c['about'] == 'simulator':
            seen = self.forge.bridge and self.forge.bridge.seen(c)
            if result['passed'] and not seen:
                raise Equipment('It passed the app, but the iPhone never showed it this commit.')
            result = {**result, 'seen': seen or {}}
        return result

    def failed_release(self, repo):
        try:
            return (self.forge.folder(repo) / 'release.txt').read_text()
        except OSError:
            return 'It said nothing.'

    def said(self, fence):
        """The end of what a test run printed, for whoever repairs it."""
        try:
            return json.loads((self.runner.folder(fence) / 'outcome').read_text()).get('said', '')[-6000:]
        except (OSError, ValueError):
            return ''


class Watcher(Part):
    """Wakes the runner as soon as a container ends."""

    def __init__(self, forge, hands):
        super().__init__(forge, 'watcher')
        self.hands = hands

    def open(self):
        self.hands.first.wait()

    def turn(self):
        if self.hands.runner.wait(LOOK):
            self.hands.poke()
            return .3                                          # the runner takes a moment to look; the same end is not news twice
        return 0


class Hub(Part):
    """One project on GitHub: what happened there, and what the engine wants done there."""

    def __init__(self, forge, project):
        super().__init__(forge, project.repo)
        self.project, self.wanted, self.guard, self.read_at, self.sought, self.looked = project, set(), threading.Lock(), 0, 0, {}
        self.folder = forge.folder(project.repo)

    def open(self):
        super().open()
        self.forge.hands.first.wait()                          # the runner knows where results lie
        f = self.forge
        self.github = github.Project(self.folder, self.project.repo, f.logins.github(self.project.repo), f.settings.me, self.project.people, start=self.project.start,
                                     secrets=f.logins.secrets, **f.hub_more)
        self.github.built = built.Built(f.root / built.FILE, self.project.repo) if self.project.mac else None

    def turn(self):
        now, p = time.time(), self.db.row('SELECT * FROM project WHERE name = ?', self.project.repo)
        for c in self.commands():
            if c.get('project') == self.project.repo and c['do'] in github.KINDS:
                if c['do'] == 'publish':
                    c = {**c, 'bundle': self.forge.runner.result(c['session'])}
                self.github.want(now, c)
            elif c.get('project') == self.project.repo and c['do'] == 'look':
                self.look(now, c)
        again = self.github.step(now)
        if (p['state'] == 'on' or not p['tip']) and now >= self.read_at:
            away = self.github.read(now)
            self.read_at = away or now + READ
        if p['tip'] and p['lock_tip'] != p['tip'] and (p['lock'] or self.project.lock):
            self.packages(p)
        if self.github.built and p['state'] == 'on':
            self.github.built.sweep(now, self.github)
        if self.forge.bridge and now >= self.sought + READ:
            self.sought = now
            self.forge.bridge.seek(self, now)
        if self.forge.shop and self.project.workshop:
            self.forge.shop.seek(self, now)
        with self.guard:
            wanted = set(self.wanted)
        if wanted and self.github.fetch(now, *wanted) is None:
            with self.guard:
                self.wanted -= wanted
            self.forge.hands.poke()
        for id, fact in self.github.facts():
            if fact.get('key', '').startswith('workshop:'):
                self.forge.shop and self.forge.shop.opened(self.name, fact)
            elif fact['kind'] != 'tidied':                     # a branch was cleaned up: nothing for the engine to decide
                self.tell(fact)
            self.github.taken(id)
        soon = min(self.read_at if p['state'] == 'on' else now + LOOK, again or now + LOOK)
        return max(.2, min(LOOK, soon - now))

    def look(self, now, c):
        """How far the Mac build of a commit is. GitHub started it when the commit was published."""
        if now < self.looked.get(c['fence'], 0) + READ:
            return
        self.looked = {**{f: t for f, t in self.looked.items() if t > now - 86400}, c['fence']: now}
        try:
            answer = mac.look(self.github, now, c['head'], c['base'], c['since'], self.project.mac)
        except Away as why:
            LOG.info('%s: the Mac build is not known: %s', self.name, why)
            return
        if answer['state'] != 'waiting':
            self.tell({'kind': 'gone', 'fence': c['fence']} if c['over'] else {'kind': 'done', 'fence': c['fence'], 'result': answer})

    def packages(self, p):
        """What the installed packages depend on now: the file that fixes them, and the image they are installed in."""
        image = self.project.lock and self.forge.images.of(self.forge.tester(self.project))
        if self.project.lock and not (image and self.has(p['tip'])):
            return                                             # soon
        number = self.project.lock and self.forge.source.number(p['name'], p['tip'], self.project.lock)
        lock = hashlib.sha256(f'{number} {image} {self.project.install}'.encode()).hexdigest() if number else None
        self.tell({'kind': 'lock', 'project': p['name'], 'tip': p['tip'], 'version': p['lock_version'] + 1, 'lock': lock})

    def close(self):
        if hasattr(self, 'github'):
            self.github.close()
            if getattr(self.github, 'built', None):
                self.github.built.close()
        super().close()

    # ---- for the runner's thread

    def has(self, *commits):
        """Whether these commits are here. If not, they are fetched soon."""
        for commit in commits:
            done = subprocess.run(['git', '-C', str(self.folder / 'commits.git'), 'cat-file', '-e', commit + '^{commit}'], capture_output=True, timeout=30)
            if done.returncode:
                with self.guard:
                    self.wanted |= set(commits)
                self.poke()
                return False
        return True

    def text(self, number):
        remembered = Remembered(self.folder / 'github.sqlite')
        try:
            return github.Project.text(SimpleNamespace(store=remembered), number)
        finally:
            remembered.db.close()


class Images(Part):
    """Builds what the agents need, and proves that it works before anyone relies on it. What is waited for comes first, and each image
    can be used as soon as it has passed. An hour before a proof ends it is made anew, while the old one still counts."""

    def __init__(self, forge):
        super().__init__(forge, 'images')
        self.offers, self.ids, self.guard, self.total, self.bad = None, {}, threading.Lock(), None, {}
        self.proofs = Proofs(forge.root / 'proofs.json', HOURS)

    def open(self):
        super().open()
        self.before = json.loads(self.db.value('SELECT offers FROM machine WHERE name = ?', self.forge.settings.machine) or '{}')

    def wanted(self):
        """{name of the image: an agent that uses it}, those that are waited for most first."""
        f = self.forge
        crew = [a for a in f.settings.crew.values() if a.kind != 'deployer' and not build.on_a_mac(a)]
        testers = [f.tester(p) for p in f.settings.projects.values()]
        turns = [f.agent(c, f.settings.projects[c['project']]) for c in self.commands()
                 if c['do'] == 'start' and c['project'] in f.settings.projects and (c['task'] != 'build' and c['task'] != 'check' or c.get('about') == 'test' or c['agent'] in f.settings.crew)]
        out = {}
        for agent in [a for a in crew if a.kind == 'manager'] + testers + [a for a in turns if not build.on_a_mac(a)] + crew:
            out.setdefault(build.plan(agent)[-1][0], agent)
        return out

    def turn(self):
        on = ground(self.forge.place)
        if on and self.proofs.on and on != self.proofs.on:
            LOG.info('the machine, Docker or the protection changed: every image is proven again')
            with self.guard:
                self.ids = {}
        self.proofs.stand(on)
        done = set()
        while left := {n: a for n, a in self.wanted().items() if n not in done}:      # asked anew each time: somebody else may wait by now
            self.total = len(left) + len(done)
            name, agent = next(iter(left.items()))
            done.add(name)
            try:
                self.ready(name, agent)
            except Exception as error:                         # the others need not wait for this one
                with self.guard:
                    self.ids.pop(name, None)
                    self.bad[name] = error                     # until it has passed: a session must not wait for it without end
                LOG.warning('the image of %s cannot be used: %s', agent.name, str(error)[-600:])
        if bad := [f'{type(e).__name__}: {e}' for n, e in self.bad.items() if n in done]:
            raise RuntimeError('; '.join(bad))
        self.offer(self.found())
        return SLOWEST

    def ready(self, name, agent):
        what = [agent.program, 'program', *(n for n in agent.needs if n in build.ORDER)]
        image = self.ids.get(name)
        if not image:
            image, took = build.build(agent)
            if any(took.values()):
                LOG.info('built the image of %s in %.0f s', agent.name, sum(took.values()))
        age = self.proofs.age(image, what)
        if age is None:
            with self.guard:
                self.ids.pop(name, None)                       # nobody starts with it before it has passed again
        if age is None or age > (HOURS - 1) * 3600:
            began = self.proofs.clock()
            self.proofs.begin(image)
            for n in what[1:]:
                prove.prove(n, image)
            self.forge.sandboxes.prove(agent.program, image)
            self.proofs.pass_(image, what, began, ground(self.forge.place))
        with self.guard:
            self.ids[name] = image
            self.bad.pop(name, None)
        self.offer({**self.before, **(self.offers or {}), **{n: None for n in what[2:]}})
        self.forge.hands.poke()

    def found(self):
        return {n: None for a in self.wanted().values() for n in a.needs if n in build.ORDER}

    def offer(self, found):
        """While not everything has been looked at, what this machine offered before still counts: a turn then waits for its image, not for all."""
        if self.offers != found:
            self.offers = found
            self.forge.hands.poke()

    def of(self, agent):
        with self.guard:
            return self.ids.get(build.plan(agent)[-1][0])

    def coming(self, agent):
        """Whether waiting for it makes sense."""
        with self.guard:
            return build.plan(agent)[-1][0] not in self.bad

    def progress(self):
        """[how many are ready, how many there are], or None when nobody has to wait."""
        with self.guard:
            return [len(self.ids), self.total] if self.total and len(self.ids) < self.total else None

    def any(self, program):
        """Some image that holds this program."""
        return next((image for a in self.forge.settings.crew.values() if a.program == program and a.kind != 'deployer' and (image := self.of(a))), None)


class Mac(Part):
    """The Mac cannot say that it is there: nothing of Forge runs on it. When it is away, its builds do not start, and `forge/mac` says so."""

    def turn(self):
        version = self.db.value('SELECT version FROM machine WHERE name = ?', MAC) + 1
        self.tell({'kind': 'machine', 'name': MAC, 'version': version, 'boot': 1, 'up': True, 'disk': 0, 'running': [], 'moved': []})
        return 60


class Power(Part):
    """What the reader on the Mac sends, see forge/mac/power.py. This machine runs on that Mac, so it has the same battery."""

    def open(self):
        super().open()
        key = self.forge.settings.power.read_text().strip()
        if len(key) < 32:
            raise ValueError('the key of the reader is too short')
        self.heard = None
        self.door = Door((key, self.take), self.forge.settings.readers, power.FromReader)
        threading.Thread(target=self.door.serve_forever, daemon=True).start()

    def take(self, said):
        self.heard = said
        self.poke()

    def turn(self):
        said, self.heard = self.heard, None
        if said:
            self.tell({'kind': 'power', 'machines': [MAC, self.forge.settings.machine], **said})
        return 60

    def close(self):
        if hasattr(self, 'door'):
            self.door.shutdown(), self.door.server_close()
        super().close()


class Phones(Part):
    """Lets the simulators and workshops of the Mac in, and ends those that are late, silent or not wanted any more."""

    def open(self):
        super().open()
        f = self.forge
        self.books = [*([f.shop.shops] if f.shop else []), *([f.bridge.phones] if f.bridge else [])]
        f.door = Door(self.books, f.settings.phones, unneeded=lambda paper: not_needed(f, Store, paper))
        threading.Thread(target=f.door.serve_forever, daemon=True).start()

    def turn(self):
        if self.forge.bridge:
            self.forge.bridge.tidy()
        if self.forge.shop:
            self.forge.shop.tidy(self.db)
        return LOOK

    def close(self):
        if self.forge.door:
            self.forge.door.shutdown(), self.forge.door.server_close()
            for book in self.books:
                book.shut()
            if self.forge.bridge:
                self.forge.bridge.write_down()
        super().close()


class Renewing(Part):
    """Renews one sign-in in time, and says so when only a person can help."""

    def __init__(self, forge, keeper):
        super().__init__(forge, 'sign-in of ' + keeper.kind.NAME)
        self.keeper, self.lost, keeper.renew = keeper, None, self.renew
        self.longest = 60 * max([60, *(a.minutes for a in forge.settings.crew.values())])

    def open(self):
        super().open()
        self.forge.hands.first.wait()

    def renew(self, kind, folder):
        f = self.forge
        if folder is None:
            return f.place.errand('renew ' + kind.NAME)
        image = f.images.any(kind.NAME)
        if not image:
            raise RuntimeError('there is no image of this program yet')
        return f.place.errand('renew ' + kind.NAME, image, kind.SCRIPT, program=kind.NAME, folder=folder, inside=kind.HOME,
                              user=f'{os.getuid()}:{os.getgid()}')[0] == 0

    def turn(self):
        name, now = self.keeper.kind.NAME, time.time()
        out, doubted = self.db.value('SELECT state FROM model WHERE name = ?', name) == 'signed out', name in self.forge.logins.doubted
        if self.lost and self.lost == self.keeper.number():
            return 60                                          # the same dead sign-in: nothing changes before a person brings another
        try:
            self.keeper.keep(now + 2 * self.longest, force=out or doubted)
        except Lost as why:
            self.lost = self.keeper.number()
            LOG.warning('%s is signed out: %s', name, why)
            return self.say(name, 'signed out')
        self.lost = None
        self.forge.logins.doubted.discard(name)
        if out or doubted:
            self.say(name, 'ok')
        self.forge.hands.poke()
        return 60

    def say(self, name, state):
        self.tell({'kind': 'model', 'name': name, 'version': self.forge.runner.count('model'), 'state': state})
        return 60


class Forge:
    """All parts together. `more` and `hub_more` are for tests: another clock of the machine, another GitHub."""

    def __init__(self, settings, logins, sandboxes, *, docker=None, images=None, more={}, hub_more={}, user='1000:1000', seccomp=None, name=None):
        self.settings, self.logins, self.sandboxes, self.root = settings, logins, sandboxes, settings.root
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path, self.over, self.more, self.hub_more = str(self.root / 'engine.sqlite'), threading.Event(), more, hub_more
        self.place = Boundary(docker or Docker(), name=name or settings.profile.removesuffix('-box'), apparmor=settings.profile, seccomp=seccomp, user=user)
        self.source = Source(lambda name: self.folder(name) / 'commits.git')
        self.images = images or Images(self)
        self.hands, self.decider = Hands(self), Decider(self, 'engine')
        self.hubs = {repo: Hub(self, p) for repo, p in settings.projects.items()}
        self.parts = [self.hands, self.decider, *([self.images] if isinstance(self.images, Part) else []), *self.hubs.values()]
        from .ship import Gate, Ship
        self.parts += [part(self, p) for p in settings.projects.values() for part in ((Gate, Ship) if p.ship == 'script' else (Gate,))]
        if any(p.mac for p in settings.projects.values()):
            self.parts.append(Mac(self, MAC))
        if settings.power:
            self.parts.append(Power(self, 'power'))
        self.bridge = Bridge(self, Store) if any(on_a_phone(settings, a) for a in settings.crew.values()) else None
        self.shop = Shop(self, Store) if any(on_the_mac(settings, a) for a in settings.crew.values()) else None
        self.door = None
        if self.bridge or self.shop:
            self.parts.append(Phones(self, 'phones'))
        self.renewing = {name: Renewing(self, keeper) for name, keeper in logins.keepers.items()}
        self.parts += self.renewing.values()

    def folder(self, repo):
        return self.root / 'projects' / repo.lower().replace('/', '--')

    def tester(self, project):
        """The tests of a project run in the same kind of image as an agent, without its model."""
        return parse(f'name = "tests"\nkind = "inspector"\nlooks_at = "tryout"\nmodel = "claude"\nneeds = {json.dumps(project.needs)}\nmemory = {project.memory}\nminutes = 60')

    def agent(self, c, project):
        if c['task'] == 'manage':
            return next(a for a in self.settings.crew.values() if a.kind == 'manager')
        if c['task'] == 'ready' or c['task'] == 'check' and c['about'] == 'test':
            return self.tester(project)
        return self.settings.crew[c['agent']]

    def doubt(self, name):
        self.logins.doubted.add(name)
        self.renewing[name].poke()

    def wake(self):
        for part in self.parts:
            if part is not self.decider:
                part.poke()

    @contextmanager
    def alone(self):
        """Two of them would do everything twice."""
        with open(self.root / 'forge.lock', 'a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise SystemExit('Forge already runs with this folder.') from None
            yield

    def start(self):
        here = inventory.read(self.settings.machine, disk_path=str(self.root))
        store = Store(self.path)
        try:
            furnish(store, self.settings, here.memory_mb, here.processors)
            Engine(store).report(time.time(), {'kind': 'began', 'version': version()})
        finally:
            store.db.close()
        for part in self.parts:
            part.start()

    def stop(self, seconds=30):
        """The program stops; the agents' containers go on and are found back."""
        self.over.set()
        for part in self.parts:
            part.poke()
        end = time.monotonic() + seconds
        for part in self.parts:
            part.join(max(.1, end - time.monotonic()))
