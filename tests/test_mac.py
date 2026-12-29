"""forge/mac: what a Mac build says about one commit, and whose fault a failure is."""
from http.server import BaseHTTPRequestHandler
from pathlib import Path
import sys
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_github import Server
from forge.github.wire import Away, No, Wire
from forge.mac import WORKFLOW, judge, log, look
from forge.mac.check import ANSWER, BUILD, BUILDS

NOW = 1_800_000_000
HEAD, BASE, NAME = 'a' * 40, 'b' * 40, 'someone/thing'
REAL = (Path(__file__).parent / 'fixtures/mac/one-real-one-silent.log').read_text()
UI = "/Library/X/runners/a/_work/app/app/UITests/Tap.swift:7: error: -[UITests.Tap testAdd] : "
SILENT = UI + "Application 'com.example.App' does not have a process ID\nTest Case '-[UITests.Tap testAdd]' failed (64.0 seconds).\n##[error]Process completed with exit code 65."


def stamp(ago):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(NOW - ago))


def run(**more):
    return {**dict(id=100, run_number=5, run_attempt=1, head_sha=HEAD, path=WORKFLOW, event='pull_request', status='completed', conclusion='success', run_started_at=stamp(600),
                   html_url='https://github.com/someone/thing/actions/runs/100', repository=dict(full_name=NAME), head_repository=dict(full_name=NAME), pull_requests=[]), **more}


def job(built='success', **more):
    return {**dict(id=200, name='mac', run_id=100, run_attempt=1, head_sha=HEAD, status='completed', conclusion='success', runner_id=3, labels=['forge-mac'],
                   created_at=stamp(600), started_at=stamp(590), steps=[dict(name='Make a simulator', conclusion='success'), dict(name='Build and test', conclusion=built)]), **more}


def ask(this=None, jobs=None, **more):
    return judge(NOW, HEAD, run() if this is None else this or None, [job()] if jobs is None else jobs, **{**dict(since=NOW - 700, runner=3, trusted='w', used='w'), **more})


def failed(text, built='failure', **more):
    return ask(run(conclusion='failure'), [job(built, conclusion='failure')], log=text, **more)


class JudgeTest(unittest.TestCase):
    def is_machine(self, answer, what, again):
        self.assertEqual((answer['state'], answer.get('what'), answer.get('again')), ('machine', what, again), answer)

    def test_passed_is_about_one_exact_commit(self):
        self.assertEqual({k: ask()[k] for k in ('kind', 'head', 'state')}, dict(kind='mac', head=HEAD, state='passed'))

    def test_what_is_not_proven_is_not_passed(self):
        for what, again, this, jobs in (
                ('wrong runner', False, run(), [job(labels=['macos-latest'])]), ('wrong runner', False, run(), [job(runner_id=4)]),
                ('not run', True, run(), []), ('not run', True, run(), [job(name='other')]), ('not run', True, run(), [job(), job(id=201)]),
                ('not run', True, run(), [job(head_sha=BASE)]), ('not run', True, run(), [job(run_attempt=2)]), ('not run', True, run(), [job('skipped')]),
                ('not run', True, run(), [job(None, conclusion='skipped')]), ('not run', True, run(), [job(steps=[])]), ('not run', True, run(conclusion='failure'), [job()]),
                ('stopped', True, run(conclusion='cancelled'), [job('cancelled', conclusion='cancelled')]),
                ('no answer', False, run(conclusion='failure'), [job(None, conclusion='failure', runner_id=0)]),
                ('setup', True, run(conclusion='failure'), [job('skipped', conclusion='failure')]),         # as in the very first real run
                ('setup', True, run(conclusion='failure'), [job(None, conclusion='failure')])):             # the runner vanished
            with self.subTest(what=what, jobs=jobs):
                self.is_machine(ask(this, jobs), what, again)
        for runner in (None, 4, '3', True):
            self.is_machine(ask(runner=runner), 'wrong runner', False)
        self.assertEqual(ask(run(status='in_progress', conclusion=None))['state'], 'waiting')

    def test_a_changed_build_file_goes_back_to_the_builder(self):
        for used in ('other', None):
            answer = ask(used=used)
            self.assertEqual((answer['state'], answer['findings'][0]['file']), ('failed', WORKFLOW))
        self.is_machine(ask(trusted=None, used=None), 'no workflow', False)

    def test_waiting_has_an_end(self):
        busy = run(status='in_progress', conclusion=None)
        for most, what, jobs in ((ANSWER, 'no answer', lambda ago: [job(None, status='queued', conclusion=None, runner_id=0, created_at=stamp(ago))]),
                                 (BUILD, 'stuck', lambda ago: [job(None, status='in_progress', conclusion=None, started_at=stamp(ago))])):
            self.assertEqual(ask(busy, jobs(most - 1))['state'], 'waiting')
            self.is_machine(ask(busy, jobs(most + 1)), what, False)
        self.assertEqual(ask(False, since=NOW - ANSWER + 1)['state'], 'waiting')
        self.is_machine(ask(False, since=NOW - ANSWER - 1), 'not started', False)


