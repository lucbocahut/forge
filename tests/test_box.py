"""One session from start to gone. Runs against a pretend container program, and against a real one where FORGE_BOX_LIVE names an image."""
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import mkdtemp
import time
import unittest
from unittest.mock import patch

from forge.box.docker import Docker, Unclear
from forge.box.package import read, scrub
from forge.box.runner import NotYet
from forge.box.source import Source, Unusable
from forge.engine import Engine, Store
from simulation.world import furnish
from tests.box.pretend import Killed, Pretend
from tests.box.world import KEY, World, git, project

LIVE = os.environ.get('FORGE_BOX_LIVE')


def running(world):
    """The agents' own programs, as this machine sees them, in or out of a container."""
    if not LIVE:
        return world.docker.alive()
    found = subprocess.run(['pgrep', '-f', 'python.* /opt/forge/(fake|job).py'], capture_output=True, text=True).stdout.split()
    return [int(p) for p in found]


class Case(unittest.TestCase):
    def setUp(self):
        self.root = Path(mkdtemp(prefix='box-')).resolve()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.world = self.make(self.root)

    def make(self, root, **more):
        if LIVE:
            world = World(root, Docker(), image=LIVE, name='box-' + root.name[-6:].lower().replace('_', 'x'), seccomp=os.environ.get('FORGE_BOX_SECCOMP'), user=f'{os.getuid()}:{os.getgid()}', **more)
            self.addCleanup(self.sweep, world)
        else:
            (root / 'docker').mkdir(parents=True)
            docker = Pretend(root / 'docker')
            self.addCleanup(docker.close)
            world = World(root, docker, **more)
        return world

    @staticmethod
    def sweep(world):
        for fence in world.place.look():
            world.place.remove(fence)
        world.docker(['network', 'rm', world.place.uplink], check=False)


