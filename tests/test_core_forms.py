from copy import deepcopy
import unittest

from forge.core import forms, templates
from forge.core.plain import technical
from forge.core.types import ANSWER_ACTIONS, Concern, Finding, Issue, Missing, Work

LOADED = {t.name: t for t in templates.load()}
OID = 'a' * 40
FINDING = {'file': 'app.py', 'line': None, 'problem': 'Wrong date'}
WORDS = {'about': 'Signing in lasts longer.', 'details': 'See `session.py`.'}


def form(name, payload=None, **fields):
    return {'outcome': 'done', 'summary': 'Finished.', 'missing': [], 'why': None, LOADED[name].returns: payload, **fields}


def security(*yes, verdict='pass', findings=(), concern=None):
    return form('security', {'verdict': verdict, 'findings': list(findings), 'concern': concern,
                             'risks': {name: name in yes for name in forms.RISK_AREAS}})


def planned(**fields):
    return {'issues': [1], 'goal': 'Show the date', 'done_when': ['It is shown'], 'risk': 'low', 'needs': [], **fields}


class FormTests(unittest.TestCase):
    def refused(self, raw, name):
        with self.assertRaises(forms.FormError):
            forms.validate(raw, LOADED[name])

    def test_each_kind_returns_its_own_result(self):
        self.assertEqual(forms.validate(form('builder', {'commit': OID}), LOADED['builder']).commit, OID)
        result = forms.validate(form('reviewer', {'verdict': 'changes', 'findings': [FINDING]}), LOADED['reviewer'])
        self.assertEqual((result.verdict, result.findings), ('changes', (Finding('app.py', None, 'Wrong date'),)))
        self.assertEqual(forms.validate(form('planner', {'works': [planned()]}), LOADED['planner']).works, (planned(),))

    def test_schemas_stay_within_what_both_providers_enforce(self):
        def visit(node):
            self.assertLessEqual(set(node), {'type', 'properties', 'required', 'additionalProperties', 'items', 'anyOf', 'enum', 'description'})
            if node.get('type') == 'object':
                self.assertEqual((node['required'], node['additionalProperties']), (list(node['properties']), False))
            for child in [*node.get('properties', {}).values(), *node.get('anyOf', []), *([node['items']] if 'items' in node else [])]:
                visit(child)
        for template in LOADED.values():
            self.assertEqual(forms.schema(template)['type'], 'object')
            visit(forms.schema(template))

    def test_blocked_must_say_what_is_missing_and_only_blocked_may(self):
        lacks = [{'kind': 'tool', 'name': 'sqlite>=3.51.3', 'why': 'The tests need it.'}]
        result = forms.validate(form('reviewer', outcome='blocked', missing=lacks), LOADED['reviewer'])
        self.assertEqual(result.missing, (Missing(**lacks[0]),))
        self.refused(form('reviewer', outcome='blocked'), 'reviewer')
        self.refused(form('reviewer', outcome='blocked', missing=[{**lacks[0], 'name': ' '}]), 'reviewer')
        self.refused(form('reviewer', outcome='blocked', missing=[{**lacks[0], 'kind': 'mood'}]), 'reviewer')
        self.refused(form('reviewer', {'verdict': 'pass', 'findings': []}, missing=lacks), 'reviewer')
        self.refused(form('reviewer', {'verdict': 'pass', 'findings': []}, outcome='blocked', missing=lacks), 'reviewer')

    def test_failed_must_say_why(self):
        self.assertEqual(forms.validate(form('builder', outcome='failed', why='No way in.'), LOADED['builder']).why, 'No way in.')
        self.refused(form('builder', outcome='failed'), 'builder')
        self.refused(form('builder', {'commit': OID}, why='But it failed'), 'builder')

    def test_a_verdict_and_its_findings_must_agree(self):
        self.refused(form('reviewer', {'verdict': 'changes', 'findings': []}), 'reviewer')
        self.refused(form('reviewer', {'verdict': 'pass', 'findings': [FINDING]}), 'reviewer')
        self.refused(form('reviewer', {'verdict': 'changes', 'findings': [{**FINDING, 'problem': ''}]}), 'reviewer')
        self.refused(form('reviewer', {'verdict': 'ask', 'findings': []}), 'reviewer')
        self.refused(form('reviewer'), 'reviewer')

    def test_anything_outside_the_form_is_refused(self):
        good = form('builder', {'commit': OID})
        for raw in (None, [], 'done', {**good, 'merge': True}, {**good, 'outcome': 'pass'}, {**good, 'summary': ' '},
                    {key: value for key, value in good.items() if key != 'missing'}, form('builder', {'commit': 'HEAD'}),
                    form('builder', {'commit': OID}, summary='x' * forms.MAX_BYTES), form('builder')):
            with self.subTest(raw=str(raw)[:80]):
                self.refused(raw, 'builder')

    def test_an_issue_is_planned_once_and_no_part_is_empty(self):
        for works in ([planned(), planned()], [planned(issues=[])], [planned(done_when=[])], [planned(goal='')],
                      [planned(issues=[0])], [planned(risk='extreme')],
                      [planned(needs=['sqlite>=' + '9' * 5000])], [planned(needs=['any database'])]):
            with self.subTest(works=works):
                self.refused(form('planner', {'works': works}), 'planner')


