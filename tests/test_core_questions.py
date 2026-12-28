"""Only four kinds of question reach a person, always in words anyone can answer."""
import unittest
from dataclasses import replace
from types import SimpleNamespace

from forge.core import questions
from forge.core.forms import RISK_QUESTIONS, risk_list
from forge.core.plain import technical
from forge.core.types import Answer, Concern, Finding, Issue, Missing, Work


def work(**changes):
    values = dict(id='w', repository_id=1, repository='o/r', goal='Let people sign in with email',
                  done_when=(), risk='normal', needs=(), state='building', scope_hash='s', base_branch='main',
                  issues=(Issue(7, 'Email sign-in', 'old', 'a', 'b'),), minutes_used=241.5)
    return Work(**{**values, **changes})


RUN = SimpleNamespace(id='r1')


def concern(about, *areas):
    return Concern(about, 'auth/x.py', areas)


BUILDERS = {
    'unclear': lambda w, words: questions.unclear(w, RUN, Missing('answer', words, words)),
    'goal_not_reached': lambda w, words: questions.goal_not_reached(w, (Finding('a/b.py', 3, words),)),
    'issue_changed': lambda w, words: questions.issue_changed(
        replace(w, issues=(Issue(7, words, words, 'a', 'b', None, 'New', words + ' More.'),)), {}),
    'issues_changed': lambda w, words: questions.issue_changed(
        replace(w, issues=(Issue(7, words, words, 'a', 'b', None, words * 2, ''),) * 3), {}),
    'risk': lambda w, words: questions.risk(w, concern(words)),
    'more_minutes': lambda w, words: questions.more_minutes(w),
    'more_access': lambda w, words: questions.more_access(w, RUN, Missing('access', words, words), (words,)),
    'sign_in': lambda w, words: questions.sign_in(w, words),
}
TECHNICAL = ('Is 0a1b2c3d right?', 'Keep forge/core/x.py?', 'Use `sudo`?', 'Fix #31?', 'Is issue 31 done?',
             'Set max_age to 30?', 'Call run() again?', 'Edit store.py?', 'Pass --force?', 'Read ~/.env?',
             'word ' * 80 + '?', '', '   ', 'Two\nlines `of` it?')


