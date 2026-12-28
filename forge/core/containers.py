"""One Run in one container: launch, watch, capture, reset, and find it again after a restart.

The order is what makes it safe. The Run, its fence and its container name are
saved before the container exists. What the worker made is saved before the
container is removed. A slot is free only once the container is proven gone. An
unclear answer from Docker raises, and the next pass looks again.
"""
from contextlib import contextmanager
from dataclasses import asdict
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import time

from ..factory.runner import RunnerCapacity, RunnerError, RunnerPreparationError, RunnerUnavailable
from ..factory.source_inputs import digest
from ..mirror.policy import MirrorError
from . import forms, work as works
from .types import Result, Template


@contextmanager
def exclusive(path):
    """One process at a time. A second one fails with BlockingIOError instead of waiting."""
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
            raise PermissionError('A lock must be an owned private file')
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(descriptor)


# Which Run a container, a mirror session or a login belongs to.

def _row(db, run_id):
    return db.execute(
        'SELECT r.*, l.container, l.container_id, l.slot, l.released_at, p.full_name, '
        'w.state AS work_state, w.scope_hash AS work_scope FROM runs r JOIN leases l ON l.run_id = r.id '
        'JOIN repositories p ON p.id = r.repository_id LEFT JOIN works w ON w.id = r.work_id '
        'WHERE r.id = ?', (run_id,)).fetchone()


def _deadline(row):
    return row['started_at'] + 60 * row['minutes_reserved']


def _manifest(row):
    """The inputs of a Run, which never change."""
    return dict(run_id=row['id'], work_id=row['work_id'], ordinal=row['ordinal'], template=row['template'],
                template_hash=row['template_hash'], provider=row['provider'], model=row['model'],
                base_oid=row['base_oid'], head_oid=row['input_oid'], scope_hash=row['scope_hash'])


def authority_in(db, run_id, now):
    """The Run that may use its container, the mirror and its login right now, or `session_revoked`."""
    row = _row(db, run_id)
    if (row is None or row['state'] == 'ended' or row['stopping'] or row['released_at'] is not None or _deadline(row) <= now
            or row['work_id'] is not None and (
                row['work_state'] == 'finished' or row['work_state'] == 'waiting' and row['returns'] != 'plan'
                or row['scope_hash'] != row['work_scope'])):
        raise MirrorError('session_revoked')
    return dict(domain='run', job_id=run_id, execution_fence=row['fence'], deadline=_deadline(row),
                manifest=_manifest(row), repo_id=row['repository_id'], repo=row['full_name'])


# What a worker left behind, kept as private files that are named by their content.

class Captures:
    def __init__(self, root):
        self.root = Path(root) / 'state/runs'

    def _write(self, path, content):
        """On disk, complete and private, once this returns."""
        pending = path.with_name(path.name + '.pending')
        pending.unlink(missing_ok=True)
        with os.fdopen(os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), 'wb') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.rename(pending, path)
        descriptor = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def _add(self, directory, content, suffix):
        name = hashlib.sha256(content).hexdigest()
        self._write(directory / (name + suffix), content)
        return name

    def save(self, run_id, capture, bundle):
        """-> the reference that goes on the Run. Everything is on disk when this returns."""
        directory = self._directory(run_id)
        record = {**capture, 'bundle': self._add(directory, bundle, '.bundle') if bundle else None}
        return directory.name + '/' + self._add(directory, json.dumps(record, sort_keys=True).encode(), '.json')

    def begin(self, run_id, template, launch):
        """Call it in the transaction of start_run: no Run is ever saved without its assignment."""
        self._write(self._directory(run_id) / 'begun', json.dumps(dict(template=asdict(template), launch=launch)).encode())

    def begun(self, run_id):
        """(Template, launch) as they were when the Run started, whatever version of Forge runs now."""
        value = json.loads((self._directory(run_id) / 'begun').read_bytes())
        fields = {key: tuple(item) if isinstance(item, list) else item for key, item in value['template'].items()}
        return Template(**fields), value['launch']

    def _directory(self, run_id):
        directory = self.root / hashlib.sha256(run_id.encode()).hexdigest()[:32]
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        return directory

    def _read(self, directory, name, suffix):
        content = (self.root / directory / (name + suffix)).read_bytes()
        if hashlib.sha256(content).hexdigest() != name:
            raise ValueError('A saved capture changed')
        return content

    def capture(self, ref):
        return json.loads(self._read(*ref.split('/'), '.json'))

    def bundle(self, ref):
        return self._read(ref.split('/')[0], self.capture(ref)['bundle'], '.bundle')


# How a Run ended.

UNREADABLE = 'A person could not read what it says about a risk.'

