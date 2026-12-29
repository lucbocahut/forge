import json
import threading
from dataclasses import replace
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import forge.client_connections  # noqa: F401  Before a test puts something in place of OperatorAuth.
from forge.core import work as operations
from forge.core.board import board
from forge.core.store import create
from forge.core.types import Answer, Approval, Check, Issue, Question, Run, Snapshot, Work
from tests.test_dashboard import dashboard, save_session
from tests.test_settings_http import SettingsHTTPTests

FIXTURE = Path(__file__).parents[1] / 'ui/tests/e2e/fixtures/default/board.json'


def issue(number, title='A title', **changes):
    return Issue(**{'number': number, 'title': title, 'body': '', 'text_hash': 'a', 'latest_hash': 'a', **changes})


def work(**changes):
    return Work(**{'id': 'w1', 'repository_id': 1, 'repository': 'example/shop', 'goal': 'A goal', 'done_when': (),
                   'risk': 'low', 'needs': (), 'state': 'planned', 'issues': (issue(1),), 'scope_hash': 's',
                   'base_branch': 'main', **changes})


def run(template, ordinal=1, **changes):
    return Run(**{'id': template + str(ordinal), 'work_id': 'w1', 'ordinal': ordinal, 'template': template,
                  'template_hash': 't', 'provider': 'p', 'model': None, 'input_oid': 'c', 'base_oid': 'b',
                  'scope_hash': 's', 'fence': 'f', 'state': 'running', 'started_at': 10, 'minutes_reserved': 20, **changes})


def check(name, verdict='pass', **changes):
    return Check(**{'work_id': 'w1', 'name': name, 'commit_oid': 'c', 'base_oid': 'b', 'scope_hash': 's',
                    'verdict': verdict, 'at': 1, **changes})


def shown(item, runs=(), checks=()):
    return board(Snapshot(7, (item,), tuple(runs), tuple(checks)))['works'][0]


APPROVED = Approval('someone', 'ready', 's', 1)
QUESTION = Question(kind='want', about='Stock warnings.', question='“Pause warnings at night” now also covers weekends. Build it that way?', answers=(
    Answer('new', 'Yes, build the new version', 'It is built again.', 'use_new_text'),
    Answer('old', 'No, keep what I approved', 'Work goes on.', 'keep_text', value='private')),
    if_silent='Only this waits.', details='The text', id='q1', scope_hash='private-scope', commit_oid='private-commit',
    issue_texts=((1, 'private-title', '', ''),))


class PaperTest(unittest.TestCase):
    """The four things that really happened, drawn from Work, Run and Check alone."""

    def test_a_group_that_changed_says_what_to_do(self):
        self.assertEqual((shown(work(why='The group changed.'))['why'], shown(work())['why']), ('The group changed.', None))

    def test_the_first_test_issue_shows_that_setup_approved_it(self):
        self.assertIsNone(shown(work())['approved'])
        self.assertEqual(shown(work(approval=replace(APPROVED, source='setup')))['approved'], 'setup')
        self.assertIsNone(shown(work(approval=replace(APPROVED, scope_hash='older')))['approved'])
        done = shown(work(state='finished', outcome='merged', pull_number=2))
        self.assertEqual((done['state'], done['outcome'], done['pull_url']),
                         ('finished', 'merged', 'https://github.com/example/shop/pull/2'))

    def test_a_second_build_shows_its_ordinal_and_old_verdicts_do_not_follow_a_new_commit(self):
        ended = {'state': 'ended', 'ending': 'done', 'ended_at': 20}
        built = work(state='building', head_oid='c', base_oid='b')
        verdicts = (check('tests'), check('review', 'changes'))
        view = shown(built, (run('builder', 3), run('reviewer', 2, **ended), run('builder', 1, **ended)), verdicts)
        self.assertEqual(view['run'], {'template': 'builder', 'ordinal': 2, 'started_at': 10})
        self.assertEqual([(r['template'], r['ordinal'], r['ending']) for r in view['runs']],
                         [('builder', 2, None), ('reviewer', 1, 'done'), ('builder', 1, 'done')])
        self.assertEqual(view['checks'], {'tests': 'pass', 'review': 'changes', 'security': 'pending', 'mac': None})
        for change in ({'head_oid': 'c2'}, {'base_oid': 'b2'}, {'scope_hash': 's2'}):
            with self.subTest(change=change):
                self.assertEqual(shown(replace(built, state='checking', **change), (), verdicts)['checks'],
                                 {'tests': 'pending', 'review': 'pending', 'security': 'pending', 'mac': None})

    def test_an_accepted_risk_shows_as_passed(self):
        accepted = (check('security', 'pass'),)
        self.assertEqual(shown(work(state='checking', head_oid='c', base_oid='b'), (), accepted)['checks']['security'], 'pass')

    def test_a_missing_tool_stays_in_its_place_and_asks_nothing(self):
        view = shown(work(state='checking', problem='The reviewer lacks a tool.'))
        self.assertEqual((view['state'], view['problem'], view['ask'], view['run']),
                         ('checking', 'The reviewer lacks a tool.', None, None))

    def test_a_changed_issue_is_marked_and_the_question_hides_the_machine_fields(self):
        view = shown(work(state='waiting', ask=QUESTION, issues=(
            issue(41), issue(42, latest_hash='b', seen_hash='b'), issue(43, latest_hash='b'))))
        self.assertEqual([row['changed'] for row in view['issues']], [False, False, True])
        self.assertEqual(set(view['ask']), {'id', 'about', 'question', 'answers', 'if_silent', 'details'})
        self.assertEqual(view['ask']['answers'][0], {'id': 'new', 'label': 'Yes, build the new version', 'then': 'It is built again.'})
        self.assertNotIn('private', json.dumps(view))


