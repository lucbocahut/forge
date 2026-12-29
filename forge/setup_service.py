"""Stable supervisor entrypoint: setup checks, activation, the factory cycle, and reset."""
import argparse
from copy import deepcopy
import fcntl
from functools import cached_property
import json
from pathlib import Path
import signal
import subprocess
import time
import uuid

from .onboarding import Onboarding, control_in
from .repository_policy import protection_ready
from .credentials import Credentials
from .settings import Settings, write_json
from .sqlite_identity import identity_effect_lock, audit_in
from .store.auxiliary import active, save_in
from .store.files import StateError
from .store.runtime import required, writable
from .core import work as works
from .factory.config import load
from .factory.control import controller_lock
from .factory.github import GitHub
from .factory.runner import ContainerRunner, RunnerError, RunnerCapacity


PROBE_FAILURE_MESSAGES = {
    'provider_login_expired': 'The server login has expired. Run bin/forge setup login {provider} on the server',
    'runner_environment_unavailable': 'The runner build environment failed verification. Qualify the installed image before checking again',
    'provider_usage_limit': 'The {provider} account has reached its usage limit or has no credit left. Wait for the limit to reset or connect another account, then check again',
    'provider_connection_failed': 'The runner did not get a valid response from the {provider} provider. Check the egress proxy and the provider status, then retry',
    'native_sandbox_failed': 'The {provider} native tool sandbox failed verification inside the runner. Check the runner image and the host isolation policies',
}


def harness_error(logs):
    """Last normalized harness error event in bounded runner output; adapters emit fixed labels only."""
    for line in reversed(logs.splitlines()[-200:]):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get('type') == 'error' and isinstance(event.get('message'), str):
            return ''.join(c for c in event['message'] if ' ' <= c <= '~')[:160]
    return None


CANARY_STEPS = frozenset(('repository_access', 'isolation', 'build_environment', 'dependency_install',
                          'git_writes', 'proof'))


def canary_step(logs):
    """Fixed name of the failed sandbox canary step from bounded runner output."""
    for line in reversed(logs.splitlines()[-200:]):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get('type') == 'claude.canary':
            return event.get('step') if event.get('step') in CANARY_STEPS else None
    return None


def probe_failure_message(capture, provider, *, timed_out=False):
    reason = (capture.get('result') or {}).get('reason')
    if reason in PROBE_FAILURE_MESSAGES:
        message = PROBE_FAILURE_MESSAGES[reason].format(provider=provider)
        step = canary_step(capture.get('logs') or '') if reason == 'native_sandbox_failed' else None
        return message + (' (failed canary step: ' + step + ')' if step else '')
    if timed_out or (capture.get('execution') or {}).get('exit_code') == 124:
        return 'The ' + provider + ' check did not finish before its deadline. Check the provider status and the egress proxy, then retry'
    message = 'Provider or native sandbox check failed. Check the server connection and runner installation, then retry'
    detail = harness_error(capture.get('logs') or '')
    if isinstance(reason, str) and reason:
        return message + ' (reason: ' + ''.join(c for c in reason if c.isalnum() or c in '_-')[:64] + ')'
    if detail:
        return message + ' (the harness reported: ' + detail + ')'
    return message


