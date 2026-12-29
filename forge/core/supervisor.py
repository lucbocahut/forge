"""The new core as the service runs it: built from the installation, one pass at a time.

Every start and every change of the settings begins paused. Only when this host
proves healthy may the engine start work, and only while the settings say that
Forge is on.
"""
import json
from pathlib import Path
import time

from ..credentials import Credentials
from ..factory.claude_auth import expires_at
from ..factory.config import load
from ..factory.provider_logins import check_logins
from ..factory.publisher_runtime import SigningCapabilities
from ..factory.source_preparation import SourcePreparation
from ..settings import Settings, digest
from . import planning, recovery, work as works
from .containers import Containers
from .engine import UNCLEAR, Engine
from .github_effects import GitHubEffects
from .store import required

LONGEST_JOB = 3600 + 900  # Seconds. With a margin, because Claude Code renews its sign-in some minutes before it ends.


class Supervisor:
    """`runner(config, source)` and `github(settings, config)` make the kept adapters."""

    def __init__(self, root, *, runner, github, clock=time.time):
        self.root, self.runner, self.github, self.clock = Path(root), runner, github, clock
        self.store = required(root)
        self.engine, self.built_from, self.healthy, self.stopped = None, None, False, False
        self.excluded = frozenset()

    # Build.

    def _entries(self):
        config = load(self.root)
        ready = config['provider_ready']
        return [e for e in config['provider_pool'] if (ready is None or e['id'] in ready) and e['id'] not in self.excluded]

    def _renewing(self):
        """Providers whose sign-in a worker may have to renew during its job. That works once, so only one worker may hold it."""
        config, found = load(self.root), set()
        until = self.clock() + LONGEST_JOB
        for entry in config['provider_pool']:
            if entry['provider'] == 'claude' and (reference := entry.get('provider_auth_file_env')):
                try:
                    login = json.loads(Path(Credentials(self.root).environment(only=[reference])[reference]).read_text())
                except (OSError, ValueError, KeyError):
                    login = None
                if expires_at(login) < until:
                    found.add('claude')
        return found

    def _worker(self, provider, model, source):
        """The runner of one account. A Run that is under way needs it even when the account is resting."""
        config = load(self.root)
        entry = next((e for e in [*self._entries(), *config['provider_pool']]
                      if (e['provider'], e.get('model')) == (provider, model)), {'provider': provider, 'model': model})
        return self.runner({**config, **{key: value for key, value in entry.items() if key != 'id'}}, source)

    def _build(self):
        """The engine for the settings as they are now. The same settings give the same engine."""
        settings, config = Settings(self.root), load(self.root)
        built_from = digest([config, settings.load()])
        if self.engine is None or built_from != self.built_from:
            from ..host_update import source_revision
            github = self.github(settings, config)
            sources = SourcePreparation(self.root, self.store, github=github, settings=settings)
            containers = Containers(self.store, lambda provider, model: self._worker(provider, model, sources),
                                    root=self.store.root, clock=self.clock)
            effects = GitHubEffects(self.store, github, sources, containers.captures, clock=self.clock,
                                    signing_capability=SigningCapabilities(self.store, github), reliability=config['reliability'])
            self.engine = Engine(
                self.store, github, containers, effects, after=recovery.after, config=lambda: load(self.root),
                providers=self._entries, renewing=self._renewing, generation=digest([source_revision(), config['image']]), plan=planning.step, clock=self.clock)
            self.built_from, self.healthy = built_from, False
            self._mode('paused')  # What was healthy with other settings or another image proves nothing.
            self.engine.renew()
            if self.stopped:
                self.engine.stop()
        return self.engine

    def _mode(self, mode):
        if self.engine.mode() != mode:
            self.engine.set_mode(mode)

    def _check_health(self, config):
        """What every worker needs: Docker with the worker image and its network, and the mirror of the sources."""
        if self.healthy:
            return
        from ..mirror_daemon import health
        self.runner(config, None).ready()
        if not health(self.root, self.store)['ok']:
            raise RuntimeError('The job mirror service is not healthy, so Forge starts no work yet')
        self.healthy = True

    # Run.

    def step(self, excluded=()):
        """One pass over everything. Without a healthy host it still looks after what already runs."""
        self.excluded = frozenset(excluded)
        engine, config, problem = self._build(), load(self.root), None
        Credentials(self.root).publish_login_generations(self.store, config)
        check_logins(self.root, self.store, config, clock=self.clock)
        try:
            self._check_health(config)
        except (OSError, RuntimeError, ValueError) as error:
            problem = error
        self._mode('paused' if problem else 'running' if config['enabled'] else 'draining')
        engine.tick()
        if problem:
            raise problem

    def drain(self, accounts=None):
        """Bring the workers forward -> whether one of them still holds a login that will be checked.

        Without `accounts`, nothing new starts and every worker counts. With them,
        `step` goes on with the other accounts.
        """
        engine = self._build()
        if not accounts:
            self._mode('draining')
            self._workers()
            return bool(engine.containers.held())
        logins = {e['provider'] for e in load(self.root)['provider_pool'] if e['id'] in accounts and e.get('provider_auth_file_env')}
        with self.store.read_snapshot() as db:
            return any(row[0] in logins for row in db.execute(
                'SELECT r.provider FROM leases l JOIN runs r ON r.id=l.run_id WHERE l.released_at IS NULL'))

    def retire(self):
        """For a reset: stop every worker -> 'workers', 'effects' or None for what is still open."""
        engine = self._build()
        self._mode('paused')
        self._workers('Forge was reset.')
        if engine.containers.held():
            return 'workers'
        with self.store.write() as db:
            works.cancel_unsent(db, now=self.clock())
        if self._unsettled():
            self._mode('draining')  # It ends what it began. A paused engine would not even ask GitHub about it.
        engine.tick()
        self._mode('paused')
        return 'effects' if self._unsettled() else None

    def _unsettled(self):
        with self.store.read_snapshot() as db:
            return works.unsettled(db)

    def _workers(self, stop=None):
        for run_id in self.engine.containers.held():
            try:
                self.engine.containers.step(run_id, stop=stop)
            except UNCLEAR:
                pass  # The next pass looks again.

    def stop(self):
        """End after the current item. Workers go on; the next start finds them again."""
        self.stopped = True
        if self.engine:
            self.engine.stop()