class BoardTest(unittest.TestCase):
    def test_text_from_github_or_a_worker_shows_nothing_hidden(self):
        view = shown(work(goal='A\u202e goal\nhere\u200b', problem='It\x1b[31m waits\u2069', issues=(issue(41, title='T\u200bitle\u202e'),)))
        self.assertEqual((view['goal'], view['problem'], view['issues'][0]['title']), ('A goal here', 'It[31m waits', 'Title'))

    def test_the_interface_shows_it_as_text_only(self):
        for path in (FIXTURE.parents[4] / 'app').rglob('*.vue'):
            if not path.name.startswith('Help'):  # Forge's own help pages, cleaned on the server.
                self.assertNotRegex(path.read_text(), r'v-html|innerHTML', path.name)

    def test_the_needs_that_a_person_approves_are_shown(self):
        self.assertEqual((shown(work(needs=('mac',)))['needs'], shown(work())['needs']), (['mac'], []))

    def test_a_mac_check_appears_only_when_required(self):
        self.assertEqual(shown(work(required=('tests', 'review', 'security', 'mac')))['checks']['mac'], 'pending')

    def test_runs_and_checks_belong_to_their_own_work(self):
        view = shown(work(head_oid='c', base_oid='b'), (run('builder', work_id='w2'),), (check('tests', work_id='w2'),))
        self.assertEqual((view['run'], view['runs'], view['checks']['tests']), (None, [], 'pending'))

    def test_queue_order_and_newest_finished_first(self):
        works = (work(id='b', position=2), work(id='a', position=1),
                 work(id='old', state='finished', moved_at=1), work(id='new', state='finished', moved_at=2))
        order = [row['id'] for row in board(Snapshot(1, works))['works']]
        self.assertLess(order.index('a'), order.index('b'))
        self.assertLess(order.index('new'), order.index('old'))

    def test_the_sample_data_has_exactly_the_real_shape(self):
        real = shown(work(ask=QUESTION), (run('builder'),))
        for sample in json.loads(FIXTURE.read_text())['works']:
            with self.subTest(work=sample['id']):
                self.assertEqual(set(sample), set(real))
                self.assertEqual(set(sample['checks']), set(real['checks']))
                for key in ('issues', 'runs'):
                    for row in sample[key]:
                        self.assertEqual(set(row), set(real[key][0]))
                for key in ('run', 'ask'):
                    if sample[key]:
                        self.assertEqual(set(sample[key]), set(real[key]))
                self.assertEqual(sample['ask'] is not None, sample['state'] == 'waiting')


