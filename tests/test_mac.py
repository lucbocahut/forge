"""forge/mac: what a Mac build says about one commit, and whose fault a failure is."""
from http.server import BaseHTTPRequestHandler
from pathlib import Path
import re
import sys
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_github import Server
import test_github as hub
from forge.github.wire import Away, No, Wire
from forge.github.writing import Writing
from forge.mac import log
from forge.mac.check import WORKFLOW, judge, look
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

    def test_passed_as_soon_as_the_iphone_tester_may_look(self):
        """The job goes on while somebody uses the app. What was built and tested stays so, however that ends."""
        steps = lambda built, **look: [dict(name='Build and test', conclusion=built), dict(name='Let Forge look', **look)]
        going = lambda *a, **k: ask(run(status='in_progress', conclusion=None), [job(status='in_progress', conclusion=None, steps=steps(*a, **k))])
        now = going('success', status='in_progress', conclusion=None)
        self.assertEqual((now['state'], now['looking']), ('passed', True))
        self.assertEqual(going('success', status='queued', conclusion=None)['state'], 'waiting')
        self.assertEqual(going(None, status='queued', conclusion=None)['state'], 'waiting')
        ended = ask(run(conclusion='cancelled'), [job(conclusion='cancelled', steps=steps('success', status='completed', conclusion='cancelled'))])
        self.assertEqual((ended['state'], ended['looking']), ('passed', False))
        self.assertEqual(ask(run(conclusion='cancelled'), [job(conclusion='cancelled', steps=steps('success', status='completed', conclusion='skipped'))])['state'], 'machine')
        self.assertEqual(ask(run(status='in_progress'), [job(status='in_progress', runner_id=4, steps=steps('success', status='in_progress'))])['what'], 'wrong runner')
        self.assertEqual(ask(run(status='in_progress'), [job(status='in_progress', steps=steps('success', status='in_progress'))], used='x')['state'], 'failed')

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

    def test_a_build_that_forge_did_not_need_says_nothing(self):
        steps = lambda asked='success': [dict(name='Ask Forge', conclusion=asked), dict(name='Build and test', conclusion='skipped')]
        for builds, runs in ((0, 1), (1, 2), (3, 4)):          # however often it was built before
            answer = ask(None, [job(steps=steps())], builds=builds, runs=runs)
            self.is_machine(answer, 'not needed', True)
            self.assertEqual((answer['builds'], answer['runs'], 'finding' in answer), (builds, runs, False))
        self.is_machine(ask(None, [job(steps=steps())], builds=0, runs=12), 'not needed', False)       # never for ever
        self.assertEqual(ask(run(status='in_progress', conclusion=None), [job(steps=steps())])['state'], 'waiting')
        self.is_machine(ask(None, [job(steps=steps('skipped'))]), 'not run', True)                     # left out by something else
        self.is_machine(ask(run(conclusion='failure'), [job(conclusion='failure', steps=steps())]), 'setup', True)     # it was wanted, and then the simulator could not be made
        self.assertEqual(ask(used='changed', jobs=[job(steps=steps())])['state'], 'failed')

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

    def test_only_waiting_is_built_once_more(self):
        silent = '\n'.join(x for x in REAL.splitlines() if 'testAddCountsUpByOne' not in x)
        first = failed(silent)
        self.assertEqual((first['what'], first['again'], first['sure']), ('waited', True, 'likely'))
        self.assertIn('process ID', first['seen'][0])
        for text in (SILENT, UI + 'Failed to get matching snapshot: Timed out while evaluating UI query.', UI + 'Failed to launch com.example.App: Timed out waiting for it',
                     UI + 'Failed to tap "Add" Button: No matches found for Descendants matching type Button', UI + 'Asynchronous wait failed: Exceeded timeout of 5 seconds',
                     UI + 'Lost connection to the application (pid 12).', UI + 'failed - timed out waiting for the list', UI + 'Test exceeded execution time allowance of 10 minutes',
                     '    xcodebuild: error: The test runner hung before establishing connection.', "Compiling\n##[error]The action 'Build and test' has timed out after 30 minutes."):
            with self.subTest(text):
                self.assertEqual((failed(text)['state'], failed(text)['again']), ('machine', True))
                again = failed(text.replace('pid 12', 'pid 977'), builds=2, before=text)
                self.assertEqual((again['state'], again['sure']), ('failed', 'likely'))      # twice the same: the builder hears it

    def test_the_second_time_it_always_reaches_somebody(self):
        other = SILENT.replace('testAdd', 'testRemove')
        for before, others in ((other, ''), (None, ''), ('', ''), (UI + 'XCTAssertEqual failed', ''), (SILENT, '\nForge others: 7.2 of 10'), (SILENT, '\nForge beside: a simulator')):
            with self.subTest(before=before, others=others):
                answer = failed(SILENT + others, builds=2, before=before)
                self.assertEqual((answer['what'], answer['again'], answer['sure']), ('waited', False, 'unclear'))
                self.assertIn('process ID', answer['seen'][0])                                  # the manager sees what failed
                self.assertEqual('others used 7 of its 10' in answer['why'], '7.2' in others)
                self.assertEqual('Somebody else had a simulator open' in answer['why'], 'beside' in others)
        self.assertEqual(failed(SILENT + '\nForge others: 5 of 10', builds=2, before=SILENT)['state'], 'failed')
        self.assertFalse(failed('nothing', 'timed_out', builds=2)['again'])

    def test_what_is_wrong_goes_back_at_once_whatever_the_mac_did(self):
        passed = (Path(__file__).parent / 'fixtures/mac/passed-with-load-167.log').read_text()
        self.assertIn('Forge load: 167.63 of 10', passed)                # a build alone does that: the load says nothing
        self.assertEqual((log.read(passed).code, log.read(passed).waited), ((), ()))
        for others in ('', '\nForge others: 9.8 of 10', '\nForge beside: a simulator'):
            for real in (UI + 'XCTAssertEqual failed: ("0") is not equal to ("1")', UI + 'XCTAssertTrue failed - app is not running', '✘ Test adds() recorded an issue at Count.swift:9:5: Expectation failed',
                         "Test case 'TapTests.testTap()' failed on 'Clone 1' (3.2 seconds)", "App/Main.swift:12:9: error: cannot find 'x' in scope"):
                for text in (real + '\n' + passed + others, real + '\n' + SILENT + others, REAL + others):
                    answer = failed(text)
                    self.assertEqual((answer['state'], answer['sure'], len(answer['findings'])), ('failed', 'certain', 1), text[:80])

    def test_the_machine_itself(self):
        for text in ('xcodebuild: error: Unable to find a device matching', 'Unable to boot device', 'write: No space left on device'):
            self.assertEqual(failed(text)['what'], 'setup')
        for nothing in (None, '', '\n \n', '##[error]Process completed with exit code 65.'):
            self.assertEqual((failed(nothing)['what'], failed(nothing)['sure']), ('setup', 'unclear'))

    def test_only_the_workflow_says_what_others_used(self):
        for line in ('Forge others: 9 of 10\n##[error]x', '##[error]x\necho "Forge others: 9 of 10"', '##[error]x\nForge others: many of 10', '##[error]x\nForge others: 9 of 0'):
            self.assertFalse(log.read(line).busy(), line)
        self.assertEqual([log.read(x).beside for x in ('Forge beside: a simulator\n##[error]x', '##[error]x\nForge beside: a simulator')], [False, True])
        self.assertEqual(log.read('##[error]x\nForge others: 3 of 10\nForge others: 6.5 of 10').others, (6.5, 10))

    def test_a_crash_is_the_codes_fault_also_when_nothing_answered_afterwards(self):
        for text in ('App/Main.swift:12: Fatal error: Index out of range\n' + SILENT, UI + 'com.example.App crashed in -[Main start]\n' + SILENT,
                     UI + 'Failed to launch com.example.App: The process did launch, but has since exited or crashed.',
                     "*** Terminating app due to uncaught exception 'X'\n" + SILENT, SILENT + '\nForge crash report: App EXC_BREAKPOINT\nForge others: 9 of 10'):
            with self.subTest(text):
                answer = failed(text)
                self.assertEqual(answer['state'], 'failed')
                self.assertNotIn('process ID', answer['finding'])


