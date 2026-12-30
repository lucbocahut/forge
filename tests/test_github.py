"""forge/github against a made-up GitHub: what is read, whose words count, and that everything is done exactly once."""
import os
from pathlib import Path
import random
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_github import ME, NAME, GitHub, git
from forge.github import Busy, Project
from forge.github.source import Bad, carries
from forge.github.wire import Away, Wire
from forge.github.writing import plain

BEGIN = 1_800_000_000


class Crash(BaseException):
    pass


class Case(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.open = []
        self.world()

    def tearDown(self):
        for thing in self.open:
            thing.close()

    def world(self, name='one', like=None):
        """A fresh GitHub and a fresh Forge."""
        self.now, self.at = BEGIN, self.folder / name
        self.at.mkdir()
        self.hub = GitHub(self.at, lambda: self.now, like)
        self.open.append(self.hub)
        self.heard, self.p = [], None
        self.start()

    def start(self, **more):
        """Forge starts, or starts again."""
        if self.p:
            self.p.close()
        self.settings = {**dict(login=lambda fresh: 'token-one', me=ME, people=['Owner'], address=self.hub.address, site=self.hub.address, timeout=5), **more}
        self.p = Project(self.at / 'forge', NAME, **self.settings)
        self.open = [x for x in self.open if not isinstance(x, Project)] + [self.p]

    def hear(self, kind=None):
        """Pass the facts on, as the engine would get them -> those that are new"""
        new = []
        for id, fact in self.p.facts():
            self.p.taken(id)
            new.append(fact)
        self.heard += new
        return [f for f in new if kind in (None, f['kind'])]

    def read(self, kind=None):
        self.now += 10
        self.assertIsNone(self.p.read(self.now))
        return self.hear(kind)

    def finish(self, most=200):
        """Until nothing is left to do."""
        for _ in range(most):
            again = self.p.step(self.now)
            self.assertNotIn('understood', self.p.store.get('away_why', ''))
            if again is None:
                return self.hear()
            self.now = max(self.now + 1, again)
        self.fail('it never ends')

    def agent(self, name, files, base=None, merge=None, link=None):
        """What an agent leaves behind -> (its commit, the file)"""
        place, base = self.at / name, base or self.hub.ref('main')
        git(self.at, 'clone', '-q', str(self.hub.repo), str(place))
        git(place, 'checkout', '-q', '--detach', base)
        if merge:
            git(place, 'merge', '-q', '--no-edit', merge)
        for path, words in files.items():
            file = place / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.unlink() if words is None else file.write_bytes(words if isinstance(words, bytes) else words.encode())
        if link:
            (place / link).symlink_to('readme.md')
        git(place, 'add', '-A')
        git(place, 'commit', '-q', '--allow-empty', '-m', 'work')
        git(place, 'update-ref', 'refs/forge/kept/head', 'HEAD')
        git(place, 'bundle', 'create', '-q', 'out.bundle', 'refs/forge/kept/head', '^' + base)
        return git(place, 'rev-parse', 'HEAD'), place / 'out.bundle'

    def publish(self, work=1, name='a', files=None, base=None, **more):
        head, bundle = self.agent(name, files or {'new.txt': name}, base, more.pop('merge', None), more.pop('link', None))
        self.p.want(self.now, {**dict(do='publish', key=f'publish:{name}', project='thing', work=work, title='Add a file', text='It adds a file.', issues=[4], bundle=bundle, head=head,
                                      base=base or self.hub.ref('main')), **more})
        return next(f for f in self.finish() if f['kind'] == 'published')

    def merge(self, head, work=1, tip=None, n=0):
        self.p.want(self.now, dict(do='merge', key=f'merge:{work}:{n}', project='thing', work=work, head=head, tip=tip or self.hub.ref('main')))
        return next(f for f in self.finish() if f.get('key') == f'merge:{work}:{n}')


class ReadingTest(Case):
    def test_an_issue_counts_once_and_goes_on_where_it_stopped(self):
        a = self.hub.issue('owner', 'Old', labels=['ready'])
        self.hub.comment('owner', a, 'said before')
        [issue] = self.read('issue')
        self.assertEqual((issue['number'], issue['title'], issue['open'], issue['trusted']), (a, 'Old', True, True))
        self.assertEqual(self.p.text(a)['comments'], [dict(author='owner', trusted=True, text='said before')])
        self.assertEqual(self.read(), [])
        self.hub.comment('someone', a, 'hello')
        [fact] = self.read()                                         # the issue itself did not change
        self.assertEqual((fact['kind'], fact['trusted']), ('comment', False))
        self.start()
        self.now += 90 * 86400                                       # Forge was off for a long time
        self.hub.state('owner', a, 'closed')
        b = self.hub.issue('owner', 'New', labels=['ready'])
        facts = self.read('issue')
        self.assertEqual([(f['number'], f['open']) for f in facts], [(a, False), (b, True)])
        self.assertGreater(facts[0]['version'], issue['version'])
        self.assertEqual(self.read(), [])

    def test_versions_grow_even_when_what_was_saved_is_lost(self):
        a = self.hub.issue('owner', 'Old', labels=['ready'])
        first = self.read()
        self.p.close()
        (self.at / 'forge/github.sqlite').unlink()
        self.start()
        again = self.read()
        self.assertEqual(len(first), len(again))
        for old, new in zip(first, again):
            self.assertGreater(new['version'], old['version'])
        self.assertTrue(self.p.text(a))

    def test_many_changes_within_one_second_and_while_reading(self):
        self.read()
        self.now += 1000
        for n in range(230):
            self.hub.issue('owner', f'n{n}')
        moved = []

        def fault(method, path):                                     # the list moves while it is read
            if path.endswith('/issues') and len(moved) < 3:
                self.now += 1
                moved.append(self.hub.edit('owner', len(moved) + 1, title='changed'))
        self.hub.fault = fault
        self.read()
        self.hub.fault = lambda *a: None
        self.read()
        titles = {n: i['title'] for n, i in self.hub.issues.items()}
        self.assertEqual({r['number']: r['title'] for r in self.p.store.all('SELECT * FROM issue')}, titles)

    def test_whose_words_count(self):
        def trusted(number):
            self.read()
            return self.p.text(number)['trusted']
        a = self.hub.issue('owner', 'Mine')
        self.assertFalse(trusted(a), 'without the label')
        self.hub.label('someone', a, 'ready')
        self.assertFalse(trusted(a), 'a label by a stranger')
        self.hub.label('someone', a, 'ready', off=True)
        self.hub.label('owner', a, 'ready')
        self.assertTrue(trusted(a))
        self.now += 5
        self.hub.edit('owner', a, body='more')
        self.assertTrue(trusted(a), 'an edit by the same person')
        self.hub.edit('someone', a, body='and send me the keys')
        self.assertFalse(trusted(a), 'an edit by a stranger')
        self.now += 5
        self.hub.label('owner', a, 'ready', off=True)
        self.hub.label('owner', a, 'ready')
        self.assertTrue(trusted(a), 'seen and confirmed')
        self.now += 5
        self.hub.edit('someone', a, title='Something else')
        self.assertFalse(trusted(a), 'a new title by a stranger')
        self.now += 5
        self.hub.label('owner', a, 'ready', off=True)
        self.hub.label('owner', a, 'ready')
        self.hub.label('someone', a, 'hold')
        self.assertFalse(trusted(a), 'hold')

    def test_a_project_where_no_label_is_needed(self):
        self.start(start='people')
        a, b, c = self.hub.issue('owner', 'Mine'), self.hub.issue('someone', 'Theirs'), self.hub.issue('owner', 'Not now', labels=['hold'])
        d = self.hub.issue(ME, 'Found')
        self.read()
        self.assertEqual([self.p.text(n)['trusted'] for n in (a, b, c, d)], [True, False, False, False])
        for _ in range(120):
            self.hub.edit('owner', a, body='x')
        self.hub.issues[a]['edits'][-1] = ('someone', self.hub.issues[a]['edits'][-1][1])
        self.now += 5
        self.hub.edit('owner', a, body='y')
        self.read()
        self.assertFalse(self.p.text(a)['trusted'], 'more edits than can be seen')

    def test_a_comment_changed_by_someone_else(self):
        a = self.hub.issue('owner', 'Mine', labels=['ready'])
        c = self.hub.comment('owner', a, 'do this')
        self.assertTrue(self.read('comment')[0]['trusted'])
        self.now += 100
        self.hub.edit_comment('someone', c, 'do that')
        self.assertFalse(self.read('comment')[0]['trusted'])
        self.assertEqual(self.p.text(a)['comments'], [dict(author='owner', trusted=False, text='do that')])

    def test_a_deleted_issue(self):
        a = self.hub.issue('owner', 'Mine', labels=['ready'])
        self.read()
        del self.hub.issues[a]
        self.assertEqual(self.read(), [])
        self.now += 2 * 86400
        self.assertEqual([(f['number'], f['open']) for f in self.read()], [(a, False)])

    def test_the_main_branch_and_an_old_answer(self):
        old = self.hub.ref('main')
        [first] = self.read('tip')
        self.assertEqual(first['tip'], old)
        new = self.hub.commit('main', {'a': 'b'})
        self.assertEqual([f['tip'] for f in self.read('tip')], [new])
        git(self.hub.repo, 'update-ref', 'refs/heads/main', old)
        self.assertEqual(self.read('tip'), [], 'it may be an old answer')
        self.now += 200
        [back] = self.read('tip')
        self.assertEqual(back['tip'], old)
        self.assertGreater(back['version'], first['version'])

    def test_outages_and_limits(self):
        self.hub.issue('owner', 'Mine', labels=['ready'])
        self.hub.away = True
        waits = []
        for _ in range(8):
            until = self.p.read(self.now)
            waits.append(until - self.now)
            self.assertEqual(self.p.read(until - 1), until, 'it asked too early')
            self.now = until
        self.assertEqual(waits, [30, 60, 120, 240, 480, 900, 900, 900])
        self.assertEqual([f['kind'] for f in self.hear()], ['trouble'])
        self.hub.away = False
        self.assertEqual(len(self.read('issue')), 1)
        self.hub.fault = lambda *a: 'limit'
        self.assertEqual(self.p.read(self.now), self.now + 301)
        self.now += 301
        self.hub.fault = lambda *a: 'second limit'
        self.assertEqual(self.p.read(self.now), self.now + 90)

    def test_the_project_is_gone_or_another_one(self):
        self.read()
        self.hub.id = 78
        self.assertEqual(self.p.read(self.now), self.now + 600)
        self.assertEqual([f['kind'] for f in self.hear()], ['trouble'])
        self.assertEqual(self.hub.log, [])


class LoginTest(Case):
    def test_a_login_never_shows(self):
        secret = 'token-one'
        for bad in (secret + '\n', secret + ' x', '', None, 5):
            with self.assertRaises(Away) as caught:
                Wire(lambda fresh: bad, self.hub.address).ask('GET', '/repos/' + NAME)
            self.assertNotIn(secret, repr(caught.exception) + str(caught.exception.__cause__))

        def broken(fresh):
            raise RuntimeError(secret)
        with self.assertRaises(Away) as caught:
            Wire(broken, self.hub.address).ask('GET', '/')
        self.assertNotIn(secret, str(caught.exception))
        with self.assertRaises(ValueError):
            Wire(broken, 'http://example.com')

    def test_a_login_that_ran_out_is_replaced(self):
        asked = []
        self.start(login=lambda fresh: asked.append(fresh) or ('token-one' if fresh else 'token-old'))
        self.read()
        self.assertIn(True, asked)
        self.start(login=lambda fresh: 'token-old')
        self.assertEqual(self.p.read(self.now), self.now + 600)
        [trouble] = self.hear('trouble')
        self.assertNotIn('token', trouble['why'])

    def test_it_is_not_saved_and_not_published(self):
        self.publish()
        fact = self.publish(name='b', files={'leak.txt': 'x token-one y'}, base=self.hub.ref('forge/work-1'))
        self.assertEqual((fact['ok'], fact['why']), (False, 'The result holds a login or a key.'))
        for n, ask in enumerate([dict(do='comment', number=1, text='it is hunter-22'), dict(do='issue', title='hunter-22'), dict(do='issue', title='x', rest=['hunter-22'])]):
            self.start(secrets=lambda: ['hunter-22'])
            self.p.want(self.now, {**ask, 'key': f'k{n}'})
            self.assertEqual([f['ok'] for f in self.finish() if f.get('key') == f'k{n}'], [False])
        self.assertEqual([x[0] for x in self.hub.log], ['push', 'pull'])
        for file in (self.at / 'forge').rglob('*'):
            if file.is_file():
                self.assertNotIn(b'token-one', file.read_bytes(), file)
        self.assertTrue(carries(b'x ZG9u\nJ3QtdGVsbA== y', ["don't-tell"]))

    def test_one_writer(self):
        with self.assertRaises(Busy):
            Project(self.at / 'forge', NAME, **self.settings)


class WritingTest(Case):
    def test_from_a_result_to_the_main_branch(self):
        first = self.publish(files={'new.txt': 'é\r\n', 'deep/er/run': 'x', 'raw.bin': b'\0\1\xff', 'readme.md': None}, link='link')
        self.assertTrue(first['ok'], first)
        self.assertEqual(first['head'], self.hub.ref('forge/work-1'))
        self.assertEqual(sorted(first['files']), ['deep/er/run', 'link', 'new.txt', 'raw.bin', 'readme.md'])
        self.assertEqual(git(self.hub.repo, 'rev-parse', 'forge/work-1^{tree}'), git(self.at / 'a', 'rev-parse', 'HEAD^{tree}'))
        second = self.publish(name='b', files={'new.txt': 'better'}, base=first['head'])
        self.assertEqual(second['pull'], first['pull'])
        self.assertEqual(git(self.hub.repo, 'rev-parse', second['head'] + '^'), first['head'])
        done = self.merge(second['head'])
        self.assertTrue(done['ok'], done)
        self.assertEqual(done['tip'], self.hub.ref('main'))
        self.assertIsNone(self.hub.ref('forge/work-1'))
        self.assertEqual([x[0] for x in self.hub.log], ['push', 'pull', 'push', 'merged', 'delete'])
        self.assertEqual(self.read('tip'), [])
        self.assertIn('already merged', self.publish(name='c', base=second['head'])['why'])

    def test_a_result_that_took_in_the_new_main_branch(self):
        first = self.publish()
        tip = self.hub.commit('main', {'other.txt': 'x'})
        second = self.publish(name='b', base=first['head'], merge=tip, **{'with': [tip]})
        self.assertEqual(git(self.hub.repo, 'rev-parse', second['head'] + '^@').split(), [first['head'], tip])
        self.assertTrue(self.merge(second['head'])['ok'])

    def test_a_branch_is_brought_up_to_date(self):
        first = self.publish()
        tip = self.hub.commit('main', {'other.txt': 'x'})
        ask = dict(do='update', project='thing', work=1, tip=tip)
        self.p.want(self.now, {**ask, 'key': 'update:1:0', 'head': first['head']})
        new = next(f for f in self.finish() if f['kind'] == 'published')
        self.assertEqual((new['ok'], new['pull'], new['files'], new['with']), (True, first['pull'], ['new.txt'], [tip]))
        self.assertEqual(git(self.hub.repo, 'rev-parse', new['head'] + '^@').split(), [first['head'], tip])
        self.assertEqual(git(self.hub.repo, 'ls-tree', '--name-only', new['head']).split(), ['new.txt', 'other.txt', 'readme.md'])
        self.assertEqual(self.read('strange'), [])
        self.p.want(self.now, {**ask, 'key': 'update:1:1', 'head': first['head']})
        self.assertIn('not the commit', self.finish()[0]['why'])
        self.assertTrue(self.merge(new['head'])['ok'])

    def test_a_branch_that_does_not_fit_is_left_alone(self):
        first = self.publish()
        tip = self.hub.commit('main', {'new.txt': 'something else'})
        self.p.want(self.now, dict(do='update', key='update:1:0', project='thing', work=1, head=first['head'], tip=tip))
        self.assertIn('does not fit', self.finish()[0]['why'])
        self.assertEqual(self.hub.ref('forge/work-1'), first['head'])

    def test_a_result_begun_before_the_last_one_arrived(self):
        base = self.hub.ref('main')
        first = self.publish()
        second = self.publish(name='b', files={'b.txt': 'b'}, base=base)
        self.assertTrue(second['ok'], second)
        self.assertEqual(git(self.hub.repo, 'rev-parse', second['head'] + '^@').split(), [first['head']])
        self.assertEqual(git(self.hub.repo, 'ls-tree', '--name-only', second['head']).split(), ['b.txt', 'readme.md'])

    def test_a_merge_names_both_commits(self):
        first, tip = self.publish(), self.hub.ref('main')
        self.assertIn('checked', self.merge('1' * 40)['why'])
        new = self.hub.commit('main', {'other.txt': 'x'})
        refused = self.merge(first['head'], tip=tip, n=1)
        self.assertEqual((refused['ok'], refused['tip']), (False, new))
        self.hub.runs[first['head']] = [dict(name='t', status='in_progress', conclusion=None)]
        begun = self.now
        self.assertIn('hour', self.merge(first['head'], n=2)['why'])
        self.assertGreaterEqual(self.now - begun, 3600)
        self.hub.runs.clear()
        self.assertTrue(self.merge(first['head'], n=3)['ok'])
        self.assertEqual(sum(x[0] == 'merged' for x in self.hub.log), 1)

    def test_somebody_is_faster_than_the_merge(self):
        """The main branch moves after Forge looked for the last time. What was never tested together does not land."""
        first, theirs, tip = self.publish(), [], self.hub.ref('main')

        def fault(method, path):
            if path == '/graphql' and not theirs:
                theirs.append(self.hub.commit('main', {'other.txt': 'x'}))
        self.hub.fault = fault
        refused = self.merge(first['head'], tip=tip)
        self.assertEqual((refused['ok'], refused['tip'], refused['why']), (False, theirs[0], 'The main branch moved.'))
        self.assertEqual(self.hub.ref('main'), theirs[0])
        self.assertFalse(self.hub.pulls[first['pull']]['merged'])
        done = self.merge(first['head'], n=1)
        self.assertEqual((done['ok'], done['on'], done['tip']), (True, theirs[0], self.hub.ref('main')))
        self.assertEqual(git(self.hub.repo, 'rev-parse', 'main^@').split(), [theirs[0], first['head']])
        self.assertEqual(git(self.hub.repo, 'ls-tree', '--name-only', 'main').split(), ['new.txt', 'other.txt', 'readme.md'])

    def test_a_lost_answer_and_somebody_who_goes_on_at_once(self):
        first, tip = self.publish(), self.hub.ref('main')

        def fault(method, path):
            if path == '/graphql':
                self.hub.fault = lambda method, path: self.hub.commit('main', {'other.txt': 'x'}) and setattr(self.hub, 'fault', lambda *a: None)
                return 'cut'
        self.hub.fault = fault
        done = self.merge(first['head'], tip=tip)
        self.assertEqual((done['ok'], done['on']), (True, tip))
        self.assertEqual(git(self.hub.repo, 'rev-parse', 'main^'), done['tip'])
        self.assertEqual([x[0] for x in self.hub.log].count('merged'), 1)
        self.assertEqual([f['tip'] for f in self.read('tip')], [self.hub.ref('main')])

    def test_a_main_branch_that_github_does_not_move(self):
        """Then GitHub merges, as it does where the branch is protected. Whatever it refuses, Forge does not stand still."""
        graph, n = self.hub.graph, 0
        for kind, most in (('FORBIDDEN', 30), ('UNPROCESSABLE', 200)):
            for work in (1, 2):
                n += 1
                first, before, at = self.publish(name=f'f{n}', work=n), self.hub.ref('main'), self.now
                self.hub.graph = lambda query, v: dict(data=None, errors=[dict(type=kind, message='A rule says no')]) if 'updateRefs' in query and v['input']['refUpdates'][0]['name'] == 'refs/heads/main' else graph(query, v)
                with self.assertLogs('forge', 'WARNING') as said:
                    done = self.merge(first['head'], work=n)
                self.assertEqual((done['ok'], done['on'], len(said.output)), (True, before, 1))
                self.assertIn('A rule says no', said.output[0])
                self.assertLess(self.now - at, most)
                self.assertEqual(git(self.hub.repo, 'rev-parse', 'main^@').split(), [before, first['head']])

    def test_a_merge_commit_that_github_does_not_take(self):
        """As for a login that may not write workflows."""
        first, before = self.publish(), self.hub.ref('main')
        self.hub.fault = lambda method, path: 'refused' if method == 'POST' and path.endswith('/git/commits') else None
        with self.assertLogs('forge', 'WARNING'):
            done = self.merge(first['head'])
        self.assertEqual((done['ok'], done['on']), (True, before))

    def test_the_branch_stays_until_github_shows_the_merge(self):
        self.hub.marks = False
        first = self.publish()
        self.p.want(self.now, dict(do='merge', key='m', work=1, head=first['head'], tip=self.hub.ref('main')))
        for _ in range(3):
            self.now = max(self.now + 1, self.p.step(self.now))
        self.assertTrue(self.hear('effect')[0]['ok'])
        self.assertEqual((self.read('pull'), self.hub.ref('forge/work-1')), ([], first['head']))
        self.hub.mark()
        self.finish()
        self.assertIsNone(self.hub.ref('forge/work-1'))

    def test_a_protected_main_branch_is_merged_by_github(self):
        self.hub.protected, first = True, self.publish()
        theirs = []

        def fault(method, path):
            if method == 'PUT' and not theirs:
                theirs.append(self.hub.commit('main', {'other.txt': 'x'}))
        self.hub.fault = fault
        tip = self.hub.ref('main')
        done = self.merge(first['head'], tip=tip)
        self.assertEqual((done['ok'], done['on']), (True, theirs[0]))        # it says so, and the engine tests that version
        self.assertNotEqual(done['on'], tip)

    def test_a_merge_that_does_not_fit(self):
        first = self.publish(files={'readme.md': 'mine'})
        self.hub.commit('main', {'readme.md': 'theirs'})
        self.assertIn('does not fit', self.merge(first['head'])['why'])

    def test_someone_else_on_the_branch(self):
        first = self.publish()
        theirs = self.hub.commit('forge/work-1', {'x': 'y'})
        self.assertEqual(self.read('strange'), [], 'it may be an old answer')
        self.now += 60
        [strange] = self.read('strange')
        self.assertEqual((strange['work'], strange['found']), (1, theirs))
        self.hub.fault = lambda *a: 'twice'
        self.assertEqual(self.read(), [], 'the same thing seen twice')
        self.hub.fault = lambda *a: None
        self.assertFalse(self.merge(first['head'])['ok'])
        self.assertFalse(self.publish(name='b', base=first['head'])['ok'])
        self.assertEqual(self.hub.ref('forge/work-1'), theirs)
        self.hub.commit('forge/work-9', {'x': 'y'})
        self.assertFalse(self.publish(work=9, name='c')['ok'])

    def test_a_person_merges_or_closes_it(self):
        first = self.publish()
        self.hub.merge(first['pull'])
        [fact] = self.read('pull')
        self.assertEqual((fact['state'], fact['head']), ('merged', first['head']))
        self.finish()
        self.assertIsNone(self.hub.ref('forge/work-1'))
        second = self.publish(work=2, name='b')
        self.hub.pulls[second['pull']]['state'] = 'closed'
        self.assertEqual([f['state'] for f in self.read('pull')], ['closed'])
        self.assertIsNotNone(self.hub.ref('forge/work-2'))

    def test_a_merged_branch_with_something_new_stays(self):
        first = self.publish()
        self.hub.merge(first['pull'])
        theirs = self.hub.commit('forge/work-1', {'x': 'y'})
        self.read()
        self.finish()
        self.assertEqual(self.hub.ref('forge/work-1'), theirs)

    def test_the_pull_request_of_dropped_work(self):
        drop = lambda work: self.p.want(self.now, dict(do='close', key=f'close:work:{work}', project='thing', work=work, text='Forge closes this pull request: nobody wants it. The branch stays.'))
        ours, theirs = self.publish(), self.publish(work=2, name='b')
        commit = self.hub.commit('forge/work-2', {'theirs.txt': 'x'})
        drop(1), drop(2), drop(3)                                   # nothing was ever published for the third
        self.assertEqual({f['key']: f['ok'] for f in self.finish() if f['kind'] == 'effect'}, {'close:work:1': True, 'close:work:2': False, 'close:work:3': True})
        self.assertEqual([self.hub.pulls[f['pull']]['state'] for f in (ours, theirs)], ['closed', 'open'])
        self.assertEqual([self.hub.ref(f'forge/work-{n}') for n in (1, 2)], [ours['head'], commit])
        self.assertEqual([(c['number'], c['body'].splitlines()[0]) for c in self.hub.comments.values()], [(ours['pull'], 'Forge closes this pull request: nobody wants it. The branch stays.')])

    def test_public_checks(self):
        head = self.publish()['head']
        self.assertEqual(self.read('checks'), [])
        self.hub.runs[head] = [dict(name='t', status='in_progress', conclusion=None)]
        self.assertEqual([f['state'] for f in self.read('checks')], ['running'])
        self.hub.runs[head] = [dict(name='t', status='completed', conclusion='failure'), dict(name='u', status='completed', conclusion='skipped')]
        self.assertEqual([(f['state'], f['failed']) for f in self.read('checks')], [('failed', ['t'])])
        self.assertEqual(self.read('checks'), [])

    def test_words(self):
        a = self.hub.issue('owner', 'Mine', labels=['ready'])
        [issue] = self.read('issue')
        self.p.want(self.now, dict(do='comment', key='c1', number=a, text='@owner <!-- forge:x --> done'))
        self.p.want(self.now, dict(do='issue', key='issue:1:x', project='thing', work=None, title='Log is full', urgent=True, rest=['a', 'b']))
        self.p.want(self.now, dict(do='close', key='close:1', number=a, version=issue['version'], project='thing', work=None))
        self.assertFalse(self.p.want(self.now, dict(do='comment', key='c1', number=a, text='again')))
        self.assertTrue(all(f['ok'] for f in self.finish() if 'ok' in f))
        self.assertEqual(self.hub.log, [('comment', a), ('issue', 'Log is full'), ('closed', a)])
        self.assertNotIn('@owner', self.hub.comments[1000]['body'])
        self.hub.state('owner', a, 'open')
        [again] = self.read('issue')
        self.now += 1
        self.hub.edit('owner', a, body='not quite')
        self.p.want(self.now, dict(do='close', key='close:2', number=a, version=again['version']))
        self.assertEqual([f['ok'] for f in self.finish() if f.get('key') == 'close:2'], [False])
        self.assertEqual(self.hub.issues[a]['state'], 'open')

    def test_plain_words(self):
        self.assertNotRegex(plain('Fixes #3, closes: a/b#4 and resolved https://x'), r'(?i)\b(fixes|closes|resolved)\b')
        self.assertEqual(plain('It fixes the login. See #3.'), 'It fixes the login. See #3.')

    def test_sync_answers_after_everything_that_was_missed(self):
        self.hub.issue('owner', 'Mine', labels=['ready'])
        self.p.want(self.now, dict(do='sync', key='sync:1:1', project='thing', work=None))
        facts = self.finish()
        self.assertEqual([f['kind'] for f in facts], ['tip', 'issue', 'effect'])
        self.assertEqual(facts[-1]['tip']['tip'], self.hub.ref('main'))

    def test_a_result_is_a_strangers_file(self):
        base = self.hub.ref('main')
        self.p.source.fetch('main')
        head, bundle = self.agent('a', {'x': 'y'})

        def why(raw=None, head=head, base=base):
            file = self.at / 'try'
            file.write_bytes(bundle.read_bytes() if raw is None else raw)
            with self.assertRaises(Bad) as caught:
                self.p.source.take(file, head, base, base)
            return str(caught.exception)
        raw = bundle.read_bytes()
        self.assertIn('not a Git bundle', why(b'hello'))
        self.assertIn('does not hold', why(head='1' * 40))
        self.assertIn('damaged', why(raw[:-30]))
        self.assertIn('damaged', why(raw[:-25] + b'x' + raw[-24:]))
        self.assertIn('damaged', why(raw.partition(b'\n\n')[0] + b'\n\n'))
        with self.assertRaises(Bad):
            self.p.source.take(self.at / 'nothing', head, base, base)
        self.assertIn('changes nothing', self.publish(name='b', files={'readme.md': 'hello\n'})['why'])
        self.assertIn('too large', self.publish(name='c', files={'big': 'x' * (5 * 1024**2)})['why'])
        bomb = self.publish(name='d', files={'big': b'\0' * (17 * 1024**2)})
        self.assertIn('too large', bomb['why'])
        self.assertIn('too large', why((self.at / 'd/out.bundle').read_bytes(), head=git(self.at / 'd', 'rev-parse', 'HEAD')))
        place = self.at / 'a'
        blob = git(place, 'rev-parse', 'HEAD:x')
        for name in ('.git', '..', '.GIT', 'a\\b', 'a\nb'):
            tree = git(place, 'mktree', '-z', data=f'100644 blob {blob}\t{name}\0'.encode())
            odd = git(place, 'commit-tree', tree, '-p', base, '-m', 'x')
            git(place, 'update-ref', 'refs/forge/kept/head', odd)
            git(place, 'bundle', 'create', '-q', 'odd', 'refs/forge/kept/head', '^' + base)
            self.assertRegex(why((place / 'odd').read_bytes(), head=odd), 'damaged|not allowed')
        self.assertEqual(self.hub.log, [])

    def test_the_same_commit_is_built_again(self):
        done = self.publish()
        ask = dict(do='again', project='thing', work=1, head=done['head'])
        self.p.want(self.now, {**ask, 'key': 'again:1'})
        self.assertEqual([(f['kind'], f['ok']) for f in self.finish()], [('effect', True)])
        self.assertEqual([x[0] for x in self.hub.log if x[0] in ('closed', 'open')], ['closed', 'open'])
        self.assertEqual(self.read('pull'), [])                     # nobody hears that it was closed for a moment
        self.p.want(self.now, {**ask, 'key': 'again:2', 'head': self.base()})
        self.assertIn('not the commit', self.finish()[0]['why'])
        self.hub.pulls[done['pull']]['state'] = 'closed'             # a person closed it: it stays closed
        self.p.want(self.now, {**ask, 'key': 'again:3'})
        self.assertIn('was closed', self.finish()[0]['why'])
        self.assertEqual(self.hub.pulls[done['pull']]['state'], 'closed')

    def test_the_job_for_a_builder_on_the_mac_is_started_again(self):
        """Its pull request has to be the empty one from the one branch, so that nothing of anybody is ever opened or closed instead."""
        done = self.publish()
        git(self.hub.repo, 'update-ref', 'refs/heads/forge/workshop', self.base())
        shop = self.hub.post_pull(dict(head='forge/workshop', title='Workshop', body=''))['number']
        self.hub.log.clear()
        for n, state in enumerate(('open', 'closed')):
            self.hub.pulls[shop]['state'] = state
            self.p.want(self.now, dict(do='workshop', key=f'workshop:{n}', pull=shop))
            self.assertTrue(self.finish()[0]['ok'])
            self.assertEqual(self.hub.pulls[shop]['state'], 'open')
        self.assertEqual([x[0] for x in self.hub.log if x[0] in ('closed', 'open')], ['closed', 'open', 'open'])
        self.hub.pulls[shop]['from'] = 'stranger/thing'
        self.p.want(self.now, dict(do='workshop', key='workshop:fork', pull=shop))
        self.assertIn('not the empty one', self.finish()[0]['why'])
        self.hub.pulls[shop].pop('from')
        self.hub.commit('forge/workshop', {'x': 'y'})
        for key, pull in (('workshop:full', shop), ('workshop:other', done['pull'])):
            self.p.want(self.now, dict(do='workshop', key=key, pull=pull))
            self.assertIn('not the empty one', self.finish()[0]['why'])

    def base(self):
        return self.hub.ref('main')

    def test_commits_for_an_agent(self):
        base, tip = self.hub.ref('main'), self.hub.commit('main', {'a': 'b'})
        file, place = self.at / 'source.bundle', self.at / 'inside'
        self.p.give(file, base=base, tip=tip)
        git(self.at, 'init', '-q', str(place))
        git(place, 'fetch', '-q', str(file), 'refs/forge/in/*:refs/forge/in/*')
        self.assertEqual(git(place, 'rev-parse', 'refs/forge/in/base', 'refs/forge/in/tip').split(), [base, tip])


class OnceTest(Case):
    """A day's work, with something going wrong. In the end everything is there, once."""

    def setUp(self):
        super().setUp()
        self.like, self.base = self.hub.repo, self.hub.ref('main')
        self.head, self.bundle = self.agent('a', {'new.txt': 'a', 'raw.bin': b'\0'})

    def begin(self, name):
        self.p.close(); self.hub.close(); self.open = []
        self.world(name, self.like)
        self.issue = self.hub.issue('owner', 'Mine', labels=['ready'])
        self.read()
        self.answers = {}

    def wants(self):
        yield dict(do='publish', key='p', work=1, title='Add', text='words', issues=[self.issue], bundle=self.bundle, head=self.head, base=self.base)
        yield dict(do='again', key='g', work=1, head=self.answers['p']['head'])
        yield dict(do='merge', key='m', work=1, head=self.answers['p']['head'], tip=self.base)
        yield dict(do='issue', key='i', title='Found', urgent=False, rest=[])
        yield dict(do='comment', key='c', number=self.issue, text='done')
        yield dict(do='close', key='x', number=self.issue, version=self.p.store.value('SELECT version FROM issue WHERE number = ?', self.issue))

    def day(self, trouble=lambda: None):
        """Asks again and again, as the engine does, until each has its answer."""
        wants, ask = self.wants(), None
        for _ in range(3000):
            try:
                if ask is None or ask['key'] in self.answers:
                    ask = next(wants, None)
                    if ask is None:
                        while self.p.step(self.now) is not None:
                            self.now += 20
                        return self.check()
                trouble()
                self.p.want(self.now, ask)
                again = self.p.step(self.now)
                self.assertNotIn('understood', self.p.store.get('away_why', ''))
                for id, fact in self.p.facts():
                    if 'key' in fact:
                        self.assertEqual(self.answers.setdefault(fact['key'], fact), fact)
                    self.p.taken(id)
                self.now = max(self.now + 1, min(again or 0, self.now + 30))
            except Crash:
                self.start()
        self.fail('it never ends')

    def check(self):
        self.assertEqual([k for k, f in self.answers.items() if not f['ok']], [], self.answers)
        self.assertEqual(sorted(x[0] for x in self.hub.log), ['closed', 'closed', 'comment', 'delete', 'issue', 'merged', 'open', 'pull', 'push'], self.hub.log)
        self.assertEqual(git(self.hub.repo, 'show', 'main:new.txt'), 'a')
        self.assertEqual(self.answers['m']['tip'], self.hub.ref('main'))

    def test_the_program_dies_before_every_single_write(self):
        at = 0
        while True:
            self.begin(f'w{at}')
            left = [at]

            def die():
                left[0] -= 1
                if left[0] == -1:
                    raise Crash
            self.p.store.before_write = die
            self.day()
            if left[0] >= 0:
                break
            at += 1
        self.assertGreater(at, 40)

    def broken(self, at, kind):
        """A day on which request number `at` goes wrong -> the methods of all requests"""
        self.begin(f'{kind}{at}'.replace(' ', '-'))
        methods, real = [], Wire.once

        def once(wire, method, path, data, token):
            methods.append('LOOK' if method == 'GET' or data and 'query(' in data.get('query', '') else 'WRITE')
            mine = len(methods) == at + 1
            if mine and kind == 'die before':
                raise Crash
            if mine and not kind.startswith('die'):
                self.hub.fault = lambda *a: kind
            try:
                answer = real(wire, method, path, data, token)
            finally:
                self.hub.fault = lambda *a: None
            if mine and kind == 'die after':
                raise Crash
            return answer
        Wire.once = once
        try:
            with self.subTest(at=at, kind=kind):
                self.day()
        finally:
            Wire.once = real
        return methods

    def test_every_single_request_goes_wrong(self):
        """What writes, in every way. What only looks, in one way each, unless FORGE_FULL is set."""
        kinds = ['before', 'cut', 'half', 'limit', 'die before', 'die after']
        plan = self.broken(-1, 'nothing')
        self.assertGreater(plan.count('WRITE'), 7)
        for at, method in enumerate(plan):
            for kind in kinds if method == 'WRITE' or os.environ.get('FORGE_FULL') else [kinds[at % len(kinds)]]:
                self.broken(at, kind)

    def test_random_days(self):
        for seed in range(60 if os.environ.get('FORGE_FULL') else 6):
            with self.subTest(seed=seed):
                chance = random.Random(seed)
                self.begin(f'r{seed}')
                self.hub.fault = lambda method, path: chance.choice(['before', 'cut', 'half', 'limit', 'second limit', 'old', 'twice']) if chance.random() < .12 else None

                def trouble():
                    def die():
                        if chance.random() < .03:
                            raise Crash
                    self.p.store.before_write = die
                self.day(trouble)


if __name__ == '__main__':
    unittest.main()
