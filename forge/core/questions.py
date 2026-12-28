"""The only questions Forge may ask a person, and the check every one must pass.

Four kinds: what do you want, is this risk all right, may it have more, and
something only you can do. A worker supplies words; Forge builds the question and
decides what each answer does. When the words are too technical or too long, a
plain question about the goal is asked instead and the words go under `details`.
The test for every question: can someone who remembers nothing answer it?

A fault of Forge has no builder here, and a missing tool or service is refused.
"""
import math
import re
from dataclasses import replace

from forge.core.forms import MAX_DIFFERENCE, RISK_QUESTIONS
from forge.core.plain import technical
from forge.core.types import ANSWER_ACTIONS, QUESTION_KINDS, Answer, Question

MAX_ABOUT, MAX_QUESTION, MAX_LABEL, MAX_SENTENCE = 200, 160, 40, 200
MAX_CHANGES = 400  # `about`, only when it lists what changed in the approved requests.
MORE_MINUTES = 120

# What an answer may do depends on what was asked: only a risk can be accepted.
ACTIONS = {
    'want': {'resume', 'use_new_text', 'keep_text', 'retry', 'drop'},
    'risk': {'accept_risk', 'retry', 'drop'},
    'more': {'more_minutes', 'allow_access', 'resume', 'drop'},
    'do': {'resume', 'retry', 'drop'},
}

EVERYDAY = {
    'network': 'the internet for downloads', 'packages': 'the internet for downloads',
    'postgres': 'a temporary Postgres database', 'mongodb': 'a temporary MongoDB database',
    'redis': 'a temporary Redis database',
}
DROP = Answer('drop', 'Drop this work', 'Forge stops, and nothing is merged.', 'drop')
WAITS = 'Only this work waits. Everything else goes on.'


def validate(question):
    """Return the question, or raise ValueError saying why nobody may be asked it."""
    def sentence(name, text, limit):
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f'question has no {name}')
        if len(text) > limit:
            raise ValueError(f'{name} is over {limit} characters')
        if found := technical(text):
            raise ValueError(f'{name} contains {found}')

    if question.kind not in QUESTION_KINDS:
        raise ValueError('question is not one of the four kinds')
    edited = any(answer.do == 'use_new_text' for answer in question.answers)
    sentence('about', question.about, MAX_CHANGES if edited else MAX_ABOUT)
    sentence('question', question.question, MAX_QUESTION)
    sentence('if_silent', question.if_silent, MAX_SENTENCE)
    if not isinstance(question.details, str):
        raise ValueError('details is not text')
    if len(question.answers) not in (2, 3):
        raise ValueError('question needs two or three answers')
    for answer in question.answers:
        if not answer.id:
            raise ValueError('answer has no id')
        sentence('label', answer.label, MAX_LABEL)
        sentence('then', answer.then, MAX_SENTENCE)
        if answer.do not in ANSWER_ACTIONS or answer.do not in ACTIONS[question.kind]:
            raise ValueError(f'a {question.kind} question cannot offer {answer.do}')
        if answer.do in ('more_minutes', 'allow_access') and not answer.value:
            raise ValueError(f'{answer.do} does not say how much')
    if len({answer.id for answer in question.answers}) != len(question.answers):
        raise ValueError('two answers share an id')
    return question


# What do you want?

def unclear(work, missing):
    """A worker cannot go on until it knows something only the request can say."""
    if missing.kind != 'answer':
        raise ValueError('only a missing answer is a question about the request')
    words = next((text for text in map(_flat, (missing.name, missing.why))
                  if text.endswith('?') and _fits(text, MAX_QUESTION)), None)
    return _build(
        'want', _context(work, missing.why if words != _flat(missing.why) else ''),
        words or 'Part of this request is unclear. How should Forge go on?', (
            Answer('decide', 'Let Forge decide', 'Forge makes a sensible choice and goes on.', 'resume'),
            Answer('explained', 'I explained it in the request',
                   'Forge reads your new text and asks you to confirm it.', 'resume'),
            DROP), f'{missing.name}\n{missing.why}')


