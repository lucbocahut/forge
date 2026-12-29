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
import logging
import os
from pathlib import Path
import stat
import time

from ..factory.runner import RunnerCapacity, RunnerError, RunnerPreparationError, RunnerUnavailable
from ..factory.source_inputs import digest
from ..mirror.policy import MirrorError
from ..publication_artifacts import BaseObjects, PublicationClaim, inspect_output
from . import forms, work as works
from .types import Result, Template

LOG = logging.getLogger(__name__)


class OtherInputs(RunnerError):
    """This worker started with another fence or other inputs than its Run has. That never becomes right."""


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
        'SELECT r.*, l.container, l.container_id, l.slot, l.released_at, p.full_name, p.enabled '
        'FROM runs r JOIN leases l ON l.run_id = r.id '
        'JOIN repositories p ON p.id = r.repository_id WHERE r.id = ?', (run_id,)).fetchone()


def _deadline(row):
    return row['started_at'] + 60 * row['minutes_reserved']


def _manifest(row):
    """The inputs of a Run, which never change."""
    return dict(run_id=row['id'], work_id=row['work_id'], ordinal=row['ordinal'], template=row['template'],
                template_hash=row['template_hash'], provider=row['provider'], model=row['model'],
                base_oid=row['base_oid'], head_oid=row['input_oid'], scope_hash=row['scope_hash'])


def authority_in(db, run_id, now):
    """The Run that may start, get its login and use the mirror right now, or `session_revoked`.

    What let it start must still hold: this is the one place that says so.
    """
    row = _row(db, run_id)
    if (row is None or row['state'] == 'ended' or row['stopping'] or row['released_at'] is not None or _deadline(row) <= now
            or not row['enabled'] or row['work_id'] is not None and not _still_wanted(works.get(db, row['work_id']), row)):
        raise MirrorError('session_revoked')
    return dict(domain='run', job_id=run_id, execution_fence=row['fence'], deadline=_deadline(row),
                manifest=_manifest(row), repo_id=row['repository_id'], repo=row['full_name'])


def _still_wanted(work, row):
    kind, exact = row['returns'], (row['input_oid'], row['base_oid']) == (work.head_oid, work.base_oid)
    if work.state == 'finished' or work.problem or work.scope_hash != row['scope_hash']:
        return False
    if kind == 'plan' or works.changed_issues(work):  # Only a planner runs while a request is changed, and only then.
        return kind == 'plan' and bool(works.changed_issues(work))
    if kind == 'change':
        return work.approved and work.state == 'building'
    # A pull request from outside is judged without an approval. It has no issues.
    return (work.approved or not work.issues) and work.state == 'checking' and exact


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