class Builders(unittest.TestCase):
    def test_every_builder_passes_whatever_the_worker_wrote(self):
        for name, build in BUILDERS.items():
            for words in TECHNICAL + ('Should links expire after one day?',):
                for goal in ('Let people sign in with email', words):
                    with self.subTest(name, words=words, goal=goal):
                        asked = build(work(goal=goal), words)
                        self.assertIs(questions.validate(asked), asked)
                        shown = ' '.join((asked.about, asked.question, asked.if_silent))
                        self.assertFalse(technical(words) and words in shown)

    def test_good_words_are_used_and_bad_ones_are_kept_under_details(self):
        words = 'Should links expire after one day?'
        self.assertEqual(questions.unclear(work(), RUN, Missing('answer', 'expiry', words)).question,
                         f'A worker asks: "{words}"')
        asked = questions.unclear(work(), RUN, Missing('answer', 'Is `ttl` in auth/x.py 60?', 'why'))
        self.assertNotIn('ttl', asked.question)
        self.assertIn('auth/x.py', asked.details)

    def test_a_yes_to_a_risk_always_allows_it(self):
        about = 'Agents stay signed in for 30 days instead of one.'
        for area, sentence in RISK_QUESTIONS.items():
            asked = questions.risk(work(), concern(about, area))
            self.assertEqual((asked.about, asked.question), (about, sentence))
            self.assertEqual({a.label: a.do for a in asked.answers}['Yes, allow it'], 'accept_risk')
        for areas in (('access', 'network'), tuple(RISK_QUESTIONS)):
            asked = questions.risk(work(), concern(about, *areas))
            self.assertEqual(asked.question,
                             f'This change needs your yes for {len(areas)} things. Allow all of them?')
            self.assertEqual({a.label: a.do for a in asked.answers}['Yes, allow all of them'], 'accept_risk')
            self.assertEqual(asked.about, f'{about} {risk_list(areas)}')
            self.assertIn('auth/x.py', asked.details)
        self.assertIn('Allow it?', questions.risk(work(), Concern('')).question)

    def test_an_unreadable_risk_still_says_what_the_change_does(self):
        for words in ('Sends `x` to a/b.py', ''):
            for areas in (('access',), ('access', 'network'), ()):
                asked = questions.risk(work(), Concern(words, '', areas))
                self.assertTrue(asked.about.startswith(work().goal + '. '))
                self.assertGreater(len(asked.about), len(work().goal) + 20)
                self.assertTrue(asked.details.strip())
                self.assertIn(words, asked.details)
        self.assertIn('This change lets more people see or do something.',
                      questions.risk(work(), Concern('`x`', '', ('access',))).about)

    def test_what_only_forge_can_set_up_is_recognized(self):
        for words in ('Can you provision SQLite?', 'Could you set up the thing?', 'Who can provide it?', 'Enable it?',
                      'Is there a database?', 'Which server?', 'Start a container?', 'Where is the token?', 'Which key?'):
            self.assertTrue(questions.is_upkeep(work(), Missing('answer', words, ''), ()), words)
        for words in ('Which colour?', 'Should people sign in twice?', 'Is the keyboard enough?'):
            self.assertFalse(questions.is_upkeep(work(), Missing('answer', words, ''), ()), words)
        self.assertFalse(questions.is_upkeep(work(goal='A key for guests'), Missing('answer', 'Which key?', ''), ()))

    def test_a_changed_request_says_what_changed(self):
        issue = Issue(7, 'Pause warnings at night', 'Quiet from 22:00. Set `x`.', 'a', 'b', None,
                      'Pause warnings at night', 'Quiet from 20:00. Set `x`.')
        said = '"Pause warnings at night" now also covers weekends.'
        asked = questions.issue_changed(work(issues=(issue,)), {7: said})
        self.assertEqual(asked.question, said + ' Build it that way?')
        self.assertIn('Quiet from 22:00', asked.details)
        self.assertIn('Quiet from 20:00', asked.details)
        self.assertEqual(asked.issue_texts, ((7, issue.latest_title, issue.latest_body, 'b'),))
        self.assertEqual(asked.subject, 'issues:7=b')
        asked = questions.issue_changed(work(issues=(issue,)), {})
        self.assertEqual(asked.about, 'Before: "Quiet from 22:00." Now: "Quiet from 20:00."')
        self.assertEqual(asked.question, '"Pause warnings at night" changed after you approved it. Build the new version?')
        for sentence in ('', 'Now `x` is set.', 'No full stop', 'word ' * 30 + '.'):
            self.assertFalse(questions.explains(sentence))

    def test_a_new_order_technical_parts_and_more_changes_are_said(self):
        def about(old, new):
            issue = Issue(7, 'T', old, 'a', 'b', None, 'T', new)
            return questions.issue_changed(work(issues=(issue,)), {}).about
        self.assertEqual(about('One. Two.', 'Two. One.'), 'It has the same sentences, in another order.')
        self.assertEqual(about('Same. `a`.', 'Same. `b`.'), 'The new part is too technical to show here.')
        self.assertEqual(about('Same.', 'Same. Red. Blue. Green.'), 'Now: "Red." More sentences changed: 2.')

    def test_several_changed_requests_are_shown_in_full_or_asked_about_next(self):
        def edited(count, text='New.', title='Part'):
            return work(issues=tuple(Issue(n, f'{title} {n}', 'Old.', 'a', 'b', None, f'{title} {n}', text)
                                     for n in range(count)))
        said = {0: 'Part 0 covers weekends.', 1: 'Part 1 covers nights.'}
        asked = questions.issue_changed(edited(2), said)
        self.assertEqual(asked.question, '2 approved requests changed. Build them as they are now?')
        self.assertEqual(asked.about, 'Part 0 covers weekends. Part 1 covers nights.')
        asked = questions.issue_changed(edited(2), {0: said[0]})
        self.assertEqual(asked.about, said[0] + ' "Part 1" changed. Before: "Old." Now: "New."')
        for count, text, shown in ((3, 'New.', 3), (9, 'New.', 3), (9, 'It is quite long ' * 9, 2), (2, 'word ' * 99, 2)):
            asked = questions.issue_changed(edited(count, text), {})
            self.assertEqual([item[0] for item in asked.issue_texts], list(range(shown)), text)
            self.assertEqual(asked.details.count('Approved:'), shown)
        with self.assertRaises(ValueError):
            questions.validate(replace(questions.more_minutes(work()), about='a ' * 150))

    def test_an_unclear_request_is_decided_or_edited(self):
        asked = questions.unclear(work(), RUN, Missing('answer', 'Say "yes"?', ''))
        self.assertEqual(asked.question, 'A worker asks: "Say \'yes\'?"')
        self.assertEqual([a.label for a in asked.answers], ['Decide for me', 'Drop this work'])
        self.assertEqual(asked.if_silent, 'To say it yourself, edit the request. Forge will notice.')
        self.assertEqual(asked.subject, 'run:r1')

    def test_time_is_exact(self):
        for used, words in ((15, '15 minutes'), (60, '1 hour'), (240, '4 hours'), (301, '5 hours and 1 minute')):
            self.assertIn(f'has used {words} of', questions.more_minutes(work(minutes_used=used)).question)

    def test_an_unreadable_goal_gives_way_to_a_readable_title(self):
        self.assertEqual(questions.more_minutes(work(goal='Fix #3 in `x`')).about, 'Email sign-in')

    def test_the_recommended_answer_never_widens_risk_or_access(self):
        self.assertEqual(questions.risk(work(), concern('A')).answers[0].do, 'retry')
        self.assertEqual(BUILDERS['more_access'](work(), 'postgres').answers[0].do, 'resume')

    def test_more_time_is_more_than_was_used(self):
        self.assertEqual(questions.more_minutes(work(minutes_used=500.2)).answers[0].value, 621)

    def test_a_missing_tool_or_service_cannot_become_a_question(self):
        for kind in ('tool', 'service'):
            for build in (lambda m: questions.unclear(work(), RUN, m),
                          lambda m: questions.more_access(work(), RUN, m, ('x',))):
                with self.assertRaises(ValueError):
                    build(Missing(kind, 'sqlite', 'not there'))


