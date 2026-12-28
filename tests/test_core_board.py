import json
from dataclasses import replace
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from forge.core.board import board
from forge.core.types import Answer, Approval, Check, Issue, Question, Run, Snapshot, Work
from tests.test_dashboard import dashboard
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

    def test_reads_the_injected_snapshot(self):
        with patch.object(dashboard, 'BOARD_SNAPSHOT', return_value=Snapshot(7, (work(),))) as snapshot:
            result = json.loads(self.get('/api/board')._send.call_args.args[0])
        snapshot.assert_called_once_with(dashboard.WD)
        self.assertEqual((result['ok'], result['version'], result['works'][0]['id']), (True, 7, 'w1'))

    def test_without_a_store_there_is_no_board_and_never_sample_data(self):
        for handler in (self.get('/api/board'), self.post(self.ANSWER)):
            result = json.loads(handler._send.call_args.args[0])
            self.assertFalse(result['ok'])
            self.assertNotIn('works', result)

    def test_answers_the_exact_question_as_the_signed_in_person(self):
        with patch.object(dashboard, 'BOARD_ANSWER') as answer:
            handler = self.post(self.ANSWER)
        answer.assert_called_once_with(dashboard.WD, 'w1', ask_id='q1', answer_id='new', person='github:7')
        self.assertTrue(json.loads(handler._send.call_args.args[0])['ok'])

    def test_a_stale_question_is_refused_in_plain_words(self):
        stale = RuntimeError('question_stale'); stale.code = 'question_stale'
        for error in (ValueError('question_stale'), stale):
            with patch.object(dashboard, 'BOARD_ANSWER', side_effect=error):
                handler = self.post(self.ANSWER)
            self.assertEqual(handler._send.call_args.kwargs['status'], 409)
            self.assertNotIn('question_stale', handler._send.call_args.args[0])
        with patch.object(dashboard, 'BOARD_ANSWER', side_effect=RuntimeError('disk')):
            handler = self.post(self.ANSWER)
        self.assertFalse(json.loads(handler._send.call_args.args[0])['ok'])
        self.assertNotIn('changed', handler._send.call_args.args[0])

    def test_answers_are_guarded_like_every_other_action(self):
        with patch.object(dashboard, 'BOARD_ANSWER') as answer:
            for headers in ({'Origin': 'http://attacker.example'}, {'X-Forge-Action': 'bad'}, {'Sec-Fetch-Site': 'cross-site'},
                            {'Host': 'attacker.example:8787'}):
                self.post(self.ANSWER, **headers).send_error.assert_called_once_with(403)
            for path in ('/api/works//answer', '/api/works/a/b/answer', '/api/works/w1/answer/x', '/api/works/w1'):
                self.post(self.ANSWER, path=path).send_error.assert_called_once_with(404)
            for body in ({}, {'ask_id': 'q1'}, {**self.ANSWER, 'do': 'drop'}, {'ask_id': 1, 'answer_id': 'new'}, []):
                self.assertFalse(json.loads(self.post(body)._send.call_args.args[0])['ok'])
            with patch('forge.operator_auth.OperatorAuth') as auth, \
                    patch.object(dashboard, 'BOARD_SNAPSHOT', return_value=Snapshot(1, ())) as snapshot:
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
