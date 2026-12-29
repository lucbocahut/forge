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

from forge.core.forms import MAX_DIFFERENCE, RISK_QUESTIONS, risk_list
from forge.core.plain import clean, quote, technical, uncoded
from forge.core.types import ANSWER_ACTIONS, QUESTION_KINDS, Answer, Question

MAX_ABOUT, MAX_QUESTION, MAX_LABEL, MAX_SENTENCE = 200, 160, 40, 200
MAX_CHANGES, MAX_REQUESTS = 400, 3  # `about` when it lists edits or risks, and how many edited requests it lists.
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
UPKEEP = re.compile(r'\b(install\w*|versions?|logins?|logged|credentials?|provision\w*|set ?up|setting up|provid\w+|'
                    r'enabl\w+|databases?|servers?|containers?|tokens?|keys?)\b')
DROP = Answer('drop', 'Drop this work', 'Forge stops, and nothing is merged.', 'drop')
WAITS = 'Only this work waits. Everything else goes on.'
EDIT = 'To say it yourself, edit the request. Forge will notice.'


def validate(question):
    """Return the question, or raise ValueError saying why nobody may be asked it."""
    def sentence(name, text, limit):
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f'question has no {name}')
        if len(text) > limit:
            raise ValueError(f'{name} is over {limit} characters')
        if text != clean(text):
            raise ValueError(f'{name} contains hidden characters')
        if found := technical(text):
            raise ValueError(f'{name} contains {found}')

    if question.kind not in QUESTION_KINDS:
        raise ValueError('question is not one of the four kinds')
    lists = question.kind == 'risk' or any(answer.do == 'use_new_text' for answer in question.answers)
    sentence('about', question.about, MAX_CHANGES if lists else MAX_ABOUT)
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

def unclear(work, run, missing):
    """A worker cannot go on until it knows something only the request can say."""
    if missing.kind != 'answer':
        raise ValueError('only a missing answer is a question about the request')
    quotes = (quote(text) for text in (missing.name, missing.why) if clean(text).endswith('?'))
    question = next((text for text in (f'A worker asks: {quote}' for quote in quotes) if _fits(text, MAX_QUESTION)),
                    'A worker needs something that the request does not say. Should Forge decide?')
    return _build(f'run:{run.id}', 'want', _goal(work), question, (
        Answer('decide', 'Decide for me', 'Forge makes a sensible choice and goes on.', 'resume'), DROP),
        f'{missing.name}\n{missing.why}', EDIT)


def is_upkeep(work, missing, templates):
    """Whether it is about tools, logins or machines while the request is not. That is Forge's to solve."""
    tools = {re.match(r'\w*', name).group() for template in templates for name in template.tools + template.services}
    request = _words(' '.join([work.goal, *work.done_when, *(f'{issue.title} {issue.body}' for issue in work.issues)]))
    asked = _words(f'{missing.name} {missing.why}')
    terms = tools & set(asked) | {found.group() for found in UPKEEP.finditer(' '.join(asked))}
    return any(f' {term} ' not in f' {" ".join(request)} ' for term in terms)


def answered_before(work, question):
    """Whether a worker already got an answer to the same words."""
    return any(_words(decision.question) == _words(question.question)
               for decision in work.decisions if decision.subject.startswith('run:'))


def goal_not_reached(work, findings=()):
    """The tries are used up. Ask about the goal; the errors stay under details."""
    return _build(
        'work', 'want', _goal(work), 'Several tries did not get this working. Is it still what you want?', (
            Answer('again', 'Yes, try again',
                   'Forge gets a new set of tries. If you edit the request first, it asks which text to use.',
                   'retry'),
            DROP), '\n'.join(f'{item.file} {item.problem}'.strip() for item in findings))


def issue_changed(work, said):
    """An approved request was edited. The question says what changed; `said` has a sentence by issue number.

    At most three requests at once, and only as many as can be shown. The others are asked about next.
    """
    shown = [issue for issue in work.issues if issue.changed][:MAX_REQUESTS]
    sums = {number: f'A worker sums up the change: {quote(sentence)}' for number, sentence in said.items()}
    parts = [sums.get(issue.number) or f'{_title(issue)} changed. {_what_changed(issue)}' for issue in shown]
    while len(shown) > 1 and len(' '.join(parts)) > MAX_CHANGES:
        shown.pop(), parts.pop()
    if len(shown) > 1:
        about, question = ' '.join(parts), f'{len(shown)} approved requests changed. Build them as they are now?'
    elif shown[0].number in sums:
        about = f'{_goal(work).rstrip(".")}. {parts[0]}'
        question = 'This request changed after you approved it. Build the new version?'
    else:
        about = _what_changed(shown[0])
        question = f'{_title(shown[0])} changed after you approved it. Build the new version?'
    texts = tuple((issue.number, issue.latest_title, issue.latest_body, issue.latest_hash) for issue in shown)
    asked = _build(edit_subject(texts), 'want', about, question, (
        Answer('new', 'Yes, build the new version', 'Forge changes the work to match, then checks it again.',
               'use_new_text'),
        Answer('approved', 'No, keep what I approved', 'Forge ignores the edit and goes on.', 'keep_text'),
        DROP), '\n\n'.join(
            f'#{issue.number}\nApproved: {issue.title}\n{issue.body}\n\nNew: {issue.latest_title}\n{issue.latest_body}'
            for issue in shown))
    return replace(asked, issue_texts=texts)


def explains(sentence):
    """Whether a planner's sentence can stand in a question."""
    return sentence.endswith('.') and _fits(clean(sentence), MAX_DIFFERENCE)


def _title(issue):
    return quote(_readable(issue.title, 60) or 'A request')