def goal_not_reached(work, findings=()):
    """The tries are used up. Ask about the goal; the errors stay under details."""
    return _build(
        'want', _goal(work), 'Several tries did not get this working. Is it still what you want?', (
            Answer('again', 'Yes, try again',
                   'Forge gets a new set of tries. If you edit the request first, it asks which text to use.',
                   'retry'),
            DROP), '\n'.join(f'{item.file} {item.problem}'.strip() for item in findings))


def differences(work, said):
    """The planner's sentences, one line for each changed request, or nothing if a person could not read them all."""
    lines = [_flat(line) for line in (said or '').splitlines()]
    good = all(_fits(line, MAX_DIFFERENCE) and line.endswith('.') for line in lines)
    return lines if good and len(lines) == sum(issue.changed for issue in work.issues) else []


def issue_changed(work, said=''):
    """The text of an issue is no longer the text that was approved. The question says what changed."""
    changed = [issue for issue in work.issues if issue.changed]
    titles = [_readable(issue.title, 60) or 'A request' for issue in changed]
    lines = differences(work, said)
    if len(changed) > 1:
        question = f'{len(changed)} approved requests changed. Build them as they are now?'
        about = _as_many_as_fit(lines or [f'"{title}" changed. {_what_changed(issue, 160)}'.strip()
                                          for title, issue in zip(titles, changed)])
    elif lines:
        about, question = _goal(work), f'{lines[0]} Build it that way?'
    else:
        about = _what_changed(changed[0], MAX_ABOUT) or _goal(work)
        question = f'"{titles[0]}" changed after you approved it. Build the new version?'
    details = '\n\n'.join(
        f'#{issue.number}\nApproved: {issue.title}\n{issue.body}\n\nNew: {issue.latest_title}\n{issue.latest_body}'
        for issue in changed)
    asked = _build('want', about, question, (
        Answer('new', 'Yes, build the new version', 'Forge changes the work to match, then checks it again.',
               'use_new_text'),
        Answer('approved', 'No, keep what I approved', 'Forge ignores the edit and goes on.', 'keep_text'),
        DROP), details)
    return replace(asked, issue_texts=tuple(
        (issue.number, issue.latest_title, issue.latest_body, issue.latest_hash) for issue in changed))


def _as_many_as_fit(sentences):
    for count in range(len(sentences), 0, -1):
        rest = len(sentences) - count
        text = ' '.join(sentences[:count] + ([f'And {rest} more under Details.'] if rest else []))
        if len(text) <= MAX_CHANGES:
            return text
    raise ValueError('one change does not fit')


def _what_changed(issue, limit):
    """The first sentence that differs, old and new, in the words of the request."""
    if not (issue.latest_title or issue.latest_body):
        return ''
    old, new = (_sentences(title, body) for title, body in
                ((issue.title, issue.body), (issue.latest_title, issue.latest_body)))
    room = limit // 2 - 14
    gone = _readable(next((text for text in old if text not in new), ''), room)
    came = _readable(next((text for text in new if text not in old), ''), room)
    return ' '.join(part for part in (gone and f'Before: "{gone}"', came and f'Now: "{came}"') if part)


def _sentences(title, body):
    return [text for line in (title, *(body or '').splitlines())
            for text in map(_flat, re.split(r'(?<=[.!?])\s+', line)) if text]


# Is this risk all right?

