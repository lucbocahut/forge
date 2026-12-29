"""The one form a worker returns. The schema shapes it; validate() refuses anything else."""
import json
import re
import textwrap

from ..harnesses.schema import schema_check
from .plain import clean, quote, technical, uncoded
from .types import MISSING, OTHER_RISK, RISKS, Concern, Finding, Missing, Result
from .work import asks_own_tests

# A yes to any of these asks a person, whatever else the worker says. Owned by
# code, so no template can drop one. Area: what the worker answers yes or no to.
RISK_AREAS = {
    'access': 'Loosens who can access or do something?',
    'sensitive_data': 'Changes how secrets, personal data or payments are handled?',
    'new_destination': 'Sends data somewhere new?',
    'network': 'Opens or widens network exposure?',
    'dependencies': 'Adds a dependency or changes where one comes from?',
    'permissions': 'Changes CI, deployment or sandbox permissions?',
    'deletion': 'Changes how stored data is deleted or irreversibly altered?',
}
# What the person is asked for each area. Yes always means allow.
RISK_QUESTIONS = {
    'access': 'This change lets more people see or do something. Allow it?',
    'sensitive_data': 'This change handles secrets, personal data or payments in a new way. Allow it?',
    'new_destination': 'This change sends data to a new place. Allow it?',
    'network': 'This change makes more of the system reachable from outside. Allow it?',
    'dependencies': 'This change adds code from others, or gets it from a new place. Allow it?',
    'permissions': 'This change alters what automatic builds, releases or isolated workers may do. Allow it?',
    'deletion': 'This change alters how saved data is deleted or overwritten. Allow it?',
    OTHER_RISK: 'This change has a risk that only a person can decide about. Allow it?',
}
# The same areas in a few words, so that all of them fit in one `about`.
RISK_WORDS = {
    'access': 'who can see or do things', 'sensitive_data': 'secrets, personal data or payments',
    'new_destination': 'where data is sent', 'network': 'what outsiders can reach', 'dependencies': 'code from others',
    'permissions': 'what automatic workers may do', 'deletion': 'deleting saved data',
    OTHER_RISK: 'something else that the security check found',
}
MAX_ABOUT, MAX_WHAT = 200, 140
# A tool or service, such as postgres or sqlite>=3.51.3. Bounded: a worker writes these too.
REQUIREMENT = re.compile(r'([a-z][a-z0-9_-]{0,63})(?:>=([0-9]{1,9}(?:\.[0-9]{1,9}){0,5}))?\Z')
MAX_DIFFERENCE = 120
MAX_BYTES = 65536
SHA = re.compile(r'[0-9a-f]{40}(?:[0-9a-f]{24})?\Z')


class FormError(ValueError):
    pass


def risk_list(areas):
    return 'It touches ' + '; '.join(RISK_WORDS[name] for name in areas) + '.'


def _obj(**properties):
    return {'type': 'object', 'properties': properties, 'required': list(properties), 'additionalProperties': False}


def _text(description=None):
    return {'type': 'string', **({'description': description} if description else {})}


def _enum(*values):
    return {'type': 'string', 'enum': list(values)}


def _list(items, description=None):
    return {'type': 'array', 'items': items, **({'description': description} if description else {})}


def _optional(spec):
    return {'anyOf': [{'type': 'null'}, spec]}


OWN_TESTS = _obj(result={**_enum('passed', 'failed', 'none'), 'description': 'none: this project has no tests at all'},
                 what=_text('Which tests you ran and how they went, or where you looked for tests'))