class LogTest(unittest.TestCase):
    def test_errors_and_failing_tests_each_once(self):
        root = '/Library/Example/runners/app/_work/app/app/'
        line = f"{root}App/Main.swift:12:9: error: cannot find 'x' in scope"
        found = log.read('\n'.join((
            f'2026-12-28T10:00:00.1234567Z \x1b[31m{line}\x1b[0m', line, f'{root}AppTests/Count.swift:8: error: -[AppTests.Count testAdd] : XCTAssertEqual failed',
            "Test Case '-[AppTests.Count testAdd]' failed (0.1 seconds).", "Test case 'TapTests.testTap()' failed on 'Clone 1 of iPhone' (3.2 seconds)",
            '✘ Test adds() recorded an issue at Count.swift:9:5: Expectation failed', '##[error]Process completed with exit code 65.', 'x.swift:1: error: cleanup'))).code
        self.assertEqual([(f.file, f.line, f.problem) for f in found], [
            ('App/Main.swift', 12, "cannot find 'x' in scope"), ('AppTests/Count.swift', 8, '-[AppTests.Count testAdd] : XCTAssertEqual failed'),
            ('Count.swift', 9, 'adds() recorded an issue: Expectation failed'), ('', None, 'Failing test: TapTests.testTap()')])

    def test_only_the_failed_step_counts(self):
        before = 'HEAD is now at 1234567 Repair why the app crashed\nerror: timed out while waiting\nUnable to boot device\n##[group]Run scripts/check.sh\n##[endgroup]\n'
        self.assertEqual(log.read(before + SILENT), log.read(SILENT))
        self.assertEqual(failed(before + 'x.rs: something odd\n##[error]x')['finding'].count('crashed'), 0)

    def test_an_unknown_failure_carries_the_end_of_the_log(self):
        self.assertIn('something odd', failed('something odd')['finding'])
        self.assertEqual(failed('something odd')['sure'], 'likely')
        self.assertEqual(failed('ld: symbol not found')['finding'], 'symbol not found')

    def test_a_link_error_says_why_and_in_which_build(self):
        root = '/Library/Example/runners/app/_work/app/app/'
        library = f"{root}App.xcodeproj: App: ld: warning: ignoring file '{root}build/Products/Release-iphonesimulator/libcore.a(part-%d.o)': found architecture 'arm64', required architecture 'x86_64'"
        text = '\n'.join(('##[group]Run scripts/check.sh', 'scripts/check.sh', '##[endgroup]', 'test result: ok. 4 passed; 0 failed; 0 ignored', 'test result: ok. 3 passed; 0 failed; 0 ignored',
                          '2026-12-30 12:20:04.611 xcodebuild[84:29] [MT] IDETestOperationsObserverDebug: 565.651 elapsed -- Testing started completed.', 'Testing started',
                          'error: the following command failed with exit code 0 but produced no further output', "SwiftCompile normal x86_64 (in target 'App' from project 'App')",
                          *(library % n for n in range(400)), 'Undefined symbols for architecture x86_64:',
                          *(line for n in range(7) for line in (f'  "_core_{n}", referenced from:', f'      App.part{n}() in App.o')),
                          'ld: symbol(s) not found for architecture x86_64', f'{root}App.xcodeproj: App: clang: error: linker command failed with exit code 1 (use -v to see invocation)',
                          '** BUILD FAILED **', '##[error]Process completed with exit code 65.'))
        answer = failed(text)
        self.assertEqual((answer['state'], answer['sure']), ('failed', 'certain'))
        self.assertEqual(answer['finding'].split('\n')[:3], [
            "ignoring file 'build/Products/Release-iphonesimulator/libcore.a': found architecture 'arm64', required architecture 'x86_64'   (400 times)",
            'What failed: xcodebuild build, target App, configuration Release. Before that the tests in Xcode had run for 566 s, and the log names no failed one; 7 tests in Rust had passed.',
            '7 undefined symbols for architecture x86_64: _core_0, _core_1, _core_2, _core_3, _core_4 and 2 more'])
        self.assertNotIn('exit code 0', answer['finding'])

    def test_the_words_of_the_projects_own_script_come_first(self):
        waiting = '\n'.join(f'[2026-12-30 09:12:{n} +0000] Status=2, isTerminal=NO, Elapsed=00:{n}.\n\tWaiting on Data Migration\n\t\tReason:Running plugin com.example\n\t\tMigration Elapsed:00:{n} seconds\n' for n in range(10, 58))
        picture = 'Detected file type from extension: PNG\nNote: No display specified. Defaulting to display: 1 (screenID: 1, name: LCD)\nWrote screenshot to: /x/build/list-dark.png\n'
        end = 'list-dark.png does not show a dark background\n##[error]Process completed with exit code 1.'
        opening = '##[group]Run scripts/check.sh\nscripts/check.sh\nenv:\n  SIMULATOR: 1\n##[endgroup]\n'
        answer = failed(opening + 'The library is ready.\nMonitoring boot status for iPhone (1).\n' + waiting + picture * 3 + end)
        self.assertEqual(answer['finding'].split('\n')[:3], ['The Mac build failed. The last line before it stopped: list-dark.png does not show a dark background', 'The lines before that:', 'The library is ready.'])
        for noise in ('Migration', 'Detected', 'Wrote', 'Status=', 'SIMULATOR'):
            self.assertNotIn(noise, answer['finding'])
        self.assertIn('Wrote screenshot', failed(picture + '##[error]x')['finding'])       # nothing else there: then rather this than nothing
        self.assertIn('Same again   (3 times)', failed('Same again\n' * 3 + 'the end\n##[error]x')['finding'])

    def test_nothing_is_claimed_that_the_log_does_not_show(self):
        ended = '2026-12-30 12:20:04.611 xcodebuild[84:29] [MT] IDETestOperationsObserverDebug: 5.5 elapsed -- Testing started completed.\n'
        wrong = "Test case 'TapTests.testTap()' failed on 'Clone 1' (3.2 seconds)\n"
        self.assertEqual(log.read('something odd').where, '')
        self.assertEqual(log.read(wrong + ended + '** TEST FAILED **').where, 'What failed: xcodebuild test.')
        self.assertNotIn('Before', log.read(wrong + ended + 'odd').where)
        self.assertNotIn('Rust', log.read('test result: ok. 4 passed\ntest result: FAILED. 2 passed\nodd').where)
        self.assertEqual(log.read('+ cargo test\n+ scripts/look.sh --dark\nodd').where, 'The last command the log seems to show: scripts/look.sh --dark')
        self.assertIn('scheme My App', log.read('+ xcodebuild build -scheme "My App" -quiet\n** BUILD FAILED **').where)
        self.assertEqual(failed('error: the following command failed with exit code 3 but produced no further output\nCopy a b')['finding'].split('\n')[0], 'the command failed with exit code 3: Copy a b')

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
        for line in ('/a' * 2000, 'Test (' * 700, 'token' * 800, 'a.b:' * 1000, 'eyJ' * 1300, 'crashed ' * 500, 'Forge crash report: ' * 200, 'xcodebuild -scheme ' * 200,
                     "(in target 'a' " * 250, 'note: missing architecture(s) ' * 130, 'a.xcodeproj: ' * 300, '/a-iphoneos' * 350, "ld: warning: ignoring " + '.a(' * 1200):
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
        found = re.search(r'/runs/(\d+)/attempts/(\d+)/jobs', path)
        return dict(workflow_runs=self.runs, artifacts=[], jobs=[{**self.job, 'run_id': int(found[1]), 'run_attempt': int(found[2])}] if found else [])

    def builds(self, head):
        return Writing.builds(self, head)

    def asked_again(self, head):
        return None

    def saw_build(self, head, build):
        pass

    def look(self):
        return look(self, NOW, HEAD, BASE, NOW - 700, 3)

    def test_the_log_is_fetched_without_the_login(self):
        self.assertEqual((self.look()['what'], self.look()['again']), ('waited', True))
        self.assertEqual(self.asked[:2], [(f'/repos/{NAME}/actions/jobs/200/logs', 'Bearer token-one'), ('/kept', None)])

    def test_both_builds_of_the_commit_count_and_the_last_one_decides(self):
        self.runs = [run(conclusion='failure'), run(id=101, run_number=6, conclusion='failure')]
        self.assertEqual((self.look()['builds'], self.look()['state'], self.look()['sure']), (2, 'failed', 'likely'))      # both logs say the same
        self.runs = [run(run_attempt=2, conclusion='failure')]                                                            # also when a person ran it again
        self.assertEqual((self.look()['builds'], self.look()['state']), (2, 'failed'))
        self.runs = [run(conclusion='failure'), run(id=101, run_number=6, conclusion='failure')]
        self.runs[1]['conclusion'], self.job = 'success', job()
        self.assertEqual(self.look()['state'], 'passed')

    def test_a_build_that_was_stopped_early_says_nothing_about_the_one_before(self):
        stopped = job(None, id=201, conclusion='cancelled', steps=[])
        self.runs = [run(conclusion='failure'), run(id=101, run_number=6, conclusion='cancelled'), run(id=102, run_number=7, conclusion='failure')]
        api = self.api
        self.api = lambda method, path: dict(jobs=[{**stopped, 'run_id': 101}]) if '/runs/101/' in path else api(method, path)
        self.assertEqual((self.look()['builds'], self.look()['state'], self.look()['sure']), (3, 'failed', 'likely'))
        self.assertNotIn(f'/repos/{NAME}/actions/jobs/201/logs', [path for path, _ in self.asked])

    def test_a_build_that_was_not_needed_uses_up_no_try(self):
        left = job(steps=[dict(name='Ask Forge', conclusion='success'), dict(name='Build and test', conclusion='skipped')])
        self.runs = [run(), run(id=101, run_number=6), run(id=102, run_number=7, conclusion='failure')]
        api = self.api
        self.api = lambda method, path: dict(jobs=[{**left, 'run_id': int(path.split('/')[3])}]) if re.search('/runs/10[01]/', path) else api(method, path)
        answer = self.look()
        self.assertEqual((answer['what'], answer['again'], answer['builds'], answer['runs']), ('waited', True, 1, 3))           # the first real build, so the Mac gets its second chance
        self.runs = self.runs[:2]
        answer = self.look()
        self.assertEqual((answer['what'], answer['again'], answer['builds'], answer['runs']), ('not needed', True, 0, 2))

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