def risk(work, concern):
    """Security wants a person to decide. Forge writes the question; the worker's words are under details.

    Yes always means allow all of it. No sends the work back to be done without it.
    """
    changes = [RISK_QUESTIONS[area].removesuffix(' Allow it?') for area in concern.areas]
    about, it, them = _goal(work), 'this', 'it'
    if len(changes) == 1:
        question = RISK_QUESTIONS[concern.areas[0]]
    elif changes:
        question = f'This change needs your yes for {len(changes)} things. Allow all of them?'
        it, them = 'these', 'all of them'
        listed = ' '.join(changes)
        if len(listed) > MAX_ABOUT:
            listed = f'{changes[0]} {changes[1]} And {len(changes) - 2} more.'
        about = f'{about.rstrip(".")}. {listed}' if len(about) + len(listed) + 2 <= MAX_ABOUT else listed
    else:
        question = 'The security check wants a person to decide about this change. Allow it?'
    return _build('risk', about, question, (
        Answer('without', f'No, do it without {it}', f'Forge changes the work so that it does not need {it}.', 'retry'),
        Answer('allow', f'Yes, allow {them}', 'This version may go ahead as it is.', 'accept_risk'),
        DROP), '\n'.join(dict.fromkeys('\n'.join([*changes, concern.details]).splitlines())))


def already_allowed(concern, allowed):
    """Whether a yes to `allowed` answers this concern too."""
    if concern.areas:
        return set(concern.areas) <= set(allowed.areas)
    return concern == allowed


# May it have more?

def more_minutes(work):
    used = math.ceil(work.minutes_used)
    question = f'This work has used {_hours(used)} of work time, all it was given. May it have two more hours?'
    return _build('more', _goal(work), question, (
        Answer('more', 'Yes, two more hours', 'Forge goes on from where it stopped.', 'more_minutes',
               max(work.minutes_limit, used) + MORE_MINUTES),
        DROP), f'{used} of {work.minutes_limit} minutes used.')


def _hours(minutes):
    hours = round(minutes / 60)
    return 'an hour' if hours <= 1 else f'{hours} hours'


def more_access(work, missing, names):
    """`names` are the template's own names for what is allowed, never the worker's words."""
    if missing.kind != 'access':
        raise ValueError('only missing access can be allowed by a person')
    wanted = ' and '.join(EVERYDAY.get(name, name) for name in names)
    question = f'May this work also use {wanted}?'
    if not _fits(question, MAX_QUESTION):
        question = 'This work needs wider access than it has. Is that all right?'
    return _build('more', _context(work, missing.why), question, (
        Answer('without', 'No, go on without it', 'Forge looks for another way.', 'resume'),
        Answer('allow', 'Yes, allow it', 'Forge goes on with this access, for this work only.',
               'allow_access', tuple(names)),
        DROP), f'{missing.name}\n{missing.why}')


# Something only you can do.

def sign_in(work, account):
    question = f'Forge is signed out of {_flat(account)}. Can you sign in again?'
    if not _fits(question, MAX_QUESTION):
        question = 'Forge is signed out of an account it needs. Can you sign in again?'
    return _build('do', _goal(work), question, (
        Answer('done', 'I have signed in', 'Forge goes on from where it stopped.', 'resume'),
        DROP), str(account))


def _build(kind, about, question, answers, details):
    return validate(Question(kind, about, question, answers, WAITS, details.strip()))


def _flat(text):
    return ' '.join(str(text or '').split())


def _fits(text, limit):
    return bool(text) and len(text) <= limit and not technical(text)


def _goal(work):
    """The goal as it was approved, or the first title a person can read, or neither."""
    words = (_flat(text) for text in (work.goal, *(issue.title for issue in work.issues)))
    return _shorten(next((text for text in words if text and not technical(text)), 'A piece of work you approved.'),
                    MAX_ABOUT)


def _context(work, why):
    """The goal, and why this comes up when the worker said so in words a person can read."""
    both = f'{_goal(work).rstrip(".")}. Why: {_flat(why)}'
    return both if _flat(why) and _fits(both, MAX_ABOUT) else _goal(work)


def _readable(text, limit):
    """A person's own words with only the technical ones left out."""
    text = ' '.join('…' if technical(word) else word for word in _flat(text).split())
    text = _shorten(text, limit)
    return '' if technical(text) or not re.search(r'\w', text) else text


def _shorten(text, limit):
    return text if len(text) <= limit else text[:limit - 1].rsplit(' ', 1)[0] + '…'