class FaultTest(unittest.TestCase):
    """Whose fault is it?"""

    def test_the_real_log_reports_only_the_real_mistake(self):
        answer = failed(REAL)
        self.assertEqual((answer['state'], answer['sure']), ('failed', 'certain'))
        self.assertEqual([(f['file'], f['line']) for f in answer['findings']], [('CounterTests/CounterTests.swift', 8)])
        self.assertIn('("2") is not equal to ("1")', answer['finding'])
        self.assertNotIn('process ID', answer['finding'])

    def test_the_real_log_without_its_mistake_is_the_machines_fault(self):
        silent = '\n'.join(x for x in REAL.splitlines() if 'testAddCountsUpByOne' not in x)
        first, second = failed(silent), failed(silent, builds=BUILDS)
        self.assertEqual((first['state'], first['again'], first['sure']), ('machine', True, 'likely'))
        self.assertEqual((second['state'], second['again'], second['sure']), ('machine', False, 'unclear'))
        self.assertIn('in 2 builds', second['why'])
        self.assertIn('process ID', second['seen'][0])

    def test_nothing_that_did_not_start_is_the_builders(self):
        for text in (SILENT, UI + 'Failed to get matching snapshot: Timed out while evaluating UI query.', UI + 'Failed to launch com.example.App: Timed out waiting for it',
                     '    xcodebuild: error: The test runner hung before establishing connection.', UI + 'Test exceeded execution time allowance of 10 minutes',
                     "Compiling\n##[error]The action 'Build and test' has timed out after 30 minutes."):
            with self.subTest(text):
                self.assertEqual(failed(text)['state'], 'machine')
        self.assertEqual(failed('nothing', 'timed_out')['what'], 'silent')
        for text in ('xcodebuild: error: Unable to find a device matching', 'Unable to boot device', 'write: No space left on device'):
            self.assertEqual(failed(text)['what'], 'setup')
        for nothing in (None, '', '\n \n', '##[error]Process completed with exit code 65.'):
            self.assertEqual((failed(nothing)['what'], failed(nothing)['sure']), ('setup', 'unclear'))

    def test_a_failed_test_on_a_starved_mac_is_built_once_more(self):
        busy, fine = '\nForge load: 391.98 of 10', '\nForge load: 12.5 of 10'
        test = UI + 'XCTAssertEqual failed: ("0") is not equal to ("1")\n##[error]Process completed with exit code 65.'
        swift = '✘ Test adds() recorded an issue at Count.swift:9:5: Expectation failed\n##[error]x'
        named = "Test case 'TapTests.testTap()' failed on 'Clone 1' (3.2 seconds)\n##[error]x"
        for text in (test, swift, named, SILENT, REAL, UI + 'Lost connection to the application (pid 12).\n##[error]x'):
            with self.subTest(text[-90:]):
                first, second = failed(text + busy), failed(text + busy, builds=2)
                self.assertEqual((first['what'], first['again']), ('busy', True))
                self.assertEqual((second['what'], second['again']), ('busy', False))
                self.assertIn('too busy. Up to 392 programs wanted one of its 10 processors', second['why'])
        self.assertEqual(failed('x\n##[error]has timed out after 30 minutes' + busy, 'timed_out')['what'], 'busy')
        for text in (test, swift, named, REAL):
            self.assertEqual(failed(text + fine)['state'], 'failed')

    def test_a_starved_mac_excuses_no_compile_error_and_no_crash(self):
        test, busy = UI + 'XCTAssertEqual failed: 0', '\n##[error]x\nForge load: 391.98 of 10'
        for real in ("App/Main.swift:12:9: error: cannot find 'x' in scope", 'App/Main.swift:12: Fatal error: Index out of range', UI + 'com.example.App crashed in main', 'ld: symbol not found'):
            answer = failed(real + ('' if real.startswith('ld') else '\n' + test) + busy)
            self.assertEqual((answer['state'], len(answer['findings'])), ('failed', 1), real)

    def test_only_the_workflow_says_how_busy_it_was(self):
        for line in ('Forge load: 391.98 of 10\n##[error]x', '##[error]x\necho "Forge load: 391.98 of 10"', '##[error]x\nForge load: many of 10', '##[error]x\nForge load: 99 of 0x'):
            self.assertEqual(failed(UI + 'XCTAssertEqual failed: 0\n' + line)['state'], 'failed', line)
        self.assertEqual(log.read('##[error]x\nForge load: 3 of 10\nForge load: 40.5 of 10').load, (40.5, 10))

    def test_a_crash_is_the_codes_fault_also_when_nothing_answered_afterwards(self):
        for text in ('App/Main.swift:12: Fatal error: Index out of range\n' + SILENT, UI + 'com.example.App crashed in -[Main start]\n' + SILENT,
                     UI + 'Failed to launch com.example.App: The process did launch, but has since exited or crashed.',
                     "*** Terminating app due to uncaught exception 'X'\n" + SILENT, SILENT + '\nForge crash report: App EXC_BREAKPOINT'):
            with self.subTest(text):
                answer = failed(text)
                self.assertEqual(answer['state'], 'failed')
                self.assertNotIn('process ID', answer['finding'])

    def test_an_app_that_disappears_is_built_twice_before_the_builder_hears_it(self):
        text = UI + 'Lost connection to the application (pid 12).'
        self.assertEqual((failed(text)['state'], failed(text)['again']), ('machine', True))
        self.assertEqual((failed(text, builds=2)['state'], failed(text, builds=2)['sure']), ('failed', 'likely'))

    def test_a_tests_own_words_about_time_are_the_tests(self):
        for text in (UI + 'failed - timed out waiting for the list', UI + 'Asynchronous wait failed: Exceeded timeout of 5 seconds', UI + 'XCTAssertTrue failed - app is not running'):
            self.assertEqual(failed(text)['state'], 'failed')


