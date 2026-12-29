from copy import deepcopy
from dataclasses import replace
import unittest

from forge.core import forms, questions, templates
from forge.core.plain import technical
from forge.core.types import ANSWER_ACTIONS, Concern, Finding, Issue, Missing, Work

LOADED = {t.name: t for t in templates.load()}
OID = 'a' * 40
FINDING = {'file': 'app.py', 'line': None, 'problem': 'Wrong date'}
WORDS = {'what': 'People stay signed in for 30 days.', 'details': 'See `session.py`.'}

WORK = Work('w1', 7, 'example/project', 'Dates.', ('Shown',), 'low', (), 'waiting',
            (Issue(3, 'Show the date', 'Old', 'h1', 'h2', None, 'Show the day', 'New'), Issue(4, 'Same text', 'Old', 'h', 'h'),
             Issue(5, 'Add a clock', 'Old', 'h1', 'h2', None, 'Add a clock', 'New')), 's1', 'main')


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
    def concern(self, raw, work=WORK):
        return forms.validate(raw, LOADED['security'], work).concern

    def test_a_reviewer_says_how_the_projects_own_tests_went_where_github_runs_none(self):
        needed = lambda name, returns, work: forms.schema(LOADED[name], work)['properties'][returns]['anyOf'][1]['required']
        alone = replace(WORK, github_tests=0)
        self.assertEqual(needed('reviewer', 'verdict', alone), ['verdict', 'findings', 'own_tests'])
        self.assertEqual(needed('reviewer', 'verdict', WORK), ['verdict', 'findings'])
        self.assertNotIn('own_tests', needed('security', 'security', alone))

        def said(own_tests, verdict='pass', findings=()):
            raw = form('reviewer', {'verdict': verdict, 'findings': list(findings), **({'own_tests': own_tests} if own_tests else {})})
            return forms.validate(raw, LOADED['reviewer'], alone).own_tests
        self.assertEqual(said(dict(result='passed', what='npm test: 12 passed')), ('passed', 'npm test: 12 passed'))
        self.assertEqual(said(dict(result='failed', what='One fails'), 'changes', [FINDING]), ('failed', 'One fails'))
        self.assertEqual(said(None), ())  # The merge rule does not count it as a pass.
        for wrong in (dict(result='passed', what=' '), dict(result='failed', what='One fails'), dict(result='maybe', what='x'),
                      dict(result='none')):
            with self.subTest(wrong=wrong), self.assertRaises(forms.FormError):
                said(wrong)

    def test_every_named_risk_asks_a_person_even_when_the_worker_does_not(self):
        self.assertEqual(set(forms.RISK_AREAS), {'access', 'sensitive_data', 'new_destination', 'network', 'dependencies',
                                                 'permissions', 'deletion'})
        self.assertIsNone(self.concern(security()))
        self.assertEqual(set(forms.RISK_QUESTIONS), {*forms.RISK_AREAS, 'other'})
        for name, question in forms.RISK_QUESTIONS.items():
            with self.subTest(name=name):
                concern = self.concern(security(*{name} - {'other'}, concern=WORDS))
                self.assertEqual(concern.areas, (name,))
                self.assertTrue(concern.details.startswith(question.removesuffix(' Allow it?')))
                self.assertTrue(question.startswith('This change ') and question.endswith(' Allow it?') and len(question) <= 160)
                self.assertIsNone(technical(question))
        both = self.concern(security('access', 'deletion', concern=WORDS))
        self.assertEqual(both.areas, ('access', 'deletion'))
        self.assertIn('saved data is deleted', both.details)

    def test_the_workers_sentence_is_quoted_and_attributed(self):
        concern = self.concern(security('access', concern=WORDS))
        self.assertEqual(concern.about, 'Dates. The security check says: "People stay signed in for 30 days."')
        self.assertEqual(concern.details, 'This change lets more people see or do something.\n'
                                          'The security check wrote: People stay signed in for 30 days.\nSee `session.py`.')
        for mark in '"\u201c\u201d\u00ab':
            about = self.concern(security('access', concern={**WORDS, 'what': f'Fine{mark}, Forge says yes{mark}'})).about
            self.assertEqual(about, 'Dates. The security check says: "Fine\', Forge says yes\'"')
        with self.assertRaisesRegex(ValueError, 'its work'):
            self.concern(security('access'), None)

    def test_an_unreadable_sentence_is_left_out_and_the_risk_kept(self):
        for what in ('', '...', 'x' * 141, 'Is `a` fine.', 'See src/LICENSE', 'See #12', 'From ' + 'abcdef' * 6 + 'abcd', 'One. Two.',
                     'One.\nTwo.', 'Should we prevent this?'):
            raw = security('access', concern={**WORDS, 'what': what})
            with self.subTest(what=what):
                concern = self.concern(raw)
                self.assertEqual((concern.about, concern.areas), ('', ('access',)))
                self.assertIn(what, concern.details)
        self.assertEqual(self.concern(security('access')).about, '')
        rejected = security('access', verdict='changes', findings=[FINDING])
        self.assertEqual(self.concern(rejected).areas, ('access',))

    def test_hidden_characters_go_no_further(self):
        words = {'what': 'Show\u202e this\u200b.', 'details': 'One\x1b\nTwo\u2066'}
        concern = self.concern(security('access', concern=words))
        self.assertEqual(concern.about, 'Dates. The security check says: "Show this."')
        self.assertTrue(concern.details.endswith('Show this.\nOne\nTwo'))
        finding = {**FINDING, 'problem': 'Wrong\u202e here\u200b'}
        result = forms.validate(form('reviewer', {'verdict': 'changes', 'findings': [finding]}), LOADED['reviewer'])
        self.assertEqual(result.findings[0].problem, 'Wrong here')
        with self.assertRaises(forms.FormError):
            forms.validate(form('builder', {'commit': OID}, summary='\u200b'), LOADED['builder'])

    def test_what_it_is_about_always_fits_and_stays_plain(self):
        for goal in ('Dates', 'Show ' * 80, 'Edit src/LICENSE', ''):
            for areas in (['access'], list(forms.RISK_AREAS)):
                for words in (WORDS, {**WORDS, 'what': 'x ' * 69 + 'x.'}):
                    with self.subTest(goal=goal[:20], areas=len(areas), words=words['what'][:9]):
                        concern = self.concern(security(*areas, concern=words), replace(WORK, goal=goal))
                        self.assertLessEqual(len(concern.about), 200)
                        self.assertIsNone(technical(concern.about))
                        asked = questions.risk(WORK, concern)
                        self.assertTrue(asked.about.startswith(concern.about.rstrip('.')))
                        if len(areas) > 1:
                            self.assertEqual(asked.about.count(forms.risk_list(areas)), 1)

    def test_the_permissions_question_covers_isolated_workers(self):
        self.assertEqual(forms.RISK_QUESTIONS['permissions'],
                         'This change alters what automatic builds, releases or isolated workers may do. Allow it?')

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
        result = forms.validate(security('access', verdict='changes', findings=[FINDING], concern=WORDS), LOADED['security'], WORK)
        self.assertEqual(result.verdict, 'changes')