class AgainTest(hub.Case):
    """The same commit is built once more, while GitHub still shows what was before."""

    def setUp(self):
        super().setUp()
        self.head, self.first = self.publish()['head'], self.now
        self.hub.log.clear()

    def build(self, number, attempt=1, status='completed', stopped=True, left=False):
        """GitHub shows this build from now on. Stopped: the machine's fault, worth one more try."""
        steps = [dict(name='Build and test', conclusion=None if stopped else 'success')]
        if left:                                                     # Forge did not need it
            stopped, steps = False, [dict(name='Ask Forge', conclusion='success'), dict(name='Build and test', conclusion='skipped')]
        about = dict(id=100 + number, run_number=number, run_attempt=attempt, head_sha=self.head, status=status, conclusion='cancelled' if stopped else 'success', run_started_at=self.hub.time())
        self.hub.builds = [r for r in self.hub.builds if r['run_number'] != number] + [run(**about)]
        self.hub.jobs[100 + number, attempt] = [job(run_id=100 + number, run_attempt=attempt, head_sha=self.head, status=status, conclusion=about['conclusion'], steps=steps, created_at=self.hub.time(), started_at=self.hub.time())]

    def look(self):
        return look(self.p, self.now, self.head, BASE, self.first, 3)

    def again(self, key):
        self.p.want(self.now, dict(do='again', key=key, work=1, head=self.head))
        self.assertEqual([f['ok'] for f in self.finish()], [True])

    def opened(self):
        return [x[0] for x in self.hub.log].count('open')

    def test_an_old_answer_does_not_ask_again(self):
        """As seen live: two retries of one commit six seconds apart, and the second stopped the build of the first."""
        self.build(5)
        self.assertEqual((self.look()['what'], self.look()['again']), ('stopped', True))
        self.again('again:1')
        for n in range(5):                                           # GitHub shows only the old one
            self.now += 6
            self.start()
            self.assertEqual(self.look()['state'], 'waiting')
        self.build(6, status='in_progress')
        self.assertEqual(self.look()['state'], 'waiting')
        self.build(6, stopped=False)
        self.assertEqual(self.look()['state'], 'passed')
        self.assertEqual(self.opened(), 1)

    def test_whoever_else_asks_does_not_stop_the_build_that_was_asked_for(self):
        self.build(5)
        self.again('again:1')
        self.start()
        self.again('phone:1')                                        # nothing new to see yet
        self.build(6, status='in_progress')
        self.again('phone:2')                                        # it is being built
        self.assertEqual(self.opened(), 1)
        self.build(6)
        self.assertEqual(self.look()['builds'], 2)
        self.again('again:2')                                        # a failure of its own
        self.assertEqual((self.opened(), self.look()['state']), (2, 'waiting'))

    def test_the_same_run_once_more_is_a_new_build(self):
        self.build(5)
        self.again('again:1')
        self.build(5, attempt=2, stopped=False)
        self.assertEqual(self.look()['state'], 'passed')

    def test_a_build_that_was_seen_stays_old_when_the_list_forgets_it(self):
        self.build(5)
        self.look()
        kept, self.hub.builds = self.hub.builds, []
        self.again('again:1')
        self.hub.builds = kept
        self.assertEqual(self.look()['state'], 'waiting')

    def test_a_build_that_was_not_needed_does_not_answer_when_it_is_needed(self):
        self.build(5, left=True)
        answer = self.look()
        self.assertEqual((answer['what'], answer['again'], answer['builds'], answer['runs']), ('not needed', True, 0, 1))
        self.again('again:1')
        for n in range(5):                                           # GitHub shows only the one that was left out
            self.now += 6
            self.start()
            self.assertEqual(self.look()['state'], 'waiting')
        self.again('phone:1')
        self.assertEqual(self.opened(), 1)
        self.build(6)
        answer = self.look()                                         # its first real build, so the Mac's fault gets its second chance
        self.assertEqual((answer['what'], answer['again'], answer['builds'], answer['runs']), ('stopped', True, 1, 2))
        self.again('again:2')
        self.build(7, stopped=False)
        self.assertEqual((self.look()['state'], self.opened()), ('passed', 2))

    def test_a_build_that_never_comes_is_the_machines_trouble_and_ends(self):
        self.build(5)
        self.again('again:1')
        asked = self.p.asked_again(self.head)[1]
        self.now = asked + ANSWER - 10
        self.assertEqual(self.look()['state'], 'waiting')
        self.again('phone:1')                                        # asking again does not make the wait longer
        self.now = asked + ANSWER + 1
        answer = self.look()
        self.assertEqual((answer['state'], answer['what'], answer['again']), ('machine', 'not started', False))
        self.assertEqual(self.opened(), 1)
        self.again('again:2')                                        # the manager wants it tried once more
        self.assertEqual((self.opened(), self.look()['state']), (2, 'waiting'))

    def test_the_program_dies_at_every_write(self):
        self.build(5)
        self.look()
        for at in range(20):
            left = [at]

            def die():
                left[0] -= 1
                if left[0] == -1:
                    raise hub.Crash
            self.now, before = self.now + 2 * ANSWER, self.opened()
            self.p.store.before_write = die
            try:
                self.again(f'k{at}')
            except hub.Crash:
                self.start()
                self.again(f'k{at}')
            self.assertEqual((self.opened(), self.look()['state']), (before + 1, 'waiting'), at)
            if left[0] >= 0:
                self.assertGreater(at, 4)
                return
        self.fail('it never ends')


if __name__ == '__main__':
    unittest.main()