def judge(job, template, capture, work=None, edited=False, interrupted=False, timed_out=False, last=False):
    """(ending, Result or None, fault or None, output commit or None) for one capture.

    Only an edit of the request makes a Run `stopped`. A fault is Forge's or the
    provider's. Anything else is the worker's own answer.
    `last`: this check already ran again because a person could not read its answer.
    """
    status = (capture.get('execution_envelope') or {}).get('harness_status')
    raw, result, output = capture.get('result'), None, None
    if raw is not None:
        try:
            result = forms.validate(raw, template, work, last=last)
        except forms.UnreadableConcern:
            result = _failed(UNREADABLE)
        except ValueError:
            result = _failed('Its answer did not fit the form.')
    if result and result.outcome == 'done' and template.returns == 'change':
        if _export_matches(job, capture, result.commit):
            output = result.commit
        else:
            result = _failed('Its commit could not be taken out of the worker as it named it.')
    if edited:
        return 'stopped', None, None, output
    if interrupted:
        return 'failed', None, 'forge', None
    if status == 'provider_error':
        return 'failed', None, 'provider', None
    if timed_out or status == 'timeout':
        return 'failed', _failed('It ran out of time.'), None, None
    if status != 'ok' or result is None or (capture.get('execution') or {}).get('oom_killed'):
        return 'failed', None, 'forge', None
    return result.outcome, result, None, output


def _failed(why):
    return Result('failed', 'The worker did not finish.', why=why)


def _export_matches(job, capture, commit):
    """The trusted export receipt, the captured bundle and this Run's inputs are one and the same."""
    bundle, source = capture.get('worktree_bundle'), job.get('source_input')
    return bool(bundle and source and capture.get('export_receipt') == dict(
        version=1, job_id=job['id'], input_manifest_hash=digest(job['manifest']), base_oid=job['base_oid'],
        local_head_oid=commit, object_format=source['object_format'], source_digest=digest(source),
        bundle_digest=hashlib.sha256(bundle).hexdigest(), bundle_size=len(bundle)))