class Validate(unittest.TestCase):
    def test_refuses_what_a_person_should_not_get(self):
        good = questions.risk(work(), concern('Longer sign-in.'))
        yes, no, drop = good.answers
        bad = {
            'kind': replace(good, kind='fault'),
            'no about': replace(good, about=' '),
            'no question': replace(good, question=''),
            'no if_silent': replace(good, if_silent=''),
            'details': replace(good, details=None),
            'long question': replace(good, question='a' * 161),
            'long about': replace(good, about='a ' * 201),
            'long label': replace(good, answers=(replace(yes, label='a' * 41), no)),
            'one answer': replace(good, answers=(yes,)),
            'four answers': replace(good, answers=(yes, no, drop, Answer('x', 'x', 'x', 'drop'))),
            'same id': replace(good, answers=(yes, yes)),
            'no then': replace(good, answers=(replace(yes, then=''), no)),
            'unknown action': replace(good, answers=(replace(yes, do='merge'), no)),
            'action of another kind': replace(good, kind='want'),
            'no amount': replace(good, kind='more', answers=(Answer('m', 'More', 'Goes on.', 'more_minutes'), drop)),
        }
        for text in TECHNICAL[:10]:
            bad[f'about {text}'] = replace(good, about=text)
            bad[f'question {text}'] = replace(good, question=text)
            bad[f'then {text}'] = replace(good, answers=(replace(yes, then=text), no))
            bad[f'silent {text}'] = replace(good, if_silent=text)
        for name, question in bad.items():
            with self.subTest(name), self.assertRaises(ValueError):
                questions.validate(question)

    def test_everyday_words_and_technical_details_pass(self):
        good = questions.risk(work(), concern('x'))
        for about in ('Sign-in lasts 30 days, not 1.5.', 'The iPhone app defaced nothing.', 'It costs $20 a month.'):
            questions.validate(replace(good, about=about, details='0a1b2c3d in a/b.py `x` #3'))


if __name__ == '__main__':
    unittest.main()