def _payload(returns, work):
    if returns == 'change':
        return _obj(commit=_text('git rev-parse HEAD'))
    if returns == 'plan' and work is not None:
        return _obj(difference=_list(_obj(issue={'type': 'integer'}, sentence=_text(
            'What the new text changes: one everyday sentence, at most 120 characters, that has the title of the request in it and ends with a full stop. '
            'Say what a person will notice. No code, code marks, file names, links or issue numbers')),
            'One entry for each changed request'))
    if returns == 'plan':
        return _obj(works=_list(_obj(issues=_list({'type': 'integer'}), goal=_text(), done_when=_list(_text()), risk=_enum(*RISKS),
                                     needs=_list(_text(), 'Beyond a normal Linux toolchain: postgres, redis, mongodb, mac, '
                                                          'or a tool such as sqlite>=3.51.3'))))
    verdict = dict(verdict=_enum('pass', 'changes'),
                   findings=_list(_obj(file=_text(), line={'type': ['integer', 'null']}, problem=_text()),
                                  'What must change. Empty for pass.'))
    if returns == 'security':
        verdict['risks'] = {**_obj(**{name: {'type': 'boolean', 'description': question}
                                      for name, question in RISK_AREAS.items()}), 'description': 'Yes when unsure.'}
        verdict['concern'] = {**_optional(_obj(what=_text(
            'What this change does, in one sentence for someone who has not read any code. At most 140 characters'), details=_text())),
                              'description': 'Required for any yes.'}
    if returns == 'verdict' and work is not None and asks_own_tests(work):
        verdict['own_tests'] = OWN_TESTS
    return _obj(**verdict)


def schema(template, work=None):
    """A planner on a Work says what changed in its requests; without one it plans.

    Root object, every field required: the subset both providers' structured output accepts.
    """
    return _obj(
        outcome={**_enum('done', 'blocked', 'failed'),
                 'description': 'blocked: something the job needs is not here. List it in missing; do not work around it.'},
        summary=_text('One sentence for a person'),
        missing=_list(_obj(kind=_enum(*MISSING), name=_text('Such as sqlite>=3.51.3, or the question to answer'), why=_text()),
                      'Only when blocked'),
        why={**_optional(_text()), 'description': 'Only when failed'},
        **{template.returns: {**_optional(_payload(template.returns, work)), 'description': 'Only when done'}})


def _asked(form, about_tests):
    """The reviewer's form, with or without the part about the project's own tests."""
    properties = dict(form['properties']['verdict']['anyOf'][1]['properties'])
    properties.pop('own_tests', None)
    asked = _obj(**properties, **({'own_tests': OWN_TESTS} if about_tests else {}))
    return {**form, 'properties': {**form['properties'], 'verdict': _optional(asked)}}


def _need(condition, message):
    if not condition:
        raise FormError(message)


def _filled(value):
    if isinstance(value, dict):
        return all(map(_filled, value.values()))
    if isinstance(value, list):
        return all(map(_filled, value))
    return not isinstance(value, str) or bool(value.strip())


def _cleaned(value):
    """Nothing a worker returns carries hidden characters any further."""
    if isinstance(value, dict):
        return {key: _cleaned(item) for key, item in value.items()}
    if isinstance(value, list):
        return list(map(_cleaned, value))
    return clean(value, lines=True) if isinstance(value, str) else value


def _said(what):
    """The worker's sentence as a quote, or None when a person could not read it."""
    what = clean(what)
    plain = (len(what) <= MAX_WHAT and re.search(r'\w', what) and not technical(what)
             and '?' not in what and not re.search(r'[.!]\s', what))
    return quote(what) if plain else None


def _concern(risks, words, work):
    """Code decides that a person is asked, and writes everything but one quoted sentence.

    Without a readable sentence `about` stays empty: nobody is asked to allow what no one could describe.
    """
    areas = tuple(name for name in RISK_AREAS if risks[name])
    if not areas and words is None:
        return None
    areas = areas or (OTHER_RISK,)
    what = _said(words['what']) if words else None
    about = f'The security check says: {what}' if what else ''
    room = MAX_ABOUT - len(about) - 2
    goal = next((text for text in (clean(text).rstrip('.!?') for text in (work.goal, *(i.title for i in work.issues)))
                 if text and not technical(text)), '')
    if about and goal and room >= 20:
        about = textwrap.shorten(goal, room, placeholder='…') + '. ' + about
    details = [RISK_QUESTIONS[name].removesuffix(' Allow it?') for name in areas]
    wrote = '\n'.join(filter(None, (words['what'].strip(), words['details'].strip()))) if words else ''
    return Concern(about, '\n'.join(details + (['The security check wrote: ' + wrote] if wrote else [])), areas)