class Sessions(Case):
    def test_a_builder_hands_in_one_checked_change(self):
        w = self.world
        w.start('f1', ['commit'], result={'checks': []})
        done = w.finish('f1')
        head = done['result']['head']
        self.assertEqual(git(w.root / 'source/atlas.git', 'show', head + ':new.txt'), 'done')
        self.assertEqual(git(w.root / 'source/atlas.git', 'log', '-1', '--format=%an', head), 'Forge')
        self.assertEqual(git(w.root / 'source/atlas.git', 'rev-parse', head + '^'), w.commits[1])
        self.assertEqual(set(done['result']), {'head', 'checks'})
        self.assertEqual(w.place.look(), {})
        self.assertGreater(done['measured']['disk'], 0)
        self.assertNotIn(KEY.encode(), w.on_disk())

    def test_an_inspector_gives_a_verdict_and_can_hand_in_no_code(self):
        w = self.world
        w.start('f1', ['commit'], task='check', about='code', head=w.commits[0], result={'passed': True, 'findings': [], 'earlier': [], 'advice': [], 'looked_at': ['new.txt']})
        done = w.finish('f1')
        self.assertTrue(done['result']['passed'])
        self.assertNotIn('head', done['result'])
        self.assertFalse((w.runner.folder('f1') / 'kept/changes').exists())
        self.assertEqual(git(w.root / 'source/atlas.git', 'for-each-ref', 'refs/forge'), '')

    def test_the_tests_run_on_both_commits_together_without_a_model(self):
        w = self.world
        for fence, test in (('good', 'grep -q two a.txt'), ('bad', 'grep -q one a.txt')):
            w.start(fence, task='check', about='test', head=w.commits[0], tip=w.commits[1], settings={'program': None}, test=test)
            self.assertEqual(w.finish(fence)['result'], {'result': 'passed' if fence == 'good' else 'failed'})

    def test_commits_that_do_not_fit_together_are_a_conflict(self):
        w = self.world
        work = w.root / 'source/atlas-work'
        git(work, 'checkout', '-q', w.commits[0]); (work / 'a.txt').write_text('three\n'); git(work, 'commit', '-qam', 'other')
        other = git(work, 'rev-parse', 'HEAD')
        git(w.root / 'source/atlas.git', 'fetch', '-q', str(work), other + ':refs/heads/other')
        w.start('f1', task='check', about='test', head=other, tip=w.commits[1], settings={'program': None}, test='true')
        self.assertEqual(w.finish('f1')['result'], {'result': 'conflict'})

    def test_a_crash_is_a_failure_and_a_limit_is_nobodys(self):
        w = self.world
        w.start('f1', ['crash']); w.start('f2', ['limit'])
        w.finish('f1', 'f2')
        self.assertIn('failed', w.sessions['f1']['done']['result'])
        self.assertTrue(w.sessions['f2']['done']['away'])
        self.assertEqual([(f['name'], f['state'], f['seconds']) for f in w.heard if f['kind'] == 'model'], [('fake', 'limit', 120)])

    def test_a_silent_one_does_not_move_and_ends_at_its_time(self):
        w = self.world
        w.start('f1', ['hang'], settings={'limits': {'minutes': .12}})
        done = w.finish('f1')
        self.assertIn('ran out of time', done['result']['failed'])
        self.assertLessEqual(sum('f1' in f['moved'] for f in w.heard if f['kind'] == 'machine'), 2)

    def test_tests_that_run_out_of_time_run_once_more_and_a_failed_test_counts_at_once(self):
        w = self.world
        w.runner.load = lambda: 999                            # a busy machine excuses nothing
        def test(fence, command, tip=w.commits[1]):
            w.start(fence, task='check', about='test', head=w.commits[0], tip=tip, settings={'program': None, 'limits': {'minutes': .12}}, test=command)
            return w.finish(fence)
        self.assertEqual(test('f1', 'exit 1')['result'], {'result': 'failed'})
        self.assertTrue(test('f2', 'sleep 60')['away'])
        self.assertEqual(test('f3', 'echo waiting; sleep 60')['result'], {'result': 'failed'})
        self.assertIn('waiting\n\nIt was still running', w.outcome('f3')['said'])
        self.assertTrue(test('f4', 'sleep 60', tip=w.commits[0])['away'])      # another pair of commits
        self.assertEqual(w.sessions['f1']['done']['measured']['load'], 999)

    def test_an_inspector_that_hangs_is_no_pass_for_the_engine(self):
        w = self.world
        w.start('f1', ['claim', 'hang'], task='check', about='code', head=w.commits[0], result={'passed': True}, settings={'limits': {'minutes': .12}})
        done = w.finish('f1')
        self.assertEqual((w.outcome('f1')['status'], list(done['result'])), ('late', ['failed']))
        db = Store()
        self.addCleanup(db.db.close)
        furnish(db)
        db.add('work', project=1, title='x', why='', checks=['test', 'code'], minutes_limit=1, made_at=0, head='h1')
        iris = db.value("SELECT id FROM agent WHERE name = 'Iris'")
        db.add('session', agent=iris, work=1, task='check', about='code', head='h1', fence='f1', project=1, machine=2, memory_mb=1, started_at=0, progress_at=0, deadline=9, reason='')
        Engine(db).report(1, done)
        self.assertEqual(db.value("SELECT ending FROM session WHERE fence = 'f1'"), 'failed')
        self.assertEqual(db.value('SELECT count(*) FROM verdict'), 0)

    def test_one_that_ignores_stop_is_gone_all_the_same(self):
        w = self.world
        w.start('f1', ['ignore stop', 'hang'])
        w.until(lambda: w.runner.folder('f1').joinpath('pulse').exists())
        w.stop('f1'); began = time.monotonic()
        w.finish('f1')
        self.assertLess(time.monotonic() - began, 30)
        self.assertEqual(w.outcome('f1')['status'], 'stopped')

    def test_one_that_freezes_the_program_that_watches_it_is_killed_from_outside(self):
        w = self.world
        w.start('f1', ['freeze job'])
        w.until(lambda: 'seen' in w.sessions['f1']); time.sleep(1.5)
        w.stop('f1'); w.step(); w.late = 60
        w.finish('f1', seconds=20)

    def test_a_flood_of_output_is_not_kept(self):
        w = self.world
        w.start('f1', ['flood', 'commit'])
        self.assertIn('head', w.finish('f1')['result'])
        self.assertLess(len(w.on_disk()), 200_000)

    def test_nothing_of_a_session_runs_once_it_is_gone(self):
        w = self.world
        w.start('f1', ['freeze job']); w.start('f2', ['forge report'], task='check', about='code', head=w.commits[0]); w.start('f3', ['ignore stop', 'hang'])
        w.until(lambda: len(running(w)) >= 3)
        w.stop('f1'); w.stop('f3')
        w.finish('f1', 'f2', 'f3', seconds=90)
        self.assertEqual(running(w), [])

    def test_paused_work_keeps_disk_only_and_goes_on(self):
        w = self.world
        w.start('f1', ['commit', 'draft', 'hang'], say='the word is brindlewock')
        w.until(lambda: w.runner.folder('f1').joinpath('pulse').exists()); time.sleep(1)
        w.stop('f1'); w.finish('f1')
        self.assertEqual(w.place.look(), {})
        w.start('f2', ['read draft', 'recall', '0', 'commit'], continues='f1', text='more\n')
        done = w.finish('f2')
        self.assertEqual((done['result']['draft'], done['result']['heard']), ('half done\n', 'the word is brindlewock\n'))
        self.assertEqual(git(w.root / 'source/atlas.git', 'log', '--format=%s', w.commits[1] + '..' + done['result']['head']).splitlines(), ['Do the work', 'Do the work'])

    def test_without_what_was_kept_it_starts_fresh(self):
        w = self.world
        w.start('f1', ['draft', 'hang'])
        w.until(lambda: w.runner.folder('f1').joinpath('pulse').exists())
        w.stop('f1'); w.finish('f1')
        (w.runner.folder('f1') / 'kept/changes').write_bytes(b'broken'); (w.runner.folder('f1') / 'kept/conversation').unlink()
        w.start('f2', ['read draft', 'commit'], continues='f1')
        self.assertIsNone(w.finish('f2')['result']['draft'])

    def test_unfinished_files_alone_are_kept_too(self):
        w = self.world
        w.start('f1', ['draft', 'hang'])
        w.until(lambda: w.runner.folder('f1').joinpath('pulse').exists()); time.sleep(1)
        w.stop('f1'); w.finish('f1')
        w.start('f2', ['read draft', 'commit'], continues='f1')
        self.assertEqual(w.finish('f2')['result']['draft'], 'half done\n')

    def test_a_builder_that_waits_for_the_mac_goes_on_with_its_files(self):
        w = self.world
        w.start('f1', ['draft'], answer={'outcome': 'waits', 'summary': 'The Mac is not free.', 'missing': [], 'why': None, 'result': None})
        self.assertEqual(w.finish('f1')['result'], {'waits': 'mac'})
        w.start('f2', ['read draft', 'commit'], continues='f1')
        self.assertEqual(w.finish('f2')['result']['draft'], 'half done\n')

    def test_no_change_is_no_result(self):
        w = self.world
        w.start('f1', [])
        self.assertIn('changed nothing', w.finish('f1')['result']['failed'])
        w.start('f2', [], answer={'outcome': 'done', 'summary': 'The button is there already.', 'missing': [], 'why': None, 'result': {'title': 'x', 'changes': ['none'], 'how_tested': 'I read Menu.swift.'}})
        self.assertEqual(w.finish('f2')['result']['failed'], 'it changed nothing. The builder says: The button is there already. I read Menu.swift.')

    def test_only_finished_work_is_cleaned(self):
        w = self.world
        w.start('f1', ['commit'], work=1); w.start('f2', ['hang'], work=2)
        w.finish('f1')
        w.extra = [{'do': 'clean', 'key': 'c1', 'machine': 'server', 'works': [1], 'results': ['f1']}, {'do': 'clean', 'key': 'c2', 'machine': 'server', 'works': [2]}]
        w.step()
        self.assertFalse(w.runner.folder('f1').exists())
        self.assertTrue(w.runner.folder('f2').exists())
        self.assertEqual([c['key'] for c in w.extra], ['c2'])
        w.stop('f2'); w.finish('f2'); w.step()
        self.assertEqual(w.extra, [])

    def test_a_result_is_kept_until_it_is_on_github(self):
        w = self.world
        w.start('f1', ['commit'], work=1); w.start('f2', ['crash'], work=1)
        w.finish('f1', 'f2')
        file = w.runner.folder('f1') / 'kept/changes'
        saved = file.read_bytes()
        w.extra = [{'do': 'clean', 'key': 'c1', 'machine': 'server', 'works': [1]}]
        w.step()
        self.assertEqual(w.extra, [])                                  # the engine can go on cleaning
        self.assertFalse(w.runner.folder('f2').exists())               # there is no result in it to wait for
        for _ in range(3):
            w.new_runner(); w.step()                                   # a crash and a new start change nothing
            self.assertEqual(file.read_bytes(), saved)
        w.extra = [{'do': 'clean', 'key': 'c2', 'machine': 'server', 'works': [1], 'results': ['f1']}]
        w.step()
        self.assertFalse(w.runner.folder('f1').exists())
        self.assertEqual(w.runner.all(), [])

    def test_what_is_not_there_yet_is_waited_for(self):
        w = self.world
        prepare, login, tries = w.runner.prepare, w.runner.login, []
        def later(real):
            def ask(*args):
                tries.append(args)
                if len(tries) % 3:
                    raise NotYet('still being made')
                return real(*args)
            return ask
        w.runner.prepare, w.runner.login = later(prepare), later(login)
        w.start('f1', ['commit'])
        self.assertIn('head', w.finish('f1')['result'])
        self.assertEqual((len(tries), w.docker.starts if not LIVE else []), (6, [w.place.agent('f1')] if not LIVE else []))

    def test_an_answer_the_engine_could_not_use_is_a_failure(self):
        w = self.world
        def refuse(command, answer):
            raise ValueError('it says nothing')
        w.runner.form = refuse
        w.start('f1', ['commit'])
        self.assertEqual(w.finish('f1')['result'], {'failed': 'it says nothing'})

    def test_a_blocked_builder_says_what_it_lacks_and_not_that_it_changed_nothing(self):
        w, lacks = self.world, {'kind': 'access', 'name': 'the older commit', 'why': 'There is no remote.'}
        w.start('f1', [], answer={'outcome': 'blocked', 'summary': 'That commit is not here.', 'missing': [lacks, 'nonsense']})
        self.assertEqual(w.finish('f1')['result'], {'failed': 'That commit is not here.', 'cannot': True, 'missing': [lacks]})

    def test_an_agent_that_says_it_cannot_is_told_apart(self):
        w = self.world
        for fence, answer in (('f1', {'outcome': 'failed', 'why': 'There is no phone.'}), ('f2', {'outcome': 'blocked', 'summary': 'It needs a key.'})):
            w.start(fence, task='check', about='code', head=w.commits[0], answer=answer)
        w.finish('f1', 'f2')
        self.assertEqual([w.sessions[f]['done']['result'] for f in ('f1', 'f2')],
                         [{'failed': 'There is no phone.', 'cannot': True}, {'failed': 'It needs a key.', 'cannot': True, 'missing': []}])

    def test_a_result_the_engine_names_goes_with_its_work(self):
        w = self.world
        w.start('f1', ['commit'], work=1); w.start('f2', ['commit'], work=1)
        w.finish('f1', 'f2')
        w.extra = [{'do': 'clean', 'key': 'c1', 'machine': 'server', 'works': [1], 'results': ['f1', 'never came here']}]
        w.step()
        self.assertFalse(w.runner.folder('f1').exists())
        self.assertTrue(w.runner.result('f2').exists())                # not named: this may be the only copy

    def test_killed_while_deleting_it_goes_on(self):
        w = self.world
        w.start('f1', ['commit'], work=1); w.finish('f1')
        w.extra = [{'do': 'clean', 'key': 'c1', 'machine': 'server', 'works': [1], 'results': ['f1']}]
        with patch('forge.box.runner.shutil.rmtree', side_effect=OSError('killed')), self.assertRaises(OSError):
            w.step()
        w.new_runner(); w.step()
        self.assertEqual((w.extra, list(w.runner.sessions.iterdir())), ([], []))