class LogTest(unittest.TestCase):
    def test_errors_and_failing_tests_each_once(self):
        root = '/Library/Example/runners/app/_work/app/app/'
        line = f"{root}App/Main.swift:12:9: error: cannot find 'x' in scope"
        read = log.read('\n'.join((
            f'2026-12-28T10:00:00.1234567Z \x1b[31m{line}\x1b[0m', line, f'{root}AppTests/Count.swift:8: error: -[AppTests.Count testAdd] : XCTAssertEqual failed',
            "Test Case '-[AppTests.Count testAdd]' failed (0.1 seconds).", "Test case 'TapTests.testTap()' failed on 'Clone 1 of iPhone' (3.2 seconds)",
            '✘ Test adds() recorded an issue at Count.swift:9:5: Expectation failed', '##[error]Process completed with exit code 65.', 'x.swift:1: error: cleanup')))
        found = read.code + read.tests
        self.assertEqual([(f.file, f.line, f.problem) for f in found], [
            ('App/Main.swift', 12, "cannot find 'x' in scope"), ('AppTests/Count.swift', 8, '-[AppTests.Count testAdd] : XCTAssertEqual failed'),
            ('Count.swift', 9, 'adds() recorded an issue: Expectation failed'), ('', None, 'Failing test: TapTests.testTap()')])

    def test_an_unknown_failure_carries_the_end_of_the_log(self):
        self.assertIn('something odd', failed('something odd')['finding'])
        self.assertEqual(failed('something odd')['sure'], 'likely')
        self.assertEqual(failed('ld: symbol not found')['finding'], 'symbol not found')

    def test_the_picture_of_this_build_only(self):
        right = dict(id=31, name='mac-result-1', expired=False)
        self.assertIn('/runs/100/artifacts/31', failed('x', artifacts=[dict(right, id=1, name='mac-result-2'), dict(right, id=2, expired=True), right])['finding'])
        self.assertNotIn('artifacts', failed('x', artifacts=[dict(right, expired=True)])['finding'])

    def test_size_is_bounded(self):
        answer = failed('\n'.join(f'A.swift:{n}:1: error: ' + 'y' * 5000 for n in range(1, 500)))
        self.assertEqual((len(answer['findings']), answer['findings'][-1]['problem']), (log.FINDINGS, 'And 480 more errors.'))
        self.assertLessEqual(len(answer['finding']), 4000)

    def test_obvious_secrets_and_the_account_are_removed(self):
        fake = 'x' * 24
        said = failed('\n'.join(('ghp_' + fake, 'Authorization: Bearer ' + fake, f'API_TOKEN={fake}', f'"password": "{fake}"', f'https://user:{fake}@example.com/', 'eyJ' + '.'.join([fake] * 3),
                                 '-----BEGIN ' + 'PRIVATE KEY-----', fake, '-----END ' + 'PRIVATE KEY-----', '/Users/you/file.txt', 'the end')))['finding']
        self.assertNotIn(fake, said)
        self.assertNotIn('/Users/', said)
        self.assertIn('the end', said)

    def test_a_hostile_log_is_read_quickly(self):
        started = time.process_time()
        for line in ('/a' * 2000, 'Test (' * 700, 'token' * 800, 'a.b:' * 1000, 'eyJ' * 1300, 'crashed ' * 500, 'Forge crash report: ' * 200):
            log.read('\n'.join([line] * 100))
        self.assertLess(time.process_time() - started, 8)