def _difference(entries, work):
    """For each changed request exactly one sentence a person can read, naming it by its old or new title."""
    changed = [issue for issue in work.issues if issue.changed]
    given = {entry['issue']: clean(uncoded(entry['sentence'])) for entry in entries}
    _need(len(entries) == len(given) and set(given) == {issue.number for issue in changed}, 'Each changed request has one sentence')
    for issue in changed:
        text = given[issue.number]
        _need(len(text) <= MAX_DIFFERENCE and re.fullmatch(r'(?:[^.!?]|[.!?](?!\s|\Z))+\.', text) and not technical(text),
              'A difference is one short everyday sentence')
        _need(any(title and title.casefold() in text.casefold() for title in map(clean, (issue.title, issue.latest_title))),
              'A difference names its request by its title')
    return '\n'.join(given[issue.number] for issue in changed)


def validate(raw, template, work=None):
    if template.returns == 'security' and work is None:
        raise ValueError('A security result is read together with its work')
    try:
        form = schema(template, work)
        if template.returns == 'verdict':  # Whether it was asked was decided when it started. Without a word it is no pass there.
            form = _asked(form, isinstance(raw, dict) and isinstance(raw.get('verdict'), dict) and 'own_tests' in raw['verdict'])
        schema_check(raw, form)
        size = len(json.dumps(raw))
    except (ValueError, TypeError) as error:
        raise FormError('The result does not fit its form') from error
    _need(size <= MAX_BYTES, 'The result is too long')
    raw = _cleaned(raw)
    outcome, payload, why = raw['outcome'], raw[template.returns], (raw['why'] or '').strip()
    _need(raw['summary'].strip(), 'A result needs a summary')
    _need((outcome == 'blocked') == bool(raw['missing']) and _filled(raw['missing']), 'Exactly a blocked result says what is missing')
    _need((outcome == 'failed') == bool(why), 'Exactly a failed result says why')
    _need((outcome == 'done') == (payload is not None), 'Exactly a finished result carries its outcome')
    result = dict(outcome=outcome, summary=raw['summary'].strip(), why=why,
                  missing=tuple(Missing(**item) for item in raw['missing']))
    if payload is None:
        return Result(**result)
    if template.returns == 'change':
        _need(SHA.match(payload['commit']), 'A change names its exact commit')
        return Result(**result, commit=payload['commit'])
    if template.returns == 'plan' and work is not None:
        return Result(**result, difference=_difference(payload['difference'], work))
    if template.returns == 'plan':
        numbers = [number for work in payload['works'] for number in work['issues']]
        _need(_filled(payload) and all(w['issues'] and w['done_when'] for w in payload['works']), 'A planned work has an empty part')
        _need(all(REQUIREMENT.match(need) for w in payload['works'] for need in w['needs']), 'A need is a tool or service')
        _need(len(set(numbers)) == len(numbers) and all(n > 0 for n in numbers), 'An issue belongs to one planned work')
        return Result(**result, works=tuple(payload['works']))
    _need((payload['verdict'] == 'changes') == bool(payload['findings']) and _filled(payload['findings']),
          'Exactly a verdict of changes has findings')
    result.update(verdict=payload['verdict'], findings=tuple(Finding(**item) for item in payload['findings']))
    if tests := payload.get('own_tests'):
        _need(tests['what'].strip(), 'The project\'s own tests need a word on what ran')
        _need((payload['verdict'], tests['result']) != ('pass', 'failed'), 'A change whose tests fail does not pass')
        result['own_tests'] = (tests['result'], tests['what'].strip())
    if template.returns == 'security':
        result['concern'] = _concern(payload['risks'], payload['concern'], work)
    return Result(**result)