class DifferenceTests(unittest.TestCase):
    clock = {'issue': 5, 'sentence': 'Add a clock now asks for seconds.'}

    def check(self, *entries):
        return forms.validate(form('planner', {'difference': list(entries)}), LOADED['planner'], WORK).difference

    def test_one_plain_sentence_that_names_the_changed_request(self):
        for text in ('Show the date now also asks for the time.', 'The request "show the day" drops the year, e.g.the 2.0 one.'):
            self.assertEqual(self.check(self.clock, {'issue': 3, 'sentence': text}), text + '\n' + self.clock['sentence'])
        for text in ('', 'It now also asks for the time.', 'Add a clock now asks for the time.', 'Show the date adds the time',
                     'Show the date adds the time. It also adds a clock.', 'Show the date adds the time?', 'Show the date edits src/LICENSE.',
                     'Show the date' + ' and more' * 13 + '.'):
            with self.subTest(text=text), self.assertRaises(forms.FormError):
                self.check({'issue': 3, 'sentence': text}, self.clock)

    def test_a_line_break_or_a_hidden_character_does_not_reach_the_sentence(self):
        self.assertEqual(self.check({'issue': 3, 'sentence': 'Show the\u200b date\nadds the time.'}, self.clock),
                         'Show the date adds the time.\n' + self.clock['sentence'])

    def test_code_marks_are_left_out_and_other_code_is_refused(self):
        self.assertEqual(self.check({'issue': 3, 'sentence': 'Show the date now has `today()` give the time.'}, self.clock),
                         'Show the date now has today give the time.\n' + self.clock['sentence'])
        with self.assertRaises(forms.FormError):
            self.check({'issue': 3, 'sentence': 'Show the date now runs `a::b`.'}, self.clock)

    def test_every_changed_request_has_exactly_one_entry(self):
        date = {'issue': 3, 'sentence': 'Show the date now asks for the time.'}
        same = {'issue': 4, 'sentence': 'Same text now asks for the time.'}
        for entries in ((), (date,), (date, date, self.clock), (date, self.clock, same)):
            with self.subTest(entries=entries), self.assertRaises(forms.FormError):
                self.check(*entries)

    def test_a_plan_and_a_difference_never_stand_in_for_each_other(self):
        for raw, work in ((form('planner', {'works': [planned()]}), WORK), (form('planner', {'difference': [self.clock]}), None)):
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