def _what_changed(issue):
    """The first sentence that differs, old and new, in the words of the request."""
    old, new = (_sentences(title, body) for title, body in
                ((issue.title, issue.body), (issue.latest_title, issue.latest_body)))
    gone, came = [text for text in old if text not in new], [text for text in new if text not in old]
    if old == new:
        return 'Only spaces or hidden characters changed.'
    if not gone and not came:
        return 'It has the same sentences, in another order.'
    parts = [f'{when}: {quote(text)}' for when, texts in (('Before', gone), ('Now', came))
             if texts and (text := _readable(texts[0], 150))]
    more = max(len(gone), len(came)) - 1
    return ' '.join((parts or ['The new part is too technical to show here.'])
                    + ([f'More sentences changed: {more}.'] if more else []))


def _sentences(title, body):
    return [text for line in (title, *(body or '').splitlines())
            for text in map(clean, re.split(r'(?<=[.!?])\s+', line)) if text]


# Is this risk all right?

def describes(concern):
    """Whether it says in readable words what the change does. Without that nobody can say yes to it."""
    return _fits(clean(concern.about), MAX_ABOUT)


def risk(work, concern):
    """Security wants a person to decide. Forge writes the question; the worker's one sentence is a quote in `about`.

    Yes always means allow all of it. No sends the work back to be done without it.
    """
    if not describes(concern):
        raise ValueError('a risk needs readable words about what the change does')
    about = clean(concern.about)
    details = concern.details if concern.details.strip() else risk_list(concern.areas)
    it, them = 'this', 'it'
    if len(concern.areas) == 1:
        question = RISK_QUESTIONS[concern.areas[0]]
    else:
        question = f'This change needs your yes for {len(concern.areas)} things. Allow all of them?'
        it, them = 'these', 'all of them'
        listed = risk_list(concern.areas)
        about = about if listed in about else f'{about.rstrip(".")}. {listed}'
    return _build(risk_subject(work), 'risk', about, question, (
        Answer('without', f'No, do it without {it}', f'Forge changes the work so that it does not need {it}.', 'retry'),
        Answer('allow', f'Yes, allow {them}', 'This version may go ahead as it is.', 'accept_risk'),
        DROP), details)


# May it have more?

def more_minutes(work):
    used = math.ceil(work.minutes_used)
    question = f'This work has used {_hours(used)} of work time, all it was given. May it have two more hours?'
    return _build('work', 'more', _goal(work), question, (
        Answer('more', 'Yes, two more hours', 'Forge goes on from where it stopped.', 'more_minutes',
               max(work.minutes_limit, used) + MORE_MINUTES),
        DROP), f'{used} of {work.minutes_limit} minutes used.')


def _hours(minutes):
    parts = [f'{count} {unit}{"s" * (count != 1)}'
             for count, unit in zip(divmod(minutes, 60), ('hour', 'minute')) if count]
    return ' and '.join(parts) or 'no time'


def more_access(work, run, missing, names):
    """`names` are the template's own names for what is allowed, never the worker's words."""
    if missing.kind != 'access':
        raise ValueError('only missing access can be allowed by a person')
    wanted = ' and '.join(EVERYDAY.get(name) or clean(name) for name in names)
    question = f'May this work also use {wanted}?'
    if not _fits(question, MAX_QUESTION):
        question = 'This work needs wider access than it has. Is that all right?'
    return _build(f'run:{run.id}', 'more', _context(work, missing.why), question, (
        Answer('without', 'No, go on without it', 'Forge looks for another way.', 'resume'),
        Answer('allow', 'Yes, allow it', 'Forge goes on with this access, for this work only.',
               'allow_access', tuple(names)),
        DROP), f'{missing.name}\n{missing.why}')


# Something only you can do.

def sign_in(work, account):
    question = f'Forge is signed out of {clean(account)}. Can you sign in again?'
    if not _fits(question, MAX_QUESTION):
        question = 'Forge is signed out of an account it needs. Can you sign in again?'
    return _build('work', 'do', _goal(work), question, (
        Answer('done', 'I have signed in', 'Forge goes on from where it stopped.', 'resume'),
        DROP), str(account))


def risk_subject(work):
    return f'check:security:{work.head_oid}'


def edit_subject(texts):
    return 'issues:' + ','.join(f'{number}={digest}' for number, _, _, digest in texts)


def _build(subject, kind, about, question, answers, details, if_silent=WAITS):
    return validate(Question(kind, about, question, answers, if_silent, clean(details, lines=True).strip(), subject=subject))


def _words(text):
    return re.findall(r'\w+', text.lower())


def _fits(text, limit):
    return bool(text) and len(text) <= limit and not technical(text)


def _goal(work):
    """The goal as it was approved, or the first title a person can read, or neither."""
    words = (clean(text) for text in (work.goal, *(issue.title for issue in work.issues)))
    return _shorten(next((text for text in words if text and not technical(text)), 'A piece of work you approved.'),
                    MAX_ABOUT)


def _context(work, why):
    """The goal, and why this comes up when the worker said so in words a person can read."""
    both = f'{_goal(work).rstrip(".")}. The worker says: {quote(why)}'
    return both if clean(why) and _fits(both, MAX_ABOUT) else _goal(work)


def _readable(text, limit):
    """A person's own words with only the technical ones left out."""
    text = ' '.join('…' if technical(word) else word for word in clean(uncoded(text)).split())
    text = _shorten(text, limit)
    return '' if technical(text) or not re.search(r'\w', text) else text


def _shorten(text, limit):
    return text if len(text) <= limit else text[:limit - 1].rsplit(' ', 1)[0] + '…'
