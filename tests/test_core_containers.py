"""Workers: behaviors 1 to 14 of the safety list. The login code of 15 did not change: tests/test_job_secrets.py."""
import base64
from dataclasses import asdict, replace
from datetime import datetime, timezone
import json
import unittest
from unittest import mock

from forge.core import templates, work as works
from forge.core.containers import authority_in, exclusive
from forge.factory.runner import RunnerCapacity, RunnerError
from forge.factory.worker_boundary import BoundaryError
from forge.mirror.policy import MirrorError
from tests.core_fixture import CoreCase


class ContainerTests(CoreCase):
    def start(self, name='builder', **values):
        self.approve()
        run = self.begin(name, **values)
        self.assertEqual(self.containers.step(run.id), 'running')
        return run

    def logged_in(self):
        return any(path.endswith('credentials.json') for _, path in self.docker.files)

    def test_a_build_from_start_to_a_free_slot(self):
        run = self.start()
        head = self.finish_build(run)
        self.assertEqual(self.containers.step(run.id), 'released')
        ended = self.last()
        self.assertEqual((ended.ending, ended.output_oid, ended.fault), ('done', head, None))
        self.assertEqual(ended.minutes, 10)
        self.assertFalse(any(self.docker.resources.values()))

    def test_01_the_launch_is_saved_first_and_a_lost_container_is_found_by_its_name(self):
        self.approve()
        run = self.begin()
        self.assertEqual(self.sql('SELECT container FROM leases')[0][0][:10], 'forge-job-')
        self.assertFalse(self.docker.workers())
        lost = []

        def lose(args):  # Docker creates it, and the answer is lost.
            if args[0] == 'create' and 'forge-job-' in args[args.index('--name') + 1] and not lost:
                lost.append(self.docker.worker(args, None))
                raise OSError('gone')
        self.docker.before = lose
        with self.assertRaises(RunnerError):
            self.containers.step(run.id)
        self.assertEqual(self.last().state, 'starting')
        self.restart()
        self.assertEqual(self.containers.held(), [run.id])
        self.assertEqual(self.containers.step(run.id), 'running')
        self.assertEqual(len(self.docker.workers()), 1)

    def test_02_a_container_with_other_labels_is_not_used(self):
        run = self.start()
        for label in ('forge.execution', 'forge.slot'):
            labels = self.worker()['Config']['Labels']
            saved, labels[label] = labels[label], 'other'
            with self.subTest(label), self.assertRaises(RunnerError):
                self.containers.step(run.id)
            labels[label] = saved
            self.assertEqual(self.last().state, 'running')

    def test_02_a_container_with_another_id_is_not_used(self):
        run = self.start()
        self.worker()['Id'] = 'b' * 64
        with self.assertRaises(RunnerError):
            self.containers.step(run.id)
        self.assertEqual(len(self.docker.workers()), 1)

    def dropped_when(self, ready):
        """The Work is dropped at the first moment of the launch when `ready()` holds."""
        key = self.approve()
        run = self.begin()

        def drop(args):
            if self.work().state != 'finished' and ready():
                self.do(works.drop, key, version=self.work().version, why='No longer wanted', now=self.now)
        self.docker.before = drop
        for _ in range(3):  # A refusal may first show as an unclear answer.
            try:
                self.containers.step(run.id)
            except RunnerError:
                pass
        self.assertFalse(any(args[0] == 'start' and len(args[1]) == 64 for args in self.docker.log))
        self.assertFalse(self.docker.workers())
        self.assertEqual(self.containers.held(), [])

    def test_03_permission_is_read_again_before_the_login_is_handed_over(self):
        self.dropped_when(lambda: bool(self.docker.workers()))
        self.assertFalse(self.logged_in())

    def test_03_permission_is_read_again_before_the_start(self):
        self.dropped_when(self.logged_in)
        self.assertTrue(self.logged_in())

    def test_03_a_pause_holds_a_launch_and_does_not_end_it(self):
        self.approve()
        run = self.begin()
        self.containers.allowed = lambda: False
        self.assertEqual(self.containers.step(run.id), 'starting')
        self.assertFalse(self.docker.workers())
        self.containers.allowed = lambda: True
        self.assertEqual(self.containers.step(run.id), 'running')

    def test_04_an_unknown_answer_never_means_gone(self):
        run = self.start()
        self.docker.broken = True
        with self.assertRaises(RunnerError):
            self.containers.step(run.id)
        self.assertEqual((self.last().state, self.containers.held()), ('running', [run.id]))
        self.docker.broken = False
        del self.docker.resources['container'][self.worker()['Name'][1:]]  # A clear answer: it is not there.
        self.containers.step(run.id)
        self.assertEqual((self.last().ending, self.last().fault), ('failed', 'forge'))

    def test_05_one_process_at_a_time(self):
        run = self.start()
        with exclusive(self.store.root / '.containers.lock'):
            with self.assertRaises(BlockingIOError):
                self.containers.step(run.id)
            with self.effects.lock(), self.assertRaises(BlockingIOError):  # GitHub's lock is another one.
                self.effects.flush(self.work().id, lambda public: "")

    def test_06_and_07_the_result_and_the_end_are_saved_before_anything_is_removed(self):
        run = self.start()
        self.finish_build(run)

        def check(args):
            if args[0] == 'rm':
                self.assertEqual((self.last().state, self.last().ending), ('ended', 'done'))
                self.assertTrue(self.containers.captures.bundle(self.sql('SELECT log_ref FROM runs')[0][0]))
                raise OSError('lost')
        self.docker.before = check
        with self.assertRaises(RunnerError):
            self.containers.step(run.id)
        self.docker.before = lambda args: None
        self.restart()
        self.assertEqual(self.containers.step(run.id), 'released')

    def test_07_the_runner_refuses_a_reset_without_a_saved_end(self):
        run = self.start()
        with self.assertRaisesRegex(RunnerError, 'fencing'):
            self.containers.runner('codex', None).reset(self.containers.job(run.id))

    def test_08_the_source_is_revoked_before_the_container_goes(self):
        run = self.start()
        self.finish_build(run)
        seen = []
        self.docker.before = lambda args: args[0] == 'rm' and seen.append(self.sources.mirror.prepared(run.id)['revoked_at'])
        self.containers.step(run.id)
        self.assertTrue(seen and seen[0] is not None)

    def test_09_the_slot_stays_taken_until_the_container_is_proven_gone(self):
        run = self.start()
        self.finish_build(run)
        remove = self.docker.worker
        self.docker.worker = lambda args, given: '' if args[0] == 'rm' else remove(args, given)  # Says yes, does nothing.
        with self.assertRaises(RunnerError):
            self.containers.step(run.id)
        self.assertEqual((self.last().state, self.containers.held()), ('ended', [run.id]))
        self.docker.worker = remove
        self.assertEqual(self.containers.step(run.id), 'released')
        self.assertEqual(self.containers.held(), [])

    def test_10_every_resource_is_checked_before_any_is_removed(self):
        run = self.start()
        self.finish_build(run)
        next(iter(self.docker.resources['volume'].values()))['Labels']['forge.boundary'] = 'other'
        endpoints = [name for name in self.docker.resources['container'] if name.startswith('forge-boundary-')]
        with self.assertRaises((RunnerError, BoundaryError)):
            self.containers.step(run.id)
        self.assertEqual(list(self.docker.resources['container']), endpoints)
        self.assertEqual(self.containers.held(), [run.id])

    def test_11_a_build_counts_only_with_its_exact_inputs(self):
        for field, value in (('job_id', 'other'), ('source_digest', 'f' * 64), ('bundle_digest', 'f' * 64)):
            with self.subTest(field):
                if not self.snapshot().works:
                    self.approve()
                run = self.begin()
                self.containers.step(run.id)
                self.finish_build(run, **{field: value})
                self.containers.step(run.id)
                self.assertEqual((self.last().ending, self.last().output_oid), ('failed', None))

    def test_11_an_old_fence_changes_nothing(self):
        run = self.start()
        self.assertFalse(self.do(works.end_run, run.id, fence='old', ending='stopped', minutes=1, now=self.now))
        self.assertEqual(self.last().state, 'running')

    def edit(self, body='Something else.'):
        self.do(works.observe_issue, 1, 1, title='Add alerts', body=body, closed=False, now=self.now)

    def test_11_a_changed_request_stops_its_worker_and_keeps_the_commit(self):
        run = self.start()
        self.finish_build(run)
        self.edit()
        self.assertEqual(self.containers.step(run.id), 'released')
        self.assertEqual(self.last().ending, 'stopped')
        self.assertIsNotNone(self.last().output_oid)
        self.assertFalse(any(self.docker.resources.values()))  # Found by the fence it started with.

    def test_11_a_change_while_the_result_is_saved_wins(self):
        run = self.start()
        self.finish_build(run)
        save = self.containers.captures.save

        def late(*args):
            self.containers.captures.save = save
            self.edit()
            return save(*args)
        self.containers.captures.save = late
        self.assertEqual(self.containers.step(run.id), 'running')
        self.assertTrue(self.docker.workers())  # Not saved, so not reset.
        self.assertEqual(self.containers.step(run.id), 'released')
        self.assertEqual(self.last().ending, 'stopped')

    def test_03_a_changed_request_never_starts_its_worker(self):
        self.approve()
        run = self.begin()
        self.edit()
        self.assertEqual(self.containers.step(run.id), 'released')
        self.assertEqual((self.last().ending, self.docker.workers()), ('stopped', {}))

    def test_only_an_edit_makes_a_run_stopped(self):
        run = self.start()
        self.assertEqual(self.containers.step(run.id, stop='Something else comes first.'), 'released')
        self.assertEqual((self.last().ending, self.last().fault, self.last().output_oid), ('failed', 'forge', None))

    def test_12_the_assignment_never_changes_and_a_revoked_session_stays_revoked(self):
        run = self.start()
        before = self.sources.mirror.prepared(run.id)
        self.restart()
        self.containers.step(run.id)
        self.assertEqual(self.sources.mirror.prepared(run.id)['source_input'], before['source_input'])
        self.sources.mirror.revoke(before['session_id'])
        with self.assertRaisesRegex(MirrorError, 'session_revoked'):
            self.sources.prepare(self.containers.job(run.id), {})

    def test_12_authority_ends_with_the_run_its_scope_and_its_time(self):
        run = self.start()
        with self.store.read_snapshot() as db:
            self.assertEqual(authority_in(db, run.id, self.now)['execution_fence'], run.fence)
            with self.assertRaises(MirrorError):
                authority_in(db, run.id, run.started_at + 60 * run.minutes_reserved)
        self.sql('UPDATE works SET scope_hash=?', 'f' * 64)
        with self.store.read_snapshot() as db, self.assertRaises(MirrorError):
            authority_in(db, run.id, self.now)

    def test_14_secrets_are_on_disk_before_delivery_and_scrubbed_from_the_result(self):
        self.approve()
        run, seen = self.begin(), []
        self.docker.before = lambda args: args[:2] == ['cp', '-a'] and seen.extend((self.root / 'state/factory/job-secrets').glob('*.json'))
        self.containers.step(run.id)
        self.assertTrue(seen)
        self.finish(run, 'change', None, outcome='failed', why='It printed provider-secret-value.')
        self.containers.step(run.id)
        self.assertEqual(self.last().result.why, 'It printed [REDACTED].')
        saved = b''.join(path.read_bytes() for path in (self.root / 'state/runs').rglob('*') if path.is_file())
        self.assertNotIn(b'provider-secret-value', saved)

    def test_a_worker_that_only_reads_hands_over_its_form_and_nothing_else(self):
        self.published()
        run = self.begin('reviewer', provider='claude')
        self.containers.step(run.id)
        self.finish(run, 'verdict', dict(verdict='pass', findings=[]), files=[('/work/output.bundle', b'smuggled')])
        self.docker.log.clear()
        self.containers.step(run.id)
        capture = self.containers.captures.capture(self.sql('SELECT log_ref FROM runs WHERE id=?', run.id)[0][0])
        self.assertEqual((self.last().ending, self.last().output_oid, capture['bundle']), ('done', None, None))
        self.assertNotIn('worktree_bundle', capture)
        self.assertFalse(any('output.bundle' in part for args in self.docker.log for part in args))

    def refused_before(self, ready, change, name='builder', provider='codex'):
        """`change()` happens at the first moment of the launch when `ready()` holds: the worker never starts."""
        run, done = self.begin(name, provider=provider), []

        def act(args):
            if not done and ready():
                done.append(change())
        self.docker.before = act
        self.docker.files.clear()
        for _ in range(3):  # A refusal may first show as an unclear answer.
            try:
                self.containers.step(run.id)
            except RunnerError:
                pass
        self.docker.before = lambda args: None
        self.assertTrue(done)
        self.assertEqual((self.last().state, self.last().ending, self.containers.held()), ('ended', 'failed', []))
        self.assertEqual(self.last().minutes, 0)

    CHANGES = {
        'no approval': 'UPDATE works SET approval_json=NULL',
        'a problem': "UPDATE works SET problem='Broken',problem_key='x'",
        'another scope': "UPDATE works SET scope_hash=printf('%064d',1)",
        'repository off': 'UPDATE repositories SET enabled=0',
        'changed issue': "UPDATE work_issues SET latest_hash=printf('%064d',1)",
    }

    def test_03_authority_covers_everything_that_let_the_run_start(self):
        for name, change in self.CHANGES.items():
            for ready in (lambda: True, lambda: bool(self.docker.workers())):
                with self.subTest(name):
                    self.setUp()
                    self.approve()
                    self.refused_before(ready, lambda: self.sql(change))
                    self.assertFalse(self.logged_in())
        self.setUp()
        self.published()
        self.refused_before(lambda: bool(self.docker.workers()), lambda: self.sql("UPDATE works SET head_oid=?", 'e' * 40),
                            'reviewer', 'claude')
        self.assertFalse(self.logged_in())

    def test_03_the_last_word_before_the_start_is_authority(self):
        self.approve()
        self.refused_before(self.logged_in, lambda: self.sql(self.CHANGES['a problem']))
        self.assertTrue(self.logged_in())

    def test_03_a_planner_without_a_work_needs_its_repository_and_its_time(self):
        run = self.begin('planner', planner=True)
        with self.store.read_snapshot() as db:
            self.assertEqual(authority_in(db, run.id, self.now)['job_id'], run.id)
            with self.assertRaises(MirrorError):
                authority_in(db, run.id, run.started_at + 60 * run.minutes_reserved)
        self.sql(self.CHANGES['repository off'])
        with self.store.read_snapshot() as db, self.assertRaises(MirrorError):
            authority_in(db, run.id, self.now)

    def test_services_are_exactly_those_the_template_declares(self):
        for declared, given, image, starts in (((), [], '', True), (('postgres',), ['postgres'], 'mongodb,postgres,redis', True),
                                               ((), ['postgres'], 'postgres', False), (('postgres',), [], 'postgres', False),
                                               (('postgres',), ['postgres'], '', False)):
            with self.subTest(declared=declared, given=given, image=image):
                self.setUp()
                self.approve()
                self.templates['builder'] = replace(self.templates['builder'], services=declared)
                self.docker.services = image
                with mock.patch.object(templates, 'launch', side_effect=lambda *a, launch=templates.launch, **k: {
                        **launch(*a[:2]), 'environment': {'services': given}}):
                    with mock.patch.object(templates, '_of', return_value=self.templates['builder']):
                        run = self.begin()
                self.assertEqual(self.containers.job(run.id)['services'], list(declared))
                self.assertEqual(self.containers.step(run.id), 'running' if starts else 'released')
                self.assertEqual(self.logged_in(), starts)

    def test_a_worker_that_may_have_started_is_never_started_twice(self):
        for vanished in (True, False):
            with self.subTest(vanished=vanished):
                self.setUp()
                self.approve()
                run, create = self.begin(), self.docker.worker

                def crash(args, given):
                    out = create(args, given)
                    if args[0] == 'start' and len(args[1]) == 64:
                        raise OSError('Forge is gone')
                    return out
                self.docker.worker = crash
                with self.assertRaises(RunnerError):
                    self.containers.step(run.id)
                self.docker.worker = create
                if vanished:
                    del self.docker.resources['container'][self.worker()['Name'][1:]]
                self.restart()
                self.now += 300
                self.assertEqual(self.containers.step(run.id), 'released' if vanished else 'running')
                self.assertEqual(len([a for a in self.docker.log if a[0] == 'create' and 'forge-job-' in a[a.index('--name') + 1]]), 1)
                if vanished:
                    self.assertEqual((self.last().ending, self.last().fault, self.last().minutes), ('failed', 'forge', 5))

    def test_a_worker_that_was_created_and_not_started_is_started_later(self):
        self.approve()
        run, begin = self.begin(), self.docker.worker
        self.docker.worker = lambda args, given: (_ for _ in ()).throw(OSError()) if args[0] == 'start' and len(args[1]) == 64 else begin(args, given)
        with self.assertRaises(RunnerError):
            self.containers.step(run.id)
        self.docker.worker = begin
        self.restart()
        self.assertEqual(self.containers.step(run.id), 'running')
        self.assertEqual(self.worker()['State']['Status'], 'running')

    def at(self, seconds):
        return datetime.fromtimestamp(seconds, timezone.utc).isoformat()

    def test_late_is_late_also_when_it_is_seen_afterwards(self):
        for beyond, ending in ((-1, 'done'), (0, 'failed'), (60, 'failed')):
            with self.subTest(beyond=beyond):
                self.setUp()
                run = self.start()
                deadline = run.started_at + 60 * run.minutes_reserved
                self.finish_build(run)
                self.worker()['State'].update(StartedAt=self.at(run.started_at), FinishedAt=self.at(deadline + beyond))
                self.now = deadline + 3600
                self.containers.step(run.id)
                self.assertEqual((self.last().ending, self.last().fault), (ending, None))
                self.assertAlmostEqual(self.last().minutes, run.minutes_reserved + min(0, beyond / 60), 3)
                self.assertEqual(self.last().output_oid is None, ending == 'failed')

    def test_a_vanished_worker_costs_the_time_it_may_have_used(self):
        for after, minutes in ((600, 10), (10 ** 6, None)):
            with self.subTest(after=after):
                self.setUp()
                run = self.start()
                del self.docker.resources['container'][self.worker()['Name'][1:]]
                self.now = run.started_at + after
                self.containers.step(run.id)
                self.assertEqual((self.last().ending, self.last().fault, self.last().minutes),
                                 ('failed', 'forge', minutes or run.minutes_reserved))

    def damage(self, run, name):
        """What the schema refuses, done anyway."""
        trigger, column = dict(fence_differs=('run_fenced_once', 'fence'), inputs_differ=('run_inputs_stay', 'scope_hash'))[name]
        self.sql(f'DROP TRIGGER IF EXISTS {trigger}')
        self.sql(f"UPDATE runs SET {column}='another' WHERE id=?", run.id)

    def test_11_other_inputs_or_another_fence_end_the_run_as_a_fault_and_keep_nothing(self):
        self.approve()
        for name, started in (('fence_differs', True), ('inputs_differ', True), ('inputs_differ', False)):
            with self.subTest(name, started=started):
                run = self.begin()
                if started:
                    self.containers.step(run.id)
                    self.finish_build(run)
                else:  # Created, and then the host was full.
                    self.containers.runner = lambda *given, real=self.containers.runner: mock.Mock(
                        wraps=real(*given), config=self.config, prepare=mock.Mock(side_effect=RunnerCapacity({'allowed': False})))
                    self.assertEqual(self.containers.step(run.id), 'starting')
                    self.restart()
                worker, saved = self.worker()['Id'], set((self.root / 'state/runs').rglob('*'))
                self.damage(run, name)
                self.docker.log.clear()
                with self.assertLogs('forge.core.containers', 'ERROR') as seen:
                    self.assertEqual(self.containers.step(run.id), 'released')
                    self.assertEqual(self.containers.held(), [])
                    self.assertEqual(self.containers.step(run.id), 'released')
                self.assertEqual(seen.output, [f'ERROR:forge.core.containers:run {run.id}: {name}'])
                last = next(r for r in self.snapshot().runs if r.id == run.id)
                self.assertEqual((last.state, last.ending, last.fault, last.result, last.output_oid), ('ended', 'failed', 'forge', None, None))
                self.assertEqual(self.sql('SELECT log_ref FROM runs WHERE id=?', run.id), [(None,)])
                self.assertEqual(set((self.root / 'state/runs').rglob('*')), saved)
                self.assertFalse([args for args in self.docker.log if args[0] == 'logs' or args[0] == 'cp' and '/work/result.json' in args[1]])
                self.assertEqual([args[-1] for args in self.docker.log if args[0] == 'rm'], [worker])
                self.assertFalse(any(self.docker.resources.values()))

    def test_11_a_changed_request_with_other_inputs_ends_stopped_and_keeps_nothing(self):
        run = self.start()
        self.finish_build(run)
        self.edit()
        self.damage(run, 'inputs_differ')
        with self.assertLogs('forge.core.containers', 'ERROR'):
            self.assertEqual(self.containers.step(run.id), 'released')
        self.assertEqual((self.last().ending, self.last().output_oid), ('stopped', None))

    def nothing_left(self, run, why, seen):
        self.assertEqual(seen.output, [f'ERROR:forge.core.containers:run {run.id}: {why}'])
        last = self.last()
        self.assertEqual((last.ending, last.fault, last.result, last.output_oid), ('failed', 'forge', None, None))
        self.assertEqual(self.sql('SELECT log_ref FROM runs WHERE id=?', run.id), [(None,)])
        self.assertFalse([path for path in (self.root / 'state/runs').rglob('*') if path.suffix in ('.bundle', '.json')])
        self.assertEqual(self.containers.held(), [])
        self.assertFalse(self.hub.writes)
        key = self.environ['OPENAI_API_KEY']
        self.assertNotIn(key, '\n'.join(self.store_dump()))

    def store_dump(self):
        with self.store.read_snapshot() as db:
            return [str(tuple(row)) for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                    for row in db.execute(f'SELECT * FROM "{table}"')]

    PROBLEM = 'A worker tried to publish a key. Nothing was sent.'

    def test_14_a_key_in_a_build_is_never_published(self):
        run = self.start()
        self.finish_build(run, text='key = ' + self.environ['OPENAI_API_KEY'])
        self.restart()  # What was delivered is known from the disk.
        with self.assertLogs('forge.core.containers', 'ERROR') as seen:
            self.assertEqual(self.containers.step(run.id), 'released')
        self.nothing_left(run, 'key_in_output', seen)
        self.assertEqual((self.work().problem, self.work().problem_key), (self.PROBLEM, 'leaked-key:' + run.id))

    def test_14_a_key_in_the_summary_is_found_although_it_is_scrubbed(self):
        key = self.environ['OPENAI_API_KEY']
        for text in (key, base64.b64encode(key.encode()).decode()):
            with self.subTest(text == key):
                run = self.start() if text == key else self.begin()
                self.containers.step(run.id)
                self.finish_build(run)
                self.put('/work/result.json', json.loads(self.docker.files[self.worker()['Id'], '/work/result.json']) | {'summary': 'Done: ' + text})
                with self.assertLogs('forge.core.containers', 'ERROR') as seen:
                    self.containers.step(run.id)
                self.nothing_left(run, 'key_in_output', seen)
                self.assertEqual(self.work().problem, self.PROBLEM)
                self.do(works.clear_problem, self.work().problem_key)

    def test_14_a_build_is_not_kept_when_its_keys_are_not_known(self):
        run = self.start()
        self.finish_build(run)
        for path in (self.root / 'state/factory/job-secrets').iterdir():
            path.unlink()
        self.restart()
        with self.assertLogs('forge.core.containers', 'ERROR') as seen:
            self.containers.step(run.id)
        self.nothing_left(run, 'keys_unknown', seen)
        self.assertIsNone(self.work().problem)  # Recovery tries again.

    def test_14_a_changed_request_does_not_save_a_build_with_a_key(self):
        run = self.start()
        self.finish_build(run, text=self.environ['OPENAI_API_KEY'])
        self.edit()
        with self.assertLogs('forge.core.containers', 'ERROR'):
            self.containers.step(run.id)
        self.assertEqual((self.last().ending, self.last().output_oid, self.work().problem), ('stopped', None, self.PROBLEM))

    def test_a_reader_leaves_its_checked_form_and_fixed_facts_only(self):
        self.published()
        run = self.begin('reviewer', provider='claude')
        self.containers.step(run.id)
        self.docker.printed = 'copied source'
        self.finish(run, 'verdict', dict(verdict='pass', findings=[]))
        self.containers.step(run.id)
        ref = self.sql('SELECT log_ref FROM runs WHERE id=?', run.id)[0][0]
        self.assertEqual(self.containers.captures.capture(ref), dict(
            result=asdict(self.last().result) | {key: [] for key in ('missing', 'findings', 'works', 'own_tests')}, stopped=None, bundle=None,
            facts=dict(started_at=1200, finished_at=1800, exit_code=0, oom_killed=False, harness_status='ok', provider='claude',
                       model=None, result_bytes=mock.ANY, log_bytes=len('copied source'))))
        run = self.begin('security', provider='claude')
        self.containers.step(run.id)
        self.finish(run, 'security', {'verdict': 'pass', 'copied': 'copied source'})
        self.containers.step(run.id)
        saved = b''.join(path.read_bytes() for path in (self.root / 'state/runs').rglob('*') if path.is_file())
        self.assertNotIn(b'copied source', saved)
        self.assertEqual(self.last().result.why, 'Its answer did not fit the form: The result does not fit its form.')

    def test_network_none_gets_no_package_registry_at_all(self):
        self.published()
        for name in ('reviewer', 'security'):
            allowed = self.templates[name].network == 'packages'
            run = self.begin(name, provider='claude')
            self.containers.step(run.id)
            gateway = next(v for n, v in self.docker.resources['container'].items() if n.endswith('-gateway'))
            self.assertEqual('--registry-socket' in gateway['Config']['Cmd'], allowed)
            self.assertEqual('--no-registry' in gateway['Config']['Cmd'], not allowed)
            self.assertEqual(any(m['Destination'] == '/registry' for m in gateway['Mounts']), allowed)
            self.containers.step(run.id, stop='The test goes on')
        self.assertEqual(self.templates['security'].network, 'none')

    def test_a_planner_runs_without_a_work(self):
        run = self.begin('planner', planner=True)
        self.assertEqual(self.containers.step(run.id), 'running')
        self.finish(run, 'plan', {'works': [dict(issues=[1], goal='Add alerts', done_when=['It alerts'], risk='low')]})
        self.assertEqual(self.containers.step(run.id), 'released')
        self.assertEqual((self.last().ending, len(self.last().result.works)), ('done', 1))

    def test_whose_fault_it_was(self):
        self.approve()
        for status, outcome in (('provider_error', ('failed', 'provider')), ('harness_error', ('failed', 'forge')), ('timeout', ('failed', None))):
            with self.subTest(status):
                run = self.begin()
                self.containers.step(run.id)
                self.finish(run, 'change', status=status, outcome='failed', why='No.')
                self.containers.step(run.id)
                self.assertEqual((self.last().ending, self.last().fault), outcome)
        self.assertEqual(self.sql('SELECT provider FROM provider_cooldowns'), [('codex',)])

    def test_a_failed_account_is_failing_until_a_later_job_worked(self):
        self.approve()
        before, failing = self.begin(), 'SELECT observed_at FROM provider_cooldowns'
        self.sql("INSERT INTO provider_cooldowns VALUES('OPENAI_API_KEY','codex','provider_error',?,?,NULL)", self.now + 1, self.now + 1)
        self.now += 900  # Its rest is long over.
        self.containers.step(before.id)
        self.finish(before, 'change', outcome='failed', why='No.')
        self.containers.step(before.id)
        self.assertEqual(len(self.sql(failing)), 1)  # It started before the failure.
        for status, left in (('harness_error', 1), ('ok', 0)):
            run = self.begin()
            self.containers.step(run.id)
            self.finish(run, 'change', status=status, outcome='failed', why='No.')
            self.containers.step(run.id)
            self.assertEqual(len(self.sql(failing)), left, status)

    def test_a_late_worker_is_ended(self):
        run = self.start()
        self.now = run.started_at + 60 * run.minutes_reserved
        self.containers.step(run.id)
        self.assertEqual((self.last().ending, self.last().fault, self.last().result.why), ('failed', None, 'It ran out of time.'))

    def test_the_image_says_what_it_has(self):
        self.assertIn('tools', json.loads(self.containers.image_facts('codex', None)))
        self.assertEqual(self.docker.log[-1][-2:], [self.config['image'], '/opt/forge/tools.json'])


if __name__ == '__main__':
    unittest.main()
