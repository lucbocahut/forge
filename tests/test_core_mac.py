"""The Mac check: only a real build of the exact commit passes, and a failure helps the builder."""
from datetime import datetime, timezone
import unittest

from forge.core import mac
from forge.core.types import Work

HEAD, OTHER, BASE = 'a' * 40, 'b' * 40, 'c' * 40
NOW = 1_800_000_000


def stamp(seconds_ago):
    return datetime.fromtimestamp(NOW - seconds_ago, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def work(**changes):
    return Work(**{**dict(
        id='w1', repository_id=7, repository='example/app', goal='Count', done_when=('It counts',),
        risk='normal', needs=('mac',), state='checking', issues=(), scope_hash='scope',
        base_branch='main', head_oid=HEAD, base_oid=BASE), **changes})


def run(**changes):
    return {**dict(
        id=100, run_number=5, run_attempt=1, head_sha=HEAD, path='.github/workflows/mac.yml',
        name='mac', event='pull_request', repository={'id': 7}, head_repository={'id': 7},
        workflow_id=70, check_suite_id=9, status='completed', conclusion='success', run_started_at=stamp(600),
        html_url='https://github.com/example/app/actions/runs/100'), **changes}


def job(build='success', **changes):
    return {**dict(
        id=200, run_id=100, run_attempt=1, head_sha=HEAD, name='mac', labels=['forge-mac'],
        runner_id=3, status='completed', conclusion='success', created_at=stamp(600),
        started_at=stamp(590),
        steps=[{'name': 'Set up job', 'conclusion': 'success'},
               {'name': 'Build and test', 'conclusion': build}]), **changes}


SUITE = {'id': 9, 'head_sha': HEAD, 'app': {'id': 15368}}


def newest(item, runs):
    return mac.newest(item, runs, workflow_id=70)


def read(this=None, jobs=None, **changes):
    options = dict(now=NOW, published_at=NOW - 700, workflow_id=70, runner_id=3, workflow_blob='blob', trusted_blob='blob',
                   suite=SUITE, jobs=[job()] if jobs is None else jobs)
    return mac.read(work(), run() if this is None else this, **{**options, **changes})


def failed(log, **changes):
    return read(run(conclusion='failure'), [job('failure', conclusion='failure')], log=log, **changes)


class WhichRunCounts(unittest.TestCase):
    def test_newest_by_run_then_attempt(self):
        runs = [run(id=100, run_attempt=2), run(id=101, run_number=6), run(id=100)]
        self.assertEqual(mac.source(newest(work(), runs)), (101, 6, 1))
        self.assertEqual(mac.source(newest(work(), runs[::2])), (100, 5, 2))

    def test_a_newer_attempt_replaces_an_older_pass(self):
        latest = run(run_attempt=2, status='in_progress', conclusion=None)
        chosen = newest(work(), [run(), latest])
        reading = read(chosen, [job(run_attempt=2, status='in_progress', conclusion=None)])
        self.assertEqual((reading.check.verdict, reading.check.source), ('pending', (100, 5, 2)))

    def test_runs_that_never_count(self):
        for change in (dict(head_sha=OTHER), dict(path='.github/workflows/other.yml'),
                       dict(path='.github/workflows/mac.yml@other.yml'),
                       dict(path='.github/workflows/mac.yml@main'), dict(path=None),
                       dict(workflow_id=71), dict(workflow_id=None), dict(event='push'), dict(repository={'id': 8}), dict(repository=None),
                       dict(head_repository={'id': 8}), dict(head_repository=None),
                       dict(id=None), dict(run_attempt='1')):
            with self.subTest(change):
                self.assertIsNone(newest(work(), [run(**change)]))
                self.assertEqual(read(run(**change)).check.verdict, 'pending')

    def test_without_a_pinned_workflow_id_nothing_counts(self):
        self.assertIsNone(mac.newest(work(), [run(workflow_id=None)], workflow_id=None))
        self.assertEqual(read(workflow_id=None).check.verdict, 'pending')

    def test_a_work_without_a_commit_has_no_run(self):
        self.assertIsNone(newest(work(head_oid=None), [run(head_sha=None)]))


class Verdict(unittest.TestCase):
    def assertProblem(self, reading, key):
        self.assertEqual(reading.check.verdict, 'pending')
        self.assertEqual(reading.check.findings, ())
        self.assertEqual(reading.problem.key if reading.problem else None, key)

    def test_pass_is_bound_to_the_exact_subject(self):
        reading = read()
        self.assertIsNone(reading.problem)
        check = reading.check
        self.assertEqual((check.name, check.verdict, check.commit_oid, check.base_oid,
                          check.scope_hash, check.source, check.url),
                         ('mac', 'pass', HEAD, BASE, 'scope', (100, 5, 1),
                          'https://github.com/example/app/actions/runs/100'))

    def test_a_result_that_is_not_proven_is_not_a_pass(self):
        for key, this, jobs in (
                ('mac-wrong-runner', run(), [job(labels=['macos-latest'])]),
                ('mac-not-run', run(), []),
                ('mac-not-run', run(), [job(name='other')]),
                ('mac-not-run', run(), [job(), job(id=201)]),
                ('mac-not-run', run(), [job(head_sha=OTHER)]),
                ('mac-not-run', run(), [job(run_attempt=2)]),
                ('mac-not-run', run(), [job(None, conclusion='skipped', runner_id=0)]),
                ('mac-not-run', run(), [job('skipped')]),
                ('mac-not-run', run(), [job(steps=[])]),
                ('mac-not-run', run(conclusion='failure'), [job()]),
                ('mac-cancelled', run(conclusion='cancelled'), [job('cancelled', conclusion='cancelled')]),
                (None, run(status='in_progress', conclusion=None), [job()])):
            with self.subTest(key=key, jobs=jobs):
                self.assertProblem(read(this, jobs), key)

    def test_only_the_runner_from_the_settings_counts(self):
        for wrong in (4, None, '3', True):
            with self.subTest(wrong):
                self.assertProblem(read(runner_id=wrong), 'mac-wrong-runner')
        self.assertProblem(read(jobs=[job(runner_id=4)]), 'mac-wrong-runner')
        for state in (dict(status='in_progress', conclusion=None), dict(conclusion='failure')):
            self.assertProblem(read(run(status='in_progress'), [job(runner_id=4, **state)]),
                               'mac-wrong-runner')

    def test_the_run_must_come_from_github_actions(self):
        for suite in (None, {**SUITE, 'app': {'id': 1}}, {**SUITE, 'app': None},
                      {**SUITE, 'id': 10}, {**SUITE, 'head_sha': OTHER}):
            with self.subTest(suite):
                self.assertProblem(read(suite=suite), 'mac-not-run')

    def test_a_change_to_the_build_itself_goes_back_to_the_builder(self):
        for blob in ('changed', None):
            check = read(workflow_blob=blob).check
            self.assertEqual((check.verdict, check.findings[0].file), ('changes', mac.WORKFLOW))
        self.assertProblem(read(workflow_blob=None, trusted_blob=None), 'mac-workflow-missing')

    def test_waiting_becomes_a_forge_problem_only_after_the_limit(self):
        limit = mac.ANSWER_SECONDS
        waiting = run(status='queued', conclusion=None)
        for ago, key in ((limit - 1, None), (limit + 1, 'mac-no-answer')):
            queued = job(None, status='queued', conclusion=None, runner_id=0, created_at=stamp(ago))
            self.assertProblem(read(waiting, [queued]), key)
        for ago, key in ((limit - 1, None), (limit + 1, 'mac-not-started')):
            reading = mac.read(work(), None, now=NOW, published_at=NOW - ago,
                               workflow_id=70, runner_id=3, workflow_blob='blob', trusted_blob='blob')
            self.assertProblem(reading, key)
            self.assertEqual(reading.check.source, ())

    def test_a_build_that_never_ends(self):
        for ago, key in ((mac.BUILD_SECONDS - 1, None), (mac.BUILD_SECONDS + 1, 'mac-stuck')):
            busy = job(None, status='in_progress', conclusion=None, started_at=stamp(ago))
            self.assertProblem(read(run(status='in_progress', conclusion=None), [busy]), key)

    def test_a_job_github_gave_up_on_is_not_the_code(self):
        self.assertProblem(read(run(conclusion='failure'), [
            job(None, conclusion='failure', runner_id=0, steps=[])]), 'mac-no-answer')

    def test_a_failure_before_the_build_is_not_the_code(self):
        self.assertProblem(read(run(conclusion='failure'), [job('skipped', conclusion='failure')]),
                           'mac-setup')
        # The runner vanished during the build: the step has no conclusion.
        self.assertProblem(read(run(conclusion='failure'), [job(None, conclusion='failure')]),
                           'mac-setup')

    def test_trouble_on_the_mac_is_not_the_code(self):
        self.assertProblem(failed('xcodebuild: error: Unable to find a device matching the provided'),
                           'mac-setup')


ROOT = '/Library/Example/runners/app/_work/app/app/'


class FindingsForTheBuilder(unittest.TestCase):
    def test_compile_errors_and_failing_tests(self):
        line = f'{ROOT}App/Main.swift:12:9: error: cannot find \'x\' in scope'
        check = failed('\n'.join((
            f'2026-12-28T10:00:00.1234567Z \x1b[31m{line}\x1b[0m', line,
            f'{ROOT}AppTests/CountTests.swift:8: error: -[AppTests.CountTests testAdd] : XCTAssertEqual failed',
            "Test Case '-[AppTests.CountTests testAdd]' failed (0.1 seconds).",
            "Test case 'TapTests.testTap()' failed on 'Clone 1 of iPhone' (3.2 seconds)",
            '✘ Test adds() recorded an issue at CountTests.swift:9:5: Expectation failed',
            '##[error]Process completed with exit code 65.', 'Post job cleanup.'))).check
        self.assertEqual(check.verdict, 'changes')
        found = [(f.file, f.line, f.problem) for f in check.findings]
        self.assertEqual(found[:4], [
            ('App/Main.swift', 12, "cannot find 'x' in scope"),
            ('AppTests/CountTests.swift', 8, '-[AppTests.CountTests testAdd] : XCTAssertEqual failed'),
            ('CountTests.swift', 9, 'adds(): Expectation failed'),
            ('', None, 'Failing test: TapTests.testTap()')])
        self.assertEqual(len(found), 5)
        self.assertIn('Main.swift:12', found[4][2])
        self.assertNotIn('cleanup', found[4][2])

    def test_a_failure_without_a_known_error_still_carries_the_log(self):
        self.assertIn('something odd', failed('something odd').check.findings[0].problem)
        self.assertIn('could not be read', failed(None).check.findings[0].problem)
        self.assertEqual(failed('ld: symbol not found').check.findings[0].problem, 'symbol not found')

    def test_screenshot_of_this_attempt_only(self):
        right = dict(id=31, name='mac-result-1', expired=False, workflow_run={'id': 100})
        wrong = [dict(right, id=1, name='mac-result-2'), dict(right, id=2, expired=True),
                 dict(right, id=3, workflow_run={'id': 99}), dict(right, id='x')]
        self.assertIn('/actions/runs/100/artifacts/31',
                      failed('x', artifacts=wrong + [right]).check.findings[-1].problem)
        self.assertEqual(len(failed('x', artifacts=wrong).check.findings), 1)

    def test_size_is_bounded(self):
        log = '\n'.join(f'A.swift:{n}:1: error: ' + 'y' * 5000 for n in range(1, 500))
        found = failed(log).check.findings
        self.assertEqual(len(found), mac.MAX_FINDINGS + 1)
        self.assertEqual(found[mac.MAX_FINDINGS - 1].problem, 'And 480 more errors.')
        self.assertLess(sum(len(f.problem) for f in found), 20_000)

    def test_obvious_secrets_and_the_account_name_are_removed(self):
        fake = 'x' * 24
        log = '\n'.join((
            'ghp_' + fake, 'Authorization: Bearer ' + fake, f'API_TOKEN={fake}',
            f'"password": "{fake}"', f'https://user:{fake}@example.com/', 'eyJ' + '.'.join([fake] * 3),
            '-----BEGIN ' + 'PRIVATE KEY-----', fake, '-----END ' + 'PRIVATE KEY-----',
            '/Users/you/file.txt', 'the end'))
        said = failed(log).check.findings[0].problem
        self.assertNotIn(fake, said)
        self.assertNotIn('/Users/', said)
        self.assertIn('the end', said)

    def test_a_hostile_log_is_read_quickly(self):
        import time
        started = time.process_time()
        for line in ('/a' * 2000, 'Test (' * 700, 'token' * 800, 'a.b:' * 1000, 'eyJ' * 1300):
            mac.findings(mac.clean('\n'.join([line] * 100)))
        self.assertLess(time.process_time() - started, 5)


if __name__ == '__main__':
    unittest.main()