class BoardHTTPTest(unittest.TestCase):
    setUp = SettingsHTTPTests.setUp
    handler = SettingsHTTPTests.handler
    PATH = '/api/works/w1/answer'
    ANSWER = {'ask_id': 'q1', 'answer_id': 'new'}

    def get(self, path, **headers):
        handler = self.handler(path, **headers)
        handler.command = 'GET'
        handler.do_GET()
        return handler

    def post(self, body, path=PATH, **headers):
        handler = self.handler(path, body, **headers)
        handler.do_POST()
        return handler

    def select(self):
        """Select a real new store with one Work that waits for an answer -> its question id."""
        self.store = create(dashboard.WD)
        save_session(self.store)  # The switch brings the sessions along.
        with self.store.write() as db:
            db.execute("INSERT INTO repositories VALUES(1,'example/shop',1)")
            self.key = operations.propose(db, repository_id=1, issues=[(1, 'A title', 'Text')], goal='A goal', done_when=['It works'],
                                          risk='low', needs=[], base_branch='main', now=1)
            self.path = f'/api/works/{self.key}/answer'
            return self.ask(db)

    def ask(self, db):
        return operations.ask(db, self.key, replace(QUESTION, issue_texts=(), answers=(
            Answer('new', 'Yes', 'Work goes on.', 'resume'), Answer('drop', 'Drop this work', 'Nothing is built.', 'drop'))),
            version=operations.get(db, self.key).version, now=2)

    def result(self, handler):
        return json.loads(handler._send.call_args.args[0])

    def work(self):
        return self.result(self.get('/api/board'))['works'][0]

    def test_without_the_new_store_there_is_no_board_and_never_sample_data(self):
        for handler in (self.get('/api/board'), self.post(self.ANSWER)):
            self.assertEqual(handler._send.call_args.kwargs['status'], 503)
            self.assertFalse(self.result(handler)['ok'])
            self.assertNotIn('works', self.result(handler))

    def test_the_signed_in_operator_answers_the_exact_question_once(self):
        ask = self.select()
        self.assertEqual((self.work()['state'], self.work()['ask']['id']), ('waiting', ask))
        self.assertTrue(self.result(self.post({'ask_id': ask, 'answer_id': 'new'}, self.path))['ok'])
        self.assertEqual((self.work()['state'], self.work()['ask']), ('planned', None))
        with self.store.read_snapshot() as db:
            self.assertEqual(db.execute('SELECT why FROM moves ORDER BY rowid DESC').fetchone()[0], 'operator answered: Yes')

    def test_two_answers_at_the_same_moment_count_once(self):
        ask, gate, handlers = self.select(), threading.Barrier(2), []

        def tap(answer):
            handler = self.handler(self.path, {'ask_id': ask, 'answer_id': answer})
            handlers.append(handler)
            gate.wait()
            handler.do_POST()
        taps = [threading.Thread(target=tap, args=(answer,)) for answer in ('new', 'drop')]
        [tap.start() for tap in taps], [tap.join() for tap in taps]
        self.assertEqual(sorted(self.result(handler)['ok'] for handler in handlers), [False, True])
        refused = next(handler for handler in handlers if not self.result(handler)['ok'])
        self.assertEqual(refused._send.call_args.kwargs['status'], 409)
        with self.store.read_snapshot() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM moves WHERE why LIKE '%answered%'").fetchone()[0], 1)

    def test_a_replaced_question_an_unknown_answer_and_an_unknown_work_are_refused_plainly(self):
        old = self.select()
        with self.store.write() as db:
            new = self.ask(db)
        for path, ask, answer in ((self.path, old, 'new'), (self.path, new, 'other'), (self.PATH, new, 'new')):
            handler = self.post({'ask_id': ask, 'answer_id': answer}, path)
            self.assertEqual(handler._send.call_args.kwargs['status'], 409)
            self.assertEqual(self.result(handler)['reason'], 'This question changed or was already answered.')
        self.assertEqual(self.work()['ask']['id'], new)

    def test_an_operator_the_store_does_not_know_is_refused(self):
        ask = self.select()
        with self.store.write() as db:
            db.execute('UPDATE operator_identities SET enabled=0')
        handler = self.post({'ask_id': ask, 'answer_id': 'new'}, self.path)
        self.assertEqual((handler._send.call_args.kwargs['status'], self.result(handler)['reason']),
                         (403, 'This account may not answer for Forge.'))
        self.assertEqual(self.work()['ask']['id'], ask)

    def test_a_failed_save_says_to_try_again(self):
        with patch('forge.core.screens.give_answer', side_effect=OSError('disk')):
            handler = self.post(self.ANSWER)
        self.assertEqual((handler._send.call_args.kwargs['status'], self.result(handler)['reason']),
                         (503, 'Your answer was not saved. Try again.'))

    def test_runtime_reads_and_saves_the_new_store_once_it_is_selected(self):
        with patch('forge.factory.control.factory_view', side_effect=AssertionError('old store')), \
                patch('forge.factory.control.save_runtime', side_effect=AssertionError('old store')):
            self.select()
            with self.store.write() as db:
                db.execute("INSERT INTO runtime_controls(name,enabled,heartbeat_at,updated_at) VALUES('factory_active',1,55,1)")
                db.execute("INSERT INTO provider_cooldowns VALUES('a','codex','blocked_auth',9999999999,5,NULL)")
            first = self.result(self.get('/api/runtime'))
            self.assertEqual((first['active'], first['observation']['at'], first['coding_accounts']), (True, 55, []))
            pool = [{'id': 'codex', 'provider': 'codex', 'model': None, 'provider_environment': [], 'provider_auth_file_env': None}]
            change = {'config': {**first['runtime'], 'human_reviewers': ['octo'], 'provider_pool': pool}, 'revision': first['runtime_revision']}
            saved = self.result(self.post(change, '/api/runtime'))
            self.assertTrue(saved['ok'], saved)
            self.assertEqual(self.result(self.get('/api/runtime'))['runtime']['human_reviewers'], ['octo'])
            self.assertEqual([(row['name'], row['status'], row['since']) for row in saved['coding_accounts']], [('Codex', 'sign_in_expired', 5)])
            with self.store.write() as db:  # Its rest is over, and nothing worked since.
                db.execute("UPDATE provider_cooldowns SET retry_at=6,reason_code='provider_error'")
            self.assertEqual([(row['ready'], row['reason_code'], row['since'], row['until']) for row in self.result(self.get('/api/runtime'))['coding_accounts']],
                             [(False, 'provider_error', 5, None)])
            self.assertFalse(self.result(self.post(change, '/api/runtime'))['ok'])  # An outdated page.
        with self.store.read_snapshot() as db:
            details = json.loads(db.execute('SELECT details_json FROM operator_audit').fetchone()[0])
        self.assertEqual(details['actor'], 'github:7')

    def test_answers_are_guarded_like_every_other_action(self):
        with patch('forge.core.screens.give_answer') as answer:
            for headers in ({'Origin': 'http://attacker.example'}, {'X-Forge-Action': 'bad'}, {'Sec-Fetch-Site': 'cross-site'},
                            {'Host': 'attacker.example:8787'}):
                self.post(self.ANSWER, **headers).send_error.assert_called_once_with(403)
            for path in ('/api/works//answer', '/api/works/a/b/answer', '/api/works/w1/answer/x', '/api/works/w1'):
                self.post(self.ANSWER, path=path).send_error.assert_called_once_with(404)
            for body in ({}, {'ask_id': 'q1'}, {**self.ANSWER, 'do': 'drop'}, {'ask_id': 1, 'answer_id': 'new'}, []):
                self.assertFalse(json.loads(self.post(body)._send.call_args.args[0])['ok'])
            with patch('forge.operator_auth.OperatorAuth') as auth, \
                    patch('forge.core.screens.board_view') as snapshot:
                auth.return_value.config.return_value = None
                self.post(self.ANSWER).send_error.assert_called_once_with(401)
                self.get('/api/board').send_error.assert_called_once_with(401)
                snapshot.assert_not_called()
            answer.assert_not_called()

    def test_runtime_has_what_the_settings_need_and_no_board(self):
        view = {'active': True, 'runtime': {'enabled': True}, 'runtime_revision': 'r', 'coding_accounts': [], 'issues': [1],
                'jobs': [1], 'summary': {}}
        with patch('forge.factory.control.factory_view', return_value=view):
            handler = self.handler('/api/runtime'); handler.command = 'GET'
            handler._send = Mock(); handler.do_GET()
        result = json.loads(handler._send.call_args.args[0])
        self.assertEqual(result['runtime_revision'], 'r')
        self.assertFalse({'issues', 'jobs', 'summary'} & set(result))


if __name__ == '__main__':
    unittest.main()
