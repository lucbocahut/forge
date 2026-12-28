"""Only four kinds of question reach a person, always in words anyone can answer."""
import unittest
from dataclasses import replace

from forge.core import questions
from forge.core.forms import RISK_QUESTIONS
from forge.core.plain import technical
from forge.core.types import Answer, Concern, Finding, Issue, Missing, Work


def work(**changes):
    values = dict(id='w', repository_id=1, repository='o/r', goal='Let people sign in with email',
                  done_when=(), risk='normal', needs=(), state='building', scope_hash='s', base_branch='main',
                  issues=(Issue(7, 'Email sign-in', 'old', 'a', 'b'),), minutes_used=241.5)
    return Work(**{**values, **changes})


def concern(about, *areas):
    return Concern(about, 'auth/x.py', areas)


BUILDERS = {
    'unclear': lambda w, words: questions.unclear(w, Missing('answer', words, words)),
    'goal_not_reached': lambda w, words: questions.goal_not_reached(w, (Finding('a/b.py', 3, words),)),
    'issue_changed': lambda w, words: questions.issue_changed(
        replace(w, issues=(Issue(7, words, words, 'a', 'b', None, 'New', words + ' More.'),)), words),
    'issues_changed': lambda w, words: questions.issue_changed(
        replace(w, issues=(Issue(7, words, words, 'a', 'b', None, words * 2, ''),) * 3)),
    'risk': lambda w, words: questions.risk(w, concern(words)),
    'more_minutes': lambda w, words: questions.more_minutes(w),
    'more_access': lambda w, words: questions.more_access(w, Missing('access', words, words), (words,)),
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
        self.assertEqual(questions.unclear(work(), Missing('answer', 'expiry', words)).question, words)
        asked = questions.unclear(work(), Missing('answer', 'Is `ttl` in auth/x.py 60?', 'why'))
        self.assertNotIn('ttl', asked.question)
        self.assertIn('auth/x.py', asked.details)

    def test_a_yes_to_a_risk_always_allows_it(self):
        about = 'Agents stay signed in for 30 days instead of one.'
        for area, sentence in RISK_QUESTIONS.items():
            asked = questions.risk(work(), concern(about, area))
            self.assertEqual((asked.about, asked.question), (work().goal, sentence))
            self.assertEqual({a.label: a.do for a in asked.answers}['Yes, allow it'], 'accept_risk')
        for areas in (('access', 'network'), tuple(RISK_QUESTIONS)):
            asked = questions.risk(work(), concern(about, *areas))
            self.assertEqual(asked.question,
                             f'This change needs your yes for {len(areas)} things. Allow all of them?')
            self.assertEqual({a.label: a.do for a in asked.answers}['Yes, allow all of them'], 'accept_risk')
            self.assertIn('This change lets more people see or do something.', asked.about)
            for text in (*(RISK_QUESTIONS[area].removesuffix(' Allow it?') for area in areas), 'auth/x.py'):
                self.assertIn(text, asked.details)
        self.assertTrue(asked.about.endswith('And 5 more.'))
        self.assertIn('Allow it?', questions.risk(work(), Concern('')).question)

    def test_a_yes_covers_only_what_was_asked(self):
        both = concern('x', 'access', 'network')
        self.assertTrue(questions.already_allowed(concern('other words', 'access'), both))
        self.assertFalse(questions.already_allowed(both, concern('x', 'access')))
        self.assertFalse(questions.already_allowed(concern('x'), both))
        self.assertTrue(questions.already_allowed(concern('x'), concern('x')))

    def test_a_changed_request_says_what_changed(self):
        issue = Issue(7, 'Pause warnings at night', 'Quiet from 22:00. Set `x`.', 'a', 'b', None,
                      'Pause warnings at night', 'Quiet from 20:00. Set `x`.')
        said = '"Pause warnings at night" now also covers weekends.'
        asked = questions.issue_changed(work(issues=(issue,)), said)
        self.assertEqual(asked.question, said + ' Build it that way?')
        self.assertIn('Quiet from 22:00', asked.details)
        self.assertIn('Quiet from 20:00', asked.details)
        self.assertEqual(asked.issue_texts, ((7, issue.latest_title, issue.latest_body, 'b'),))
        for refused in ('', 'Now `x` is set.', 'One.\nTwo.', 'No full stop', 'word ' * 30 + '.'):
            asked = questions.issue_changed(work(issues=(issue,)), refused)
            self.assertEqual(asked.about, 'Before: "Quiet from 22:00." Now: "Quiet from 20:00."')
            self.assertEqual(asked.question,
                             '"Pause warnings at night" changed after you approved it. Build the new version?')

    def test_several_changed_requests_are_one_question(self):
        def edited(count, title='Part'):
            return work(issues=tuple(Issue(n, f'{title} {n}', 'Old.', 'a', 'b', None, f'{title} {n}', 'New.')
                                     for n in range(count)))
        asked = questions.issue_changed(edited(2), 'Part 0 covers weekends.\nPart 1 covers nights.')
        self.assertEqual(asked.question, '2 approved requests changed. Build them as they are now?')
        self.assertEqual(asked.about, 'Part 0 covers weekends. Part 1 covers nights.')
        self.assertEqual(len(asked.issue_texts), 2)
        for incomplete in ('', 'Part 0 covers weekends.', 'Part 0 covers weekends.\nSee `x`.'):
            asked = questions.issue_changed(edited(2), incomplete)
            self.assertEqual(asked.about, '"Part 0" changed. Before: "Old." Now: "New." '
                                          '"Part 1" changed. Before: "Old." Now: "New."')
        for said in ('', '\n'.join(['A long sentence about what is new in it now, for everyone who uses this.'] * 9)):
            asked = questions.issue_changed(edited(9, 'A fairly long title for a request'), said)
            self.assertRegex(asked.about, r'And \d more under Details\.$')
            self.assertGreater(len(asked.about), 250)
        with self.assertRaises(ValueError):
            questions.validate(replace(questions.more_minutes(work()), about='a ' * 150))

    def test_an_unreadable_goal_gives_way_to_a_readable_title(self):
        self.assertEqual(questions.more_minutes(work(goal='Fix #3 in `x`')).about, 'Email sign-in')

    def test_the_recommended_answer_never_widens_risk_or_access(self):
        self.assertEqual(questions.risk(work(), concern('A')).answers[0].do, 'retry')
        self.assertEqual(BUILDERS['more_access'](work(), 'postgres').answers[0].do, 'resume')

    def test_more_time_is_more_than_was_used(self):
        self.assertEqual(questions.more_minutes(work(minutes_used=500.2)).answers[0].value, 621)

    def test_a_missing_tool_or_service_cannot_become_a_question(self):
        for kind in ('tool', 'service'):
            for build in (lambda m: questions.unclear(work(), m), lambda m: questions.more_access(work(), m, ('x',))):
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
            'long about': replace(good, about='a ' * 101),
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
