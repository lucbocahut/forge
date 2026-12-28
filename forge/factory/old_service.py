"""The supervisor of the old core, for an installation that has not switched its store.

It goes away together with the old controllers.
"""
import json
import logging
import time
import uuid

from ..settings import Settings
from ..setup_service import Service
from ..store.files import StateError
from ..store.models import Command
from ..store.transitions import Lifecycle
from .config import load
from .control import controller_lock
from .discussions import Discussions
from .github import GitHubUnavailable
from .runner import RunnerError
from .sqlite_runtime import cleanup, cycle

# How often a queued or running conversation is driven between cycles.
DISCUSSION_POLL_SECONDS = 4


def without(config, scope):
    """The configuration in which the accounts being checked take no work."""
    identifiers = [e['id'] for e in config['provider_pool']]
    ready = identifiers if config['provider_ready'] is None else config['provider_ready']
    return {**config, 'provider_ready': [key for key in ready if key not in scope]}


class OldService(Service):
    def __init__(self, root, **adapters):
        super().__init__(root, **adapters)
        self.next_discussion = 0
        # Names this process: a discussion worker an earlier one started and
        # that is gone without an answer was orphaned by a restart.
        self.boot = uuid.uuid4().hex

    @property
    def discussions(self):
        return Discussions(self.root, runner=self.runner, boot=self.boot)

    def drain(self, scope):
        config = load(self.root)
        if scope:
            config = without(config, scope)
        cycle(self.root, config=config, runner=self.runner(config), github=self.github_class(Settings(self.root), config), dispatch=bool(scope))
        with self.database.read_snapshot() as db:
            rows = db.execute('SELECT l.runner_config_json FROM job_leases lease JOIN job_launches l ON l.job_id=lease.job_id LIMIT 101').fetchall()
        references = {e['provider_auth_file_env'] for e in config['provider_pool']
                      if e['id'] in (scope or []) and e.get('provider_auth_file_env')}
        return bool(rows) if not scope else any(json.loads(row[0]).get('provider_auth_file_env') in references for row in rows)

    def _pause_units(self, op):
        with self.database.read_snapshot() as db:
            rows = db.execute("SELECT id,version FROM units u WHERE state NOT IN ('merged','closed','dissolved') "
                              "AND NOT EXISTS (SELECT 1 FROM unit_gates g WHERE g.unit_id=u.id AND g.code='operator_pause' AND g.resolved_at IS NULL) "
                              'ORDER BY id LIMIT 50').fetchall()
        for row in rows:
            Lifecycle(self.database).pause(Command('setup-reset:' + op['id'] + ':' + row['id'], 'setup:reset', row['id'], row['version']))
        return len(rows)

    def retire(self, op):
        if self._pause_units(op):
            return 'workers'
        config = load(self.root)
        pending = cleanup(self.root, runner=self.runner(config), github=self.github_class(Settings(self.root), config))['pending']
        with self.database.read_snapshot() as db:
            leases = db.execute('SELECT 1 FROM job_leases UNION ALL SELECT 1 FROM discussion_leases LIMIT 1').fetchone()
            unresolved = db.execute("SELECT 1 FROM external_effects WHERE status IN ('pending','running','uncertain') LIMIT 1").fetchone()
        return 'workers' if pending or leases else 'effects' if unresolved else None

    def retired_in(self, db):
        db.execute("UPDATE environment_scans SET status='failed',error='Setup was reset; scan requirements again.' WHERE status='running'")
        db.execute("UPDATE environment_proposals SET status='superseded' WHERE status IN ('proposed','approved','applied')")

    def interrupt(self):
        with controller_lock(self.root):
            self.discussions.cancel_all()
            jobs = self.discussions.active_jobs()
            if jobs:
                self.discussions.drive(jobs[0], None)
        return bool(jobs)

    def stop(self):
        raise KeyboardInterrupt

    def work(self, settings, op):
        config = without(load(self.root), op['providers']) if op else load(self.root)
        if time.monotonic() < self.next_cycle:
            if not op:
                self.converse(self.discussions)
            return
        with controller_lock(self.root):
            self.sync(settings)
            cycle(self.root, config=config, runner=self.runner(config), github=self.github_class(settings, config), settings=settings)
            if not op:
                self.auxiliary_cycles(self.discussions, settings, config)
            self.next_cycle = time.monotonic() + config['cycle_seconds']
            self.next_discussion = time.monotonic() + DISCUSSION_POLL_SECONDS

    def auxiliary_cycles(self, discussions, settings, config):
        from ..deployments import Deployments
        github = self.github_class(settings, config)
        github.deadline = time.monotonic() + config['cycle_budget_seconds'] / 4
        deployments = Deployments(self.root, runner=self.runner, github=github, settings=settings)
        try:
            deployments.tick(config)
        except Exception as error:
            reason = 'Deployment tick failed (' + type(error).__name__ + '); retry pending'
            logging.getLogger(__name__).warning(reason)
            deployments.fail(reason)
        github = self.github_class(settings, config)
        github.deadline = time.monotonic() + 10
        try:
            discussions.tick(config, github, settings)
        except (RunnerError, GitHubUnavailable, ValueError, StateError, OSError):
            pass

    def converse(self, discussions):
        """Between cycles, keep a live conversation moving.

        A cycle runs every cycle_seconds (30 s by default), so a question used to
        wait up to a cycle for its worker and a finished answer up to another
        before the operator saw it (measured: 16-54 s and about 25 s). Only
        discussions tick here; pipeline dispatch still waits for the cycle, and
        Discussions.tick itself defers to pipeline work waiting to launch.
        """
        if time.monotonic() < self.next_discussion or not discussions.live():
            return
        self.next_discussion = time.monotonic() + DISCUSSION_POLL_SECONDS
        try:
            with controller_lock(self.root):
                settings, config = Settings(self.root), load(self.root)
                github = self.github_class(settings, config)
                github.deadline = time.monotonic() + 10
                discussions.tick(config, github, settings)
        except (RunnerError, GitHubUnavailable, ValueError, StateError, OSError):
            pass  # The next cycle retries; durable intent stays in the thread.