class Speed(Case):
    READY = {'lock': 'lock', 'folder': 'packages'}
    INSTALL = 'mkdir -p packages/one && cp lock packages/one/from'

    def lock(self, text, on='main'):
        """-> a commit with this lock file"""
        work = self.world.root / 'source/atlas-work'
        git(work, 'checkout', '-q', on)
        (work / 'lock').write_text(text); git(work, 'add', '-A'); git(work, 'commit', '-qm', 'lock ' + text)
        commit = git(work, 'rev-parse', 'HEAD')
        git(self.world.root / 'source/atlas.git', 'fetch', '-q', str(work), f'{commit}:refs/heads/x{commit}')
        return commit

    def test_a_session_that_ends_wakes_the_runner_at_once(self):
        w = self.world
        w.start('f1', ['1', 'commit'])
        w.step(); began = time.monotonic()
        self.assertTrue(w.runner.wait(20))
        self.assertLess(time.monotonic() - began, 8)
        w.step()
        self.assertIn('done', w.sessions['f1'])
        w.finish('f1')
        w.start('f2', ['commit']); w.step(); time.sleep(3)             # it ended while nobody listened
        began = time.monotonic()
        self.assertTrue(w.runner.wait(20))
        self.assertLess(time.monotonic() - began, 2)
        w.finish('f2'); w.step(); began = time.monotonic()
        self.assertFalse(w.runner.wait(1))
        self.assertLess(time.monotonic() - began, 3)

    def make_ready(self, fence, tip, **more):
        self.world.start(fence, task='ready', tip=tip, work=None, settings={'program': None}, test=self.INSTALL, ready=self.READY, **more)
        self.world.finish(fence)

    def check(self, fence, head, tip, test='cat packages/one/from'):
        """The tests of a job. They spoil the packages, which must change nothing for the next one."""
        w = self.world
        w.start(fence, task='check', about='test', head=head, tip=tip, settings={'program': None}, test=f'{test}; x=$?; echo spoiled > packages/one/from; exit $x', ready=self.READY)
        done = w.finish(fence)['result']
        return done['result'], w.outcome(fence)['ready'], w.outcome(fence)['said']

    def test_ready_packages_are_a_copy_and_only_for_the_same_lock_file(self):
        w = self.world
        main, job = self.lock('A'), w.commits[1]
        self.assertEqual(self.check('before', job, main)[:2], ('failed', False))
        self.make_ready('r1', main)
        self.assertEqual(self.check('one', job, main), ('passed', True, 'A'))
        self.assertEqual(self.check('two', job, main), ('passed', True, 'A'))
        other = self.lock('B', main)                                   # a job that changes the lock file
        self.assertEqual(self.check('three', other, main, test=self.INSTALL)[:2], ('passed', False))
        self.assertEqual(self.check('four', job, main), ('passed', True, 'A'))
        self.assertEqual(len(list((w.root / 'runner/packages').rglob('*.tar'))), 1)
        if not LIVE:
            w.image = 'sha256:' + 'b' * 64                             # another image: other packages
            self.assertFalse(self.check('five', job, main)[1])
            self.READY = {**self.READY, 'image': 'sha256:' + 'a' * 64}  # unless it says where they were made
            self.assertEqual(self.check('six', job, main), ('passed', True, 'A'))

    def test_an_agent_gets_the_packages_of_the_tests(self):
        w = self.world
        main = self.lock('A')
        self.make_ready('r1', main)
        w.start('b1', ['commit'], tip=main, ready={**self.READY, 'image': w.image}); w.finish('b1')
        self.assertTrue(w.outcome('b1')['ready'])

    def test_what_the_image_says_about_its_tools_holds_and_nothing_secret(self):
        w = self.world
        w.start('f1', task='check', about='test', head=w.commits[1], settings={'program': None}, test='echo "$PYTHON_VERSION ${GPG_KEY:-none} ${LD_PRELOAD:-none} $PATH"')
        w.finish('f1')
        self.assertRegex(w.outcome('f1')['said'], r'^3\.12\.\d+ none none /usr/local/bin:/usr/bin:/bin')

    def test_nothing_but_the_main_branch_makes_ready_packages(self):
        w = self.world
        main = self.lock('A'); job = self.lock('B', main)
        self.make_ready('r1', main, head=job)
        self.assertIn('main branch alone', w.sessions['r1']['done']['result']['failed'])
        w.start('r2', ['commit'], task='ready', tip=main, work=None, ready=self.READY); w.finish('r2')
        w.start('r3', task='ready', tip=main, work=None, settings={'program': None}, test='true', ready={'lock': '../lock', 'folder': 'packages'}); w.finish('r3')
        w.start('r4', task='ready', tip=main, work=None, settings={'program': None}, test='false', ready=self.READY); w.finish('r4')
        self.assertEqual(list((w.root / 'runner/packages').rglob('*.tar')), [])