def judge(job, template, capture, work=None, edited=False, interrupted=False, timed_out=False):
    """(ending, Result or None, fault or None, output commit or None) for one capture.

    Only an edit of the request makes a Run `stopped`. A fault is Forge's or the
    provider's. Anything else is the worker's own answer.
    """
    status = (capture.get('execution_envelope') or {}).get('harness_status')
    raw, result, output = capture.get('result'), None, None
    if raw is not None:
        try:
            result = forms.validate(raw, template, work)
        except forms.FormError as error:  # Its words are Forge's own, never the worker's.
            result = _failed(f'Its answer did not fit the form: {error}.')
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
        code, network, services = json.loads(row['access_json'])
        return dict(id=run_id, container=row['container'], container_id=row['container_id'], slot=row['slot'],
                    state=row['state'], fenced=row['state'] == 'ended', stopping=bool(row['stopping']), released=row['released_at'] is not None,
                    execution_fence=row['fence'], started_at=row['started_at'], deadline=_deadline(row), minutes=row['minutes_reserved'],
                    repo=row['full_name'], repo_id=row['repository_id'], base_oid=row['base_oid'],
                    provider=row['provider'], model=row['model'], manifest=_manifest(row),
                    role='build' if code == 'write' else 'read',  # Only a build has anything but its form collected.
                    work_id=row['work_id'], network=network, services=services)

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

    def _permitted(self, db, job):
        """Read again each time: an answer, a stop or a new scope may have come in between."""
        if not self.allowed():
            raise RunnerCapacity({'allowed': False, 'reason': 'paused'})  # Wait, as for a full host.
        try:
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
            if not job['fenced'] and not stop and self.clock() < job['deadline']:
                try:
                    if not self._launch(runner, job, launch):
                        stop = 'Its work changed before it started.'
                except RunnerCapacity:
                    pass  # The host is full right now. Nothing was started.
                except RunnerPreparationError as error:
                    fault = None if error.transient else 'forge'
                except RunnerUnavailable:
                    fault = 'provider'
                except OtherInputs:
                    fault = 'forge'  # `_finish` finds the same and says so.
                job = self.job(run_id)
            if not job['fenced'] and not self._finish(runner, job, template, stop, fault):
                return job['state']
            self._reset(runner, self.job(run_id))
            return 'released'

    def _launch(self, runner, job, launch):
        """False when permission is gone. Only a Run that never came near a start gets a container made."""
        job = {**job, 'note': {**launch, 'deadline': job['deadline'],
                               'input_manifest': {'base_oid': job['base_oid']}}}

        def permitted():
            with self.store.read_snapshot() as db:
                return self._permitted(db, job)
        current = runner.inspect(job)
        if current is None and job['state'] == 'starting':
            if not permitted():
                return False
            runner.create(job)
            current = runner.inspect(job)
        if current is None or current['status'] != 'created':
            return True  # It runs, or it ran and is gone: `_finish` knows.
        if not permitted():
            return False
        given = self._source(runner, job)['notes']['environment']['services']
        if sorted(given) != sorted(job['services']) or not set(given) <= set(current['services']):
            raise RunnerPreparationError('services_differ')
        runner.prepare(job)  # Hands over the login.
        with self.store.write() as db:  # Saved before Docker hears of it: from here on it may have started.
            if not self._permitted(db, job) or not works.mark_running(
                    db, job['id'], fence=job['execution_fence'], container_id=current['id']):
                return False
        runner.start(job)
        return True

    def _source(self, runner, job):
        """The frozen inputs this Run started with, also put on the job, when they are still this Run's own."""
        fence = job['execution_fence']  # As read in this pass. An edit gave a stopping Run a new one.
        record = runner.source_record(job)
        if record is None or record['source_input']['manifest_digest'] != digest(job['manifest']):
            raise OtherInputs('inputs_differ')
        if record['execution_fence'] != fence and not job['stopping']:
            raise OtherInputs('fence_differs')
        return record

    def _finish(self, runner, job, template, stop, fault):
        """Save how it ended, once it did. The container is still there when this returns."""
        current = runner.inspect(job)
        now, fence = self.clock(), job['execution_fence']
        exited = current is not None and current['status'] in ('exited', 'dead')
        never = current['status'] == 'created' if current else job['state'] == 'starting'
        lost = current is None and not never
        ended = exited and current['finished_at'] or now
        late = ended >= job['deadline']
        if fault and not never:
            raise RunnerError('A worker that started is never read as one that could not start')
        if not (exited or lost or late or stop or fault):
            return False
        capture, differs = None, None
        try:
            if current:
                self._source(runner, job)
            capture = runner.capture(job)
        except OtherInputs as error:  # Nothing it made is this Run's: none of it is read. Recovery decides.
            fault, differs = 'forge', str(error)
        if fault:
            ending = ('failed', None, fault, None)
        else:
            with self.store.read_snapshot() as db:
                work = works.get(db, job['work_id']) if job['work_id'] else None
            # A worker that never started did not use up its time: Forge could not start it.
            ending = judge(job, template, capture, work, job['stopping'], bool(stop) or lost, late and not never)
        ending, result, fault, output = ending
        if not differs:
            differs, keys = self._keys(runner, job, capture, output)
        if differs:  # Nothing of it is kept or sent.
            ending, result, fault, output = 'failed', None, 'forge', None
        ref = None if differs else self._keep(job, {**capture, 'keys': keys}, result, stop, output)
        # Without Docker's word on when it started, it counts from when its time was reserved.
        started = (current or {}).get('started_at') or job['started_at']
        minutes = 0 if never else min(job['minutes'], max(0, (ended - started) / 60))
        if fault == 'provider' and (((capture or {}).get('execution_envelope') or {}).get('provider_error') or {}).get('code') == 'auth':
            runner.distrust_login()
        with self.store.write() as db:
            if not works.end_run(db, job['id'], fence=fence, ending=ending, result=result, fault=fault,
                                 output_oid=output, minutes=minutes, log_ref=ref, now=now):
                return False  # Its request changed just now. The next pass reads the new fence and stops it.
            if fault == 'provider':
                self._rest(db, runner, job, capture, now)
            elif ((capture or {}).get('execution_envelope') or {}).get('harness_status') == 'ok':
                # It worked. A job from before the failure proves nothing about the time after it.
                db.execute('DELETE FROM provider_cooldowns WHERE account_ref=? AND observed_at<?', (self._account(runner, job), job['started_at']))
            self.settle(db, job['id'], now)
            if differs == 'key_in_output' and job['work_id'] and (work := works.get(db, job['work_id'])).state != 'finished':
                works.set_problem(db, work.id, version=work.version, key='leaked-key:' + job['id'],
                                  text='A worker tried to publish a key. Nothing was sent.')
        if differs:
            LOG.error('run %s: %s', job['id'], differs)  # Once: it has ended.
        return True

    def _keys(self, runner, job, capture, output):
        """(why nothing of this may be kept or None, what the publisher reads: 'absent' or why it cannot be published).

        It happens here, because the teardown forgets which keys the worker was given.
        """
        leaked = capture.pop('leaked', False)
        if output is None:
            return None, None  # Nothing to publish. What it said is kept scrubbed.
        if leaked:
            return 'key_in_output', None
        given, source = runner.delivered(job), job['source_input']
        if given is None:
            return 'keys_unknown', None
        with runner.source().git_store.locked(source['repository_id']) as path:
            base = BaseObjects(source['repository_id'], digest(source), 'sha1', (source['base_oid'], *source['input_oids']), path)
            try:
                inspect_output(capture['worktree_bundle'], output, source, base, secrets=given)
            except PublicationClaim as error:
                if error.code == 'key_in_output':
                    return error.code, None
                if error.code in ('verification_timeout', 'verification_unavailable'):
                    raise RunnerError('The output could not be checked yet') from None
                return None, error.payload()
        return None, 'absent'

    def _keep(self, job, capture, result, stop, output):
        bundle = capture.pop('worktree_bundle', None)
        kept = capture if job['role'] == 'build' else self._facts(job, capture, result)
        return self.captures.save(job['id'], {**kept, 'stopped': stop}, bundle if output else None)

    def _facts(self, job, capture, result):
        """All that is kept of a worker that only reads: its checked form, and what Docker and the harness say."""
        execution, raw = capture.get('execution') or {}, capture.get('result')
        return dict(result=asdict(result) if result else None, facts=dict(
            {key: execution.get(key) for key in ('started_at', 'finished_at', 'exit_code', 'oom_killed')},
            harness_status=(capture.get('execution_envelope') or {}).get('harness_status'),
            provider=job['provider'], model=job['model'],
            result_bytes=0 if raw is None else len(json.dumps(raw)), log_bytes=len(capture['logs'].encode())))

    @staticmethod
    def _account(runner, job):
        config = runner.config
        return config.get('provider_auth_file_env') or ','.join(config.get('provider_environment') or ()) or job['provider']

    def _rest(self, db, runner, job, capture, now):
        """Leave a provider that failed alone for a while. The failure itself stands until it works again."""
        error = (capture.get('execution_envelope') or {}).get('provider_error') or {}
        retry = error.get('retry_after') or runner.config.get('availability_retry_seconds', 300)
        db.execute('INSERT INTO provider_cooldowns(account_ref,provider,reason_code,retry_at,observed_at,source_job_id) '
                   'VALUES(?,?,?,?,?,?) ON CONFLICT(account_ref) DO UPDATE SET reason_code=excluded.reason_code, '
                   'retry_at=excluded.retry_at, observed_at=excluded.observed_at, source_job_id=excluded.source_job_id',
                   (self._account(runner, job), job['provider'], 'blocked_auth' if error.get('code') == 'auth' else 'provider_error',
                    now + retry, now, job['id']))

    def _reset(self, runner, job):
        """The runner revokes login and source first, then removes only what carries this Run's labels."""
        receipt = runner.reset(job)
        if receipt.get('container_absent') is not True or receipt.get('capacity_ready') is not True:
            raise RunnerError('Teardown remains unverified')
        with self.store.write() as db:
            works.release(db, job['id'], now=self.clock())