class SecurityTests(unittest.TestCase):
    def concern(self, raw):
        return forms.validate(raw, LOADED['security']).concern

    def test_every_named_risk_asks_a_person_even_when_the_worker_does_not(self):
        self.assertEqual(set(forms.RISK_AREAS), {'access', 'sensitive_data', 'new_destination', 'network', 'dependencies',
                                                 'permissions', 'deletion'})
        self.assertIsNone(self.concern(security()))
        self.assertEqual(set(forms.RISK_QUESTIONS), set(forms.RISK_AREAS))
        for name, question in forms.RISK_QUESTIONS.items():
            with self.subTest(name=name):
                concern = self.concern(security(name))
                self.assertEqual(concern.areas, (name,))
                self.assertIn(concern.about, question)
                self.assertTrue(question.startswith('This change ') and question.endswith(' Allow it?') and len(question) <= 160)
                self.assertIsNone(technical(question))
        both = self.concern(security('access', 'deletion', concern=WORDS))
        self.assertEqual(both.areas, ('access', 'deletion'))
        self.assertIn('saved data is deleted', both.details)

    def test_the_workers_words_explain_when_a_person_can_read_them(self):
        concern = self.concern(security('access', concern=WORDS))
        self.assertEqual(concern.about, WORDS['about'])
        self.assertEqual(self.concern(security(concern=WORDS)), Concern(**WORDS))
        for about in ('x' * 201, 'Is `a` fine?', 'See src/LICENSE', 'See #12', 'From commit ' + 'abcdef' * 6 + 'abcd', ' '):
            with self.subTest(about=about):
                concern = self.concern(security('access', concern={**WORDS, 'about': about}))
                self.assertEqual(concern.about, 'This change lets more people see or do something.')
                self.assertIn(about.strip(), concern.details)

    def test_a_worker_cannot_supply_an_answer_or_skip_a_risk(self):
        for extra in ({'do': 'accept_risk'}, {'answers': [{'id': 'yes', 'do': ANSWER_ACTIONS[3]}]}, {'kind': 'risk'},
                      {'question': 'Should we prevent this access?'}):
            with self.subTest(extra=extra), self.assertRaises(forms.FormError):
                self.concern(security('access', concern={**WORDS, **extra}))
        for change in (lambda risks: risks.pop('access'), lambda risks: risks.update(access='no'), lambda risks: risks.update(other=False)):
            raw = deepcopy(security())
            change(raw['security']['risks'])
            with self.assertRaises(forms.FormError):
                self.concern(raw)

    def test_a_concern_never_turns_changes_into_a_pass(self):
        result = forms.validate(security('access', verdict='changes', findings=[FINDING], concern=WORDS), LOADED['security'])
        self.assertEqual(result.verdict, 'changes')


class DifferenceTests(unittest.TestCase):
    work = Work('w1', 7, 'example/project', 'Dates', ('Shown',), 'low', (), 'waiting',
                (Issue(3, 'Show the date', 'Old', 'h1', 'h2', None, 'Show the day', 'New'), Issue(4, 'Same text', 'Old', 'h', 'h')), 's1', 'main')

    def check(self, text):
        return forms.validate(form('planner', {'difference': text}), LOADED['planner'], self.work).difference

    def test_one_plain_sentence_that_names_the_changed_request(self):
        for text in ('Show the date now also asks for the time.', 'The request "show the day" drops the year, e.g.the 2.0 one.'):
            self.assertEqual(self.check(text), text)
        for text in ('', 'It now also asks for the time.', 'Same text now asks for the time.', 'Show the date adds the time',
                     'Show the date adds the time. It also adds a clock.', 'Show the date adds the time?', 'Show the date edits src/LICENSE.',
                     'Show the date' + ' and more' * 13 + '.', 'Show the date\nadds the time.'):
            with self.subTest(text=text), self.assertRaises(forms.FormError):
                self.check(text)

    def test_a_plan_and_a_difference_never_stand_in_for_each_other(self):
        for raw, work in ((form('planner', {'works': [planned()]}), self.work), (form('planner', {'difference': 'Show the date changed.'}), None)):
            with self.assertRaises(forms.FormError):
                forms.validate(raw, LOADED['planner'], work)


class PlainTests(unittest.TestCase):
    def test_technical_text_is_named(self):
        for text, found in (('See src/LICENSE', 'a path'), ('Edits session.py', 'a path'), ('From ' + 'abcdef' * 6 + 'abcd', 'a commit id'),
                            ('From 1a2b3c4', 'a commit id'), ('See issue 12', 'an issue number'), ('Use `x`', 'code marks'),
                            ('People stay signed in for 30 days.', None), ('The facade is defaced.', None)):
            self.assertEqual(technical(text), found, text)


if __name__ == '__main__':
    unittest.main()