class Containers:
    """`runner(provider, model)` gives the kept ContainerRunner for that account.

    `settle(db, run_id, now)` runs in the transaction that ends a Run, so a verdict
    and the Run that gave it are saved together. `allowed()` is read again before
    every step of a launch; while it is False, nothing new gets a login or starts.
    """

    def __init__(self, store, runner, *, root, settle=lambda db, run_id, now: None,
                 allowed=lambda: True, clock=time.time):
        self.store, self.runner, self.settle, self.allowed, self.clock = store, runner, settle, allowed, clock
        self.captures = Captures(root)
        self.facts = {}

    def job(self, run_id):
        """The Run in the words of the kept runner. Fenced means: its end is saved."""
        with self.store.read_snapshot() as db:
            row = _row(db, run_id)
        code, network, _ = json.loads(row['access_json'])
        return dict(id=run_id, container=row['container'], container_id=row['container_id'], slot=row['slot'],
                    state=row['state'], fenced=row['state'] == 'ended', stopping=bool(row['stopping']), released=row['released_at'] is not None,
                    execution_fence=row['fence'], deadline=_deadline(row), minutes=row['minutes_reserved'],
                    repo=row['full_name'], repo_id=row['repository_id'], base_oid=row['base_oid'],
                    provider=row['provider'], model=row['model'], manifest=_manifest(row),
                    role='build' if code == 'write' else 'read',  # Only a build has anything but its form collected.
                    work_id=row['work_id'], network=network)

    def held(self):
        """Every Run whose container is not proven gone, oldest first. This is also the restart recovery."""
        with self.store.read_snapshot() as db:
            return [row[0] for row in db.execute('SELECT run_id FROM leases WHERE released_at IS NULL ORDER BY acquired_at')]

    def image_facts(self, provider, model):
        """The tools the worker image recorded about itself. The image is pinned, so once is enough."""
        runner = self.runner(provider, model)
        image = runner.config['image']
        if image not in self.facts:
            self.facts[image] = runner.call(
                ['run', '--rm', '--pull=never', '--network', 'none', '--read-only', '--user', '1000:1000',
                 '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--pids-limit', '64', '--memory', '256m',
                 '--entrypoint', '/bin/cat', image, '/opt/forge/tools.json'], max_output=65536).stdout.decode()
        return self.facts[image]

    def room(self, provider, model):
        """Whether this host has memory for one more worker. Asked before a Run is saved, whose time then runs."""
        return self.runner(provider, model).capacity()['allowed'] is True

    def _may_launch(self, job):
        """Read again each time: an answer, a stop or a new scope may have come in between."""
        try:
            with self.store.read_snapshot() as db:
                return authority_in(db, job['id'], self.clock())['execution_fence'] == job['execution_fence']
        except MirrorError:
            return False

    def step(self, run_id, stop=None):
        """Bring one Run forward -> starting, running or released. Raises while Docker's answer is unclear."""
        with exclusive(self.store.root / '.containers.lock'):
            job = self.job(run_id)
            if job['released']:
                return 'released'
            runner, fault = self.runner(job['provider'], job['model']), None
            template, launch = self.captures.begun(run_id)
            if job['stopping']:
                stop = 'Its request changed.'
            if job['state'] == 'starting' and not stop and self.clock() < job['deadline']:
                try:
                    if not self._launch(runner, job, launch):
                        stop = 'Its work changed before it started.'
                except RunnerCapacity:
                    pass  # The host is full right now. Nothing was started.
                except RunnerPreparationError as error:
                    fault = None if error.transient else 'forge'
                except RunnerUnavailable:
                    fault = 'provider'
                job = self.job(run_id)
            if not job['fenced'] and not self._finish(runner, job, template, stop, fault):
                return job['state']
            self._reset(runner, self.job(run_id))
            return 'released'

    def _launch(self, runner, job, launch):
        """False when permission is gone. The container is found by its name, however far a lost launch got."""
        def allowed():
            if not self.allowed():
                raise RunnerCapacity({'allowed': False, 'reason': 'paused'})  # Wait, as for a full host.
            return self._may_launch(job)

        job = {**job, 'note': {**launch, 'deadline': job['deadline'],
                               'input_manifest': {'base_oid': job['base_oid']}}}
        current = runner.inspect(job)
        if (current is None or current['status'] == 'created') and not allowed():
            return False
        if current is None:
            runner.create(job)
            current = runner.inspect(job)
        if current and current['status'] == 'created':
            if not allowed():
                return False
            runner.prepare(job)  # Hands over the login.
            if not allowed():
                return False
            runner.start(job)
            current = runner.inspect(job)
        if current and current['status'] != 'created':
            with self.store.write() as db:
                works.mark_running(db, job['id'], fence=job['execution_fence'], container_id=current['id'])
        return True

    def _finish(self, runner, job, template, stop, fault):
        """Save how it ended, once it did. The container is still there when this returns."""
        current = runner.inspect(job)
        now = self.clock()
        exited = current is not None and current['status'] in ('exited', 'dead')
        lost = current is None and job['state'] == 'running'
        late = now >= job['deadline'] and not exited
        if fault and current and current['status'] != 'created':
            raise RunnerError('A worker that started is never read as one that could not start')
        if not (exited or lost or late or stop or fault):
            return False
        fence = job['execution_fence']  # As read in this pass. The source record puts back the one it started with.
        runner.source_record(job)  # Adds the frozen source that an export must match.
        capture = runner.capture(job)
        if fault:
            ending = ('failed', None, fault, None)
        else:
            # A worker that never started did not use up its time: Forge could not start it.
            never = current is None or current['status'] == 'created'
            with self.store.read_snapshot() as db:
                work = works.get(db, job['work_id']) if job['work_id'] else None
                last = self._unreadable_before(db, job['id'])
            ending = judge(job, template, capture, work, job['stopping'], bool(stop), late and not never, last)
        ending, result, fault, output = ending
        # A worker that only reads hands over its form and nothing else.
        bundle = capture.pop('worktree_bundle', None) if output else None
        capture.pop('worktree_bundle', None)
        ref = self.captures.save(job['id'], {**capture, 'stopped': stop}, bundle)
        started = (current or {}).get('started_at')
        ended = (current or {}).get('finished_at') if exited else None
        minutes = min(job['minutes'], max(0, ((ended or now) - started) / 60)) if started else 0
        with self.store.write() as db:
            if not works.end_run(db, job['id'], fence=fence, ending=ending, result=result, fault=fault,
                                 output_oid=output, minutes=minutes, log_ref=ref, now=now):
                return False  # Its request changed just now. The next pass reads the new fence and stops it.
            if fault == 'provider':
                self._rest(db, runner, job, capture, now)
            self.settle(db, job['id'], now)
        return True

    @staticmethod
    def _unreadable_before(db, run_id):
        """Whether this check of this exact version was already repeated for an answer nobody could read."""
        return db.execute(
            'SELECT 1 FROM runs r JOIN runs o ON o.work_id=r.work_id AND o.returns=r.returns AND o.input_oid=r.input_oid '
            "AND o.base_oid=r.base_oid AND o.scope_hash=r.scope_hash WHERE r.id=? AND o.id!=r.id AND o.ending='failed' "
            "AND o.result_json ->> '$.why' = ?", (run_id, UNREADABLE)).fetchone() is not None

    def _rest(self, db, runner, job, capture, now):
        """Leave a provider that failed alone for a while."""
        config = runner.config
        error = (capture.get('execution_envelope') or {}).get('provider_error') or {}
        account = config.get('provider_auth_file_env') or ','.join(config.get('provider_environment') or ()) or job['provider']
        retry = error.get('retry_after') or config.get('availability_retry_seconds', 300)
        db.execute('INSERT INTO provider_cooldowns(account_ref,provider,reason_code,retry_at,observed_at,source_job_id) '
                   'VALUES(?,?,?,?,?,?) ON CONFLICT(account_ref) DO UPDATE SET reason_code=excluded.reason_code, '
                   'retry_at=excluded.retry_at, observed_at=excluded.observed_at, source_job_id=excluded.source_job_id',
                   (account, job['provider'], 'blocked_auth' if error.get('code') == 'auth' else 'provider_error',
                    now + retry, now, job['id']))

    def _reset(self, runner, job):
        """The runner revokes login and source first, then removes only what carries this Run's labels."""
        receipt = runner.reset(job)
        if receipt.get('container_absent') is not True or receipt.get('capacity_ready') is not True:
            raise RunnerError('Teardown remains unverified')
        with self.store.write() as db:
            works.release(db, job['id'], now=self.clock())