class Service:
    def __init__(self, root, *, runner=ContainerRunner, github=GitHub):
        self.root = Path(root)
        self.setup = Onboarding(root)
        self.runner_class, self.github_class = runner, github
        self.next_cycle = 0
        self.next_sync = 0
        self.stopping = False

    @property
    def database(self):
        return self.setup.database

    def runner(self, config, *, probe=False, **options):
        # The runner finds <root>/runner-seccomp.json through FORGE_CREDENTIAL_ROOT.
        from .factory.probe_runner import ProbeRunner
        runner = ProbeRunner if probe and self.runner_class is ContainerRunner else self.runner_class
        return runner(config, environ=Credentials(self.root).environment(), **options)

    def update(self, expected, **values):
        with self.setup.store.transaction() as data:
            if (data['generation'] != expected['generation']
                    or (data.get('operation') or {}).get('id') != expected['id']):
                raise StateError('Setup operation was superseded')
            data.update(values)

    def access(self, data):
        settings = self.setup.settings()
        settings.refresh()
        repo = data['selected']
        if not settings.admission(repo['name'])['allowed']:
            raise ValueError('Refresh GitHub access and grant the Forge App access to the selected repository')
        config = self.setup.runtime()
        github = self.github_class(settings, config)
        item = {'repo': repo['name'], 'repo_id': repo['id']}
        metadata = github.call('controller', item, 'GET', '')
        if metadata.get('id') != repo['id'] or metadata.get('archived') or metadata.get('disabled'):
            raise ValueError('The selected repository is no longer available')
        report = github.protection_report(item, {'base_ref': metadata['default_branch']})
        if data.get('operation'):
            self.update(data['operation'], repository_check=report)
        if not protection_ready(report):
            raise ValueError('Repository protection needs attention on ' + metadata['default_branch'] + '. See the specific requirements below.')
        return config

    def new_probe(self, config, kind):
        config = deepcopy(config)
        config['harness_argv'] = (['/usr/local/bin/python3', '-I', '/opt/forge/probe.py'] if kind == 'provider' else
                                  ['/usr/local/bin/python3', '-c', 'import os,time; p=os.fork(); os.setsid() if p==0 else None; time.sleep(120)'])
        return {'id': str(uuid.uuid4()), 'slot': 'setup-probe', 'role': 'build', 'repo': 'example/setup',
                'repo_id': 1, 'issue_number': 1, 'publisher': 'setup-probe', 'target_branch': 'main',
                'branch': 'setup-probe', 'candidate': None, 'history': {}, 'deadline': time.time() + 180,
                'fenced': False, 'runner_config': config, 'kind': kind, 'cleanup': False}

    def wait_probe(self, data, op):
        job = data['probe_jobs'][-1]
        job.setdefault('capacity_wait_since', time.time())
        self.update(op, probe_jobs=data['probe_jobs'], operation={**op, 'step': 'probe_wait'})

    def resume_probe(self, data, op, runner):
        """Retire an unstarted reservation before giving its replacement a clock.

        Assignment files and provider grants retain their original deadline.
        Updating only auxiliary_runtime.deadline cannot extend either authority.
        Cleanup and replacement are persisted separately so a restart can resume.
        """
        job = data['probe_jobs'][-1]
        current = runner.inspect(job)
        if current and current['status'] != 'created':
            # An uncertain start may already have executed. Observe that exact
            # execution; never replace it or grant it more time.
            job.pop('capacity_wait_since', None)
            self.update(op, probe_jobs=data['probe_jobs'], operation={**op, 'step': 'probe'})
            return
        if not runner.capacity(job)['allowed']:
            return
        job['fenced'] = True
        self.update(op, probe_jobs=data['probe_jobs'])
        runner.reset(job)
        job['cleanup'] = True
        self.update(op, probe_jobs=data['probe_jobs'])
        replacement = self.new_probe(job['runner_config'], job['kind'])
        if 'provider_id' in job:
            replacement['provider_id'] = job['provider_id']
        data['probe_jobs'][-1] = replacement
        self.update(op, probe_jobs=data['probe_jobs'], operation={**op, 'step': 'probe'}, probe_error=None, error=None)

    # What the installation's core does. OldService does it with the old controllers.

    @cached_property
    def core(self):
        from .core.supervisor import Supervisor
        return Supervisor(self.root, github=self.github_class,
                          runner=lambda config, source: self.runner(config, source=source))

    def drain(self, scope):
        return self.core.drain(scope)

    def retire(self, op):
        """Stop all work for a reset -> what is still open: 'workers', 'effects' or None."""
        return self.core.retire()

    def retired_in(self, db):
        works.reset(db, now=self.setup.clock())

    def interrupt(self):
        """Whether work of its own must stop before a setup operation goes on."""
        return False

    def work(self, settings, op):
        if time.monotonic() < self.next_cycle:
            return
        with controller_lock(self.root):
            self.sync(settings)
            self.next_cycle = time.monotonic() + load(self.root)['cycle_seconds']
            self.core.step(op['providers'] if op else ())

    def sync(self, settings):
        if time.monotonic() >= self.next_sync:
            settings.start_refresh()
            self.next_sync = time.monotonic() + settings.load()['sync_interval_seconds']

    def stop(self):
        self.stopping = True
        if 'core' in vars(self):
            self.core.stop()

    def runner_verified(self, op):
        """Worker isolation is a property of the image the last qualification covered."""
        return bool(op.get('providers')) and bool(op.get('image')) and op['image'] == self.setup.runtime()['image']

    def complete(self, data, op):
        config = self.setup.active_runtime() if data['phase'] == 'active' else self.setup.runtime()
        checks, scope = data.get('provider_checks', {}), op.get('providers')
        identifiers = [entry['id'] for entry in config['provider_pool']]
        passed = [key for key, value in checks.items() if value == 'passed']
        verified = bool(passed)
        if scope:
            # Only the checked accounts change; the others keep their verdict.
            ready = identifiers if config['provider_ready'] is None else [i for i in config['provider_ready'] if i in identifiers]
            passed = [i for i in ready if i not in scope] + [i for i in identifiers if i in scope and checks.get(i) == 'passed']
            verified = any(checks.get(i) == 'passed' for i in scope)
        worked = {entry['provider'] for entry in config['provider_pool']
                  if checks.get(entry['id']) == 'passed' and (not scope or entry['id'] in scope)}
        with self.database.write() as db:
            db.executemany('DELETE FROM provider_cooldowns WHERE provider=?', [(provider,) for provider in worked])
        if config['provider_pool']:
            config['provider_ready'] = passed
            self.setup.save_runtime(config, active=data['phase'] == 'active')
        self.update(op, probe_jobs=data['probe_jobs'], provider_checks=checks, provider_errors=data.get('provider_errors', {}),
                    probe_error=None, checks={**data['checks'], 'provider': 'passed' if verified else 'failed', 'runner': 'passed'},
                    qualification={'key': self.setup.qualification_key(data), 'at': self.setup.clock(),
                                   'image': self.setup.runtime()['image']} if verified else None,
                    readiness=None if op['action'] == 'harness_check' or not verified else {'revision': self.setup.revision(data), 'at': time.time()},
                    operation=None, error=None if verified else 'No coding account passed verification. Review the account and runner diagnostics before checking again.')

    def check(self, data):
        op = data['operation']
        if op['step'] == 'queued':
            # Old probes are retained until verified absent, including interrupted checks.
            for job in data['probe_jobs']:
                job['fenced'] = True
            self.update(op, probe_jobs=data['probe_jobs'], checks={} if op['action'] == 'harness_check' else {'github': 'checking'}, probe_error=None, repository_check=None,
                        operation={**op, 'step': 'prepare'})
            return
        if op['step'] == 'prepare':
            for job in data['probe_jobs']:
                self.runner(job['runner_config'], probe=True).reset(job)
                job['cleanup'] = True
            if data['probe_jobs']:
                self.update(op, probe_jobs=data['probe_jobs'])
            scope = op.get('providers')
            if data['phase'] == 'active' and op['action'] == 'harness_check':
                # Drain normally before probing shared login credentials. A full
                # check blocks new dispatch while cleanup continues; a scoped one
                # waits only for the workers holding the checked login, and tick()
                # keeps dispatching the harnesses outside the scope.
                if self.drain(scope):
                    return
            config = self.setup.runtime() if op['action'] == 'harness_check' else self.access(data)
            self.runner(config).ready()
            if op['action'] == 'check' and self.setup.qualified(data):
                self.update(op, checks={'github': 'passed', 'provider': 'passed', 'runner': 'passed'},
                            readiness={'revision': self.setup.revision(data), 'at': self.setup.clock()}, operation=None, error=None)
                return
            pool = config['provider_pool'] or [{'id': config['provider']}]
            if scope:
                pool = [entry for entry in pool if entry['id'] in scope]
                if not pool:
                    raise ValueError('The checked coding account is no longer connected; check again')
            plan = [{**config, **{k: v for k, v in entry.items() if k != 'id'}} for entry in pool]
            job = self.new_probe(plan[0], 'provider')
            job['provider_id'] = pool[0]['id']
            self.update(op, probe_jobs=[job], probe_plan=plan, probe_ids=[e['id'] for e in pool],
                        provider_checks={k: v for k, v in (data.get('provider_checks') or {}).items() if k not in scope} if scope else {},
                        checks={**({} if op['action'] == 'harness_check' else {'github': 'passed'}), 'provider': 'checking', 'runner': 'checking'},
                        operation={**op, 'step': 'probe'})
            return
        job = data['probe_jobs'][-1]
        runner = self.runner(job['runner_config'], probe=True)
        if op['step'] == 'probe_wait' or (job.get('capacity_wait_since') is not None
                and not job['fenced'] and job.get('capture') is None):
            self.resume_probe(data, op, runner)
            return
        if job['fenced']:
            runner.reset(job)
            job['cleanup'] = True
            if data.get('probe_error') and job['kind'] != 'provider':
                self.update(op, probe_jobs=data['probe_jobs'], operation=None, error=data['probe_error'],
                            checks={**data['checks'], 'provider': 'failed'}, provider_checks={**data.get('provider_checks', {}), job.get('provider_id', 'runner'): 'failed'})
                return
            if job['kind'] == 'provider':
                data.setdefault('provider_checks', {})[job['provider_id']] = 'failed' if data.get('probe_error') else 'passed'
                data.setdefault('provider_errors', {})[job['provider_id']] = data.get('probe_error')
                index = len([j for j in data['probe_jobs'] if j['kind'] == 'provider'])
                if index < len(data['probe_plan']):
                    next_job = self.new_probe(data['probe_plan'][index], 'provider')
                    next_job['provider_id'] = data['probe_ids'][index]
                    data['probe_jobs'].append(next_job)
                elif self.runner_verified(op):
                    self.complete(data, op)
                    return
                else:
                    data['probe_jobs'].append(self.new_probe(self.setup.runtime(), 'termination'))
            elif job['kind'] == 'termination':
                data['probe_jobs'].append(self.new_probe(self.setup.runtime(), 'reuse'))
            else:
                self.complete(data, op)
                return
            self.update(op, probe_jobs=data['probe_jobs'], provider_checks=data.get('provider_checks', {}),
                        provider_errors=data.get('provider_errors', {}), probe_error=None)
            return
        current = runner.inspect(job)
        if current is None:
            job['container_id'] = runner.create(job)
            self.update(op, probe_jobs=data['probe_jobs'])
            current = runner.inspect(job)
        if current['status'] == 'created':
            runner.prepare(job)
            try:
                runner.start(job)
            except RunnerCapacity:
                self.wait_probe(data, op)
                return
            return
        error = None
        if job['kind'] == 'provider' and current['running'] and time.time() < job['deadline']:
            return
        if job['kind'] == 'provider':
            capture = runner.capture(job)
            job['capture'] = capture
            if current['running'] or current['exit_code'] != 0 or capture['result'] != {'ready': True, 'attempt': job['id']}:
                error = probe_failure_message(capture, job['runner_config']['provider'], timed_out=current['running'])
        elif not current['running']:
            error = 'The runner stopped before the termination check; check the runner installation'
        elif job['kind'] == 'reuse':
            runner.reset(data['probe_jobs'][-2])
            if not runner.inspect(job)['running']:
                error = 'An old reset affected a replacement runner; check the runner installation'
        job['fenced'] = True
        self.update(op, probe_jobs=data['probe_jobs'], probe_error=error)

    def start(self, data):
        op = data['operation']
        with identity_effect_lock(self.database), controller_lock(self.root):
            if self.setup.revision(data) != op['revision'] or not self.setup.qualified(data):
                raise ValueError('Setup changed or verification expired; run readiness checks again')
            config = self.access(data)
            self.runner(config).ready()
            if Settings(self.root).paused():
                raise ValueError('Reset is in progress; finish it before starting')
            current = self.setup.read()
            if self.setup.revision(current) != op['revision'] or (current.get('operation') or {}).get('id') != op['id']:
                raise StateError('Setup changed during verification')
            settings = Settings(self.root)
            settings.save_config(self.setup.settings().load())
            settings.save_observation(self.setup.settings().observation())
            config.update(enabled=True, merge_enabled=True)
            self.setup.save_runtime(config, active=True)
            self.update(op, phase='active', operation=None, error=None,
                        activation_request=op['id'], activation_revision=op['revision'])

    def reset(self, data):
        op = data['operation']
        with identity_effect_lock(self.database), controller_lock(self.root):
            current = self.setup.read()
            if current['generation'] != op['generation'] or (current.get('operation') or {}).get('id') != op['id']:
                raise StateError('Reset belongs to an earlier setup generation')
            waiting = self.retire(op)
            for job in active(self.database):
                domain, owner = self._domain(job['id'])
                job['fenced'] = True
                with self.database.write() as db:
                    save_in(db, domain, owner, job, self.setup.clock())
                self.runner(job['runner_config'], probe=domain == 'setup').reset(job)
                job['cleanup'] = True
                with self.database.write() as db:
                    save_in(db, domain, owner, job, self.setup.clock())
            with self.database.read_snapshot() as db:
                leases = db.execute('SELECT 1 FROM auxiliary_leases LIMIT 1').fetchone()
            if waiting == 'workers' or leases:
                return
            if waiting:
                self.update(op, error='Reset is waiting for GitHub effect reconciliation; history and credentials are retained.')
                return
            from .harnesses.accounts import reset_logins
            reset_logins(self.root)
            credentials = self.setup.credentials
            with credentials.locked():
                write_json(credentials.root / 'index.json', {})
                credentials._prune({})
                for pending in credentials.root.glob('pending-login-*.json'):
                    pending.unlink()
            now = self.setup.clock()
            # One commit retires operational config and grants, preserving identity,
            # lifecycle history, artifacts, and the selected database itself.
            with self.database.write() as db:
                writable(db)
                db.execute("UPDATE configuration SET active=0 WHERE active=1 AND domain IN ('factory.json','runtime.json','setup/factory.json','setup/runtime.json')")
                db.execute('UPDATE repositories SET enabled=0')
                self.retired_in(db)
                db.execute("UPDATE client_connections SET revoked_at=?,revocation_reason='setup_reset' WHERE revoked_at IS NULL", (now,))
                db.execute("UPDATE client_pairings SET status='denied' WHERE status IN ('pending','approved')")
                control_in(db, 'factory_active', False, now)
                # Keep the reset fence until the new generation is durably saved.
                audit_in(db, self.setup.clock, 'setup_reset_retired', request_id=op['id'])
            jobs = []
            self.update(op, generation=str(uuid.uuid4()), phase='setup', operation=None, apps={}, checks={}, repository_check=None, device_logins={},
                        probe_jobs=jobs, selected=None, provider_revision=None, provider_checks={}, provider_errors={},
                        probe_plan=[], probe_ids=[], readiness=None, qualification=None, error=None, owner='', account_type=None,
                        challenge=None, activation_request=None, activation_revision=None,
                        reset_receipt={'id': op['id'], 'generation': op['generation'], 'at': now})
            with self.database.write() as db:
                control_in(db, 'factory_paused', False, now)

    def _domain(self, identifier):
        with self.database.read_snapshot() as db:
            row = db.execute('SELECT domain,owner_id FROM auxiliary_executions WHERE id=?', (identifier,)).fetchone()
            return tuple(row)

    def tick(self):
        with self.database.write() as db:
            writable(db)
            now = self.setup.clock()
            db.execute("INSERT INTO runtime_controls(name,heartbeat_at,updated_at,details_json) VALUES('setup_service',?,?,'{}') "
                       'ON CONFLICT(name) DO UPDATE SET heartbeat_at=excluded.heartbeat_at,updated_at=excluded.updated_at', (now, now))
        from .installation_web import InstallationWeb
        InstallationWeb(self.root, setup=self.setup).tick()
        from .account_web import AccountWeb
        AccountWeb(self.root, setup=self.setup).tick()
        data = self.setup.read()
        op = data.get('operation')
        scoped = bool(op and op['action'] == 'harness_check' and op.get('providers') and data['phase'] == 'active')
        if op:
            if self.interrupt():
                return
            try:
                if op['action'] == 'reset':
                    self.reset(data)
                elif op['action'] == 'start':
                    self.start(data)
                else:
                    with identity_effect_lock(self.database):
                        self.check(data)
            except RunnerCapacity:
                if data.get('probe_jobs'):
                    self.wait_probe(data, op)
            except (OSError, ValueError, RuntimeError) as error:
                message = str(error) if isinstance(error, (ValueError, RunnerError, StateError)) else 'Setup operation failed; retry after checking service health'
                try:
                    changes = {} if op['action'] == 'reset' else {'operation': None}
                    latest = self.setup.read()
                    if op['action'] in ('check', 'harness_check') and any(not j['cleanup'] for j in latest['probe_jobs']):
                        for job in latest['probe_jobs']:
                            job['fenced'] = True
                        changes = {'probe_jobs': latest['probe_jobs'], 'probe_error': message}
                    elif op['action'] in ('check', 'harness_check'):
                        changes['checks'] = {key: 'failed' if value == 'checking' else value
                                             for key, value in latest['checks'].items()}
                    self.update(op, error=message, **changes)
                except StateError:
                    pass
            if not scoped:
                return
        settings = Settings(self.root)
        if settings.paused():
            if data['phase'] == 'setup' and data.get('reset_receipt'):
                with self.database.write() as db:
                    fence = db.execute("SELECT details_json FROM runtime_controls WHERE name='factory_paused'").fetchone()
                    if fence and json.loads(fence[0]).get('generation') != data['generation']:
                        control_in(db, 'factory_paused', False, self.setup.clock())
            return
        if data['phase'] == 'active':
            self.work(settings, op)


def service(root):
    """The service for the store in use. Only an installation that still has the old store loads the old core."""
    if required(root).core:
        return Service(root)
    from .factory.old_service import OldService
    return OldService(root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True)
    args = parser.parse_args()
    running = service(args.root)
    with open(Path(args.root) / 'state-setup-service.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        signal.signal(signal.SIGTERM, lambda *_: running.stop())
        try:
            while not running.stopping:
                try:
                    running.tick()
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                    # The reason is the whole value of this line: a cycle that
                    # cannot run repeats every two seconds, and an operator
                    # reading the log has nothing else to go on.
                    print('Supervisor enquiry failed; ownership retained for retry: '
                          + type(error).__name__ + ': ' + str(error), flush=True)
                time.sleep(2)
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    # Use the canonical module's classes, the ones every other module imports.
    from forge.setup_service import main as canonical_main
    canonical_main()