class Secrets(Case):
    def test_a_login_in_the_work_the_answer_or_the_conversation_goes_nowhere(self):
        w = self.world
        for fence, act in (('code', 'login in code'), ('answer', 'login in answer'), ('talk', 'login in talk'), ('out', 'print login')):
            w.start(fence, [act, *(['commit'] if act != 'login in code' else [])])
        w.finish('code', 'answer', 'talk', 'out')
        self.assertIn('login in its work', w.sessions['code']['done']['result']['failed'])
        self.assertIn('login in its report', w.sessions['answer']['done']['result']['failed'])
        self.assertIsNone(w.outcome('talk')['conversation'])
        self.assertIn('head', w.sessions['out']['done']['result'])
        self.assertNotIn(KEY, json.dumps(w.heard))
        kept = [p for p in (w.root / 'runner').rglob('*') if p.is_file() and KEY.encode() in p.read_bytes()]
        self.assertEqual(kept, [])

    def test_words_that_look_like_keys_are_removed(self):
        self.assertEqual(scrub('a ghp_abc123 b "refresh_token": "opaque-value" c my"key', ['my"key-long-enough', 'my"key']), 'a [removed] b "refresh_token": "[removed]" c [removed]')


class Packages(Case):
    def test_only_the_report_of_this_session_that_fits_how_it_ended_counts(self):
        got = {'code': 0, 'memory': False, 'report': json.dumps({'status': 'ok', 'fence': 'f1'}).encode(), 'conversation': None, 'changes': None}
        self.assertEqual(read('f1', got, [])['status'], 'ok')
        for wrong in ({'code': 137}, {'memory': True}, {'report': None}, {'report': b'[]'}, {'report': b'{"status": "ok", "fence": "f0"}'}, {'report': b'\xff'}):
            self.assertEqual(read('f1', {**got, **wrong}, [])['status'], 'failed', wrong)

    def test_only_sensible_numbers_of_tokens_are_passed_on(self):
        for tokens, right in (({'in': 5, 'cached': 2, 'out': 1}, True), ({'in': -5, 'cached': 2, 'out': 1}, False), ({'in': '5', 'cached': 2, 'out': 1}, False),
                              ({'in': 5}, False), ({'in': 10**40, 'cached': 2, 'out': 1}, False), ([], False)):
            report = json.dumps({'status': 'ok', 'fence': 'f1', 'tokens': tokens}).encode()
            got = read('f1', {'code': 0, 'memory': False, 'report': report, 'conversation': None, 'changes': None}, [])
            self.assertEqual((got['status'], got['tokens']), ('ok', tokens if right else None))

    def test_a_forged_report_is_no_pass(self):
        w = self.world
        w.start('f1', ['forge report'], task='check', about='code', head=w.commits[0])
        self.assertIn('failed', w.finish('f1')['result'])

    def test_a_link_out_of_the_project_is_refused(self):
        w = self.world
        for fence, goal in (('out', '../../etc/passwd'), ('root', '/etc/passwd'), ('fine', 'a.txt')):
            w.start(fence, ['link'], goal=goal)
        w.finish('out', 'root', 'fine')
        self.assertIn('leaves the project', w.sessions['out']['done']['result']['failed'])
        self.assertIn('leaves the project', w.sessions['root']['done']['result']['failed'])
        self.assertIn('head', w.sessions['fine']['done']['result'])

    def test_changes_must_be_whole_and_stand_on_the_commit(self):
        w = self.world
        shutil.copytree(self.root / 'source', self.root / 'before')
        source = Source(lambda name: self.root / 'before' / (name + '.git'))
        w.start('f1', ['commit']); head = w.finish('f1')['result']['head']
        bundle = w.runner.folder('f1') / 'kept/changes'
        for change in ((head, w.commits[0][:-1] + ('e' if w.commits[0][-1] == 'f' else 'f')), (w.commits[0], w.commits[1]), (None, w.commits[1]), ('x', w.commits[1])):
            with self.assertRaises(Unusable):
                source.accept('atlas', bundle, *change, [])
        bundle.write_bytes(bundle.read_bytes()[:-30])
        with self.assertRaises(Unusable):
            source.accept('atlas', bundle, head, w.commits[1], [])

    def test_a_package_has_nothing_of_another_project_or_a_later_commit(self):
        project(self.root / 'source', 'other')
        Source(lambda name: self.root / 'source' / (name + '.git')).pack('atlas', [self.world.commits[0]], self.root / 'p')
        git(self.root, 'init', '-q', 'look')
        git(self.root / 'look', 'fetch', '-q', str(self.root / 'p'), 'refs/forge/in/*:refs/in/*')
        self.assertEqual(git(self.root / 'look', 'rev-list', '--all').split(), [self.world.commits[0]])

    def test_a_late_package_is_not_taken(self):
        w = self.world
        w.start('f1', ['commit'])
        w.step()
        while w.place.look().get('f1') != 'ended':
            time.sleep(.05)
        w.stop('f1'); w.finish('f1')
        self.assertNotIn('done', w.sessions['f1'])
        self.assertEqual(git(w.root / 'source/atlas.git', 'for-each-ref', 'refs/forge'), '')