class LookTest(unittest.TestCase):
    """Against a small web server: what is asked, and that the login never travels to where the log is kept."""

    def setUp(self):
        outer, self.asked, self.text, self.status = self, [], SILENT, 302

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                outer.asked.append((self.path, self.headers.get('Authorization')))
                there = self.path == '/kept'
                raw = outer.text.encode() if there else b''
                self.send_response(200 if there else outer.status)
                if not there:
                    self.send_header('Location', outer.where)
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
        server = Server(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, kwargs=dict(poll_interval=.02), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.name = NAME
        self.wire = Wire(lambda fresh: 'token-one', f'http://127.0.0.1:{server.server_port}', 5)
        self.where = self.wire.address + '/kept'
        self.runs, self.job, self.files = [run(conclusion='failure')], job('failure', conclusion='failure'), {BASE: 'w', HEAD: 'w'}

    def api(self, method, path):
        self.assertEqual(method, 'GET')                              # this part only looks
        if '/contents/' in path:
            sha = self.files.get(path.rsplit('=', 1)[1])
            if sha is None:
                raise No(404)
            return dict(sha=sha)
        return dict(workflow_runs=self.runs, jobs=[{**self.job, 'run_attempt': self.runs[-1]['run_attempt'] if self.runs else 1, 'run_id': self.runs[-1]['id'] if self.runs else 0}], artifacts=[])

    def look(self):
        return look(self, NOW, HEAD, BASE, NOW - 700, 3)

    def test_the_log_is_fetched_without_the_login(self):
        self.assertEqual((self.look()['what'], self.look()['again']), ('silent', True))
        self.assertEqual(self.asked[:2], [(f'/repos/{NAME}/actions/jobs/200/logs', 'Bearer token-one'), ('/kept', None)])

    def test_both_builds_of_the_commit_count_and_the_last_one_decides(self):
        self.runs = [run(conclusion='failure'), run(id=101, run_number=6, conclusion='failure')]
        self.assertEqual((self.look()['builds'], self.look()['again']), (2, False))
        self.runs[1]['conclusion'], self.job = 'success', job()
        self.assertEqual(self.look()['state'], 'passed')

    def test_builds_of_something_else_do_not_count(self):
        for other in (dict(head_sha=BASE), dict(path='.github/workflows/other.yml'), dict(event='push'), dict(head_repository=dict(full_name='fork/thing')), dict(head_repository=None)):
            self.runs = [run(**other)]
            self.assertEqual(self.look()['state'], 'waiting', other)

    def test_no_workflow_and_a_log_that_is_gone(self):
        self.status = 410
        self.assertEqual(self.look()['sure'], 'unclear')
        self.files = {}
        self.assertEqual(self.look()['what'], 'no workflow')

    def test_an_outage_or_a_strange_address_decides_nothing(self):
        self.where = 'http://example.com/kept'
        self.assertRaises(Away, self.look)
        self.status = 500
        self.assertRaises(Away, self.look)


if __name__ == '__main__':
    unittest.main()