@unittest.skipIf(LIVE, 'only the pretend program can break off anywhere')
class Restarts(Case):
    def test_killed_at_any_moment_it_starts_once_and_loses_nothing(self):
        for after in (False, True):
            at = 1
            while True:
                root = self.root / f'{after}-{at}'
                w = self.make(root)
                w.docker.die_at, w.docker.after = at, after
                w.start('f1', ['commit'])
                died = False
                end = time.monotonic() + 30
                while w.sessions['f1']['state'] != 'gone':
                    self.assertLess(time.monotonic(), end, at)
                    try:
                        w.step()
                    except Killed:
                        died = True
                        w.new_runner()
                    time.sleep(.01)
                self.assertEqual(len(w.docker.starts), 1, (after, at))
                self.assertIn('head', w.sessions['f1']['done']['result'], (after, at))
                w.docker.die_at = None
                self.assertEqual(w.place.look(), {})
                shutil.rmtree(root)
                if not died:
                    break
                at += int(os.environ.get('FORGE_BOX_STEP', 11))
        self.assertGreater(at, 40)

    def test_an_unclear_answer_is_never_gone(self):
        w = self.world
        w.start('f1', ['hang']); w.until(lambda: 'seen' in w.sessions['f1'])
        w.stop('f1'); w.docker.mute, before = True, len(w.heard)
        with self.assertRaises(Unclear):
            w.step()
        self.assertEqual(len(w.heard), before)
        w.docker.mute = False
        w.finish('f1')

    def test_a_container_that_vanished_is_lost_and_not_started_again(self):
        w = self.world
        w.start('f1', ['hang']); w.until(lambda: 'seen' in w.sessions['f1'])
        w.docker(['rm', w.place.agent('f1')])
        w.finish('f1')
        self.assertEqual((len(w.docker.starts), w.place.look()), (1, {}))
        self.assertNotIn('done', w.sessions['f1'])

    def test_after_a_restart_of_the_machine_it_is_the_machines_trouble(self):
        w = self.world
        w.start('f1', ['hang']); w.until(lambda: 'seen' in w.sessions['f1'])
        w.boot = lambda: 'boot-2'
        w.heard.clear(); w.step()
        self.assertEqual([(f['kind'], f.get('boot'), f.get('running')) for f in w.heard], [('machine', 2, [])])

    def test_a_stop_for_something_unknown_here_still_proves_it_gone(self):
        w = self.world
        w.start('f1', ['hang']); w.until(lambda: 'seen' in w.sessions['f1'])
        shutil.rmtree(w.runner.folder('f1')); w.stop('f1')
        w.step()
        self.assertEqual((w.sessions['f1']['state'], w.place.look()), ('gone', {}))

    def test_two_runners_never_work_at_once(self):
        with self.world.runner.alone(), self.assertRaises(BlockingIOError):
            self.world.step()


if __name__ == '__main__':
    unittest.main()
