"""The one form a worker returns. The schema shapes it; validate() refuses anything else."""
import json
import re

from ..harnesses.schema import schema_check
from .types import MISSING, RISKS, Concern, Finding, Missing, Result

# A yes to any of these asks a person, whatever else the worker says. Owned by
# code, so no template can drop one. Name: (question to the worker, words for the person).
RISK_AREAS = {
    'access': ('Loosens who can access or do something?', 'loosens who can access or do something'),
    'sensitive_data': ('Changes how secrets, personal data or payments are handled?',
                       'changes how secrets, personal data or payments are handled'),
    'new_destination': ('Sends data somewhere new?', 'sends data somewhere new'),
    'network': ('Opens or widens network exposure?', 'opens it up more to the network'),
    'dependencies': ('Adds a dependency or changes where one comes from?',
                     'adds outside code or changes where it comes from'),
    'permissions': ('Changes CI, deployment or sandbox permissions?',
                    'changes what the automated build, release or sandbox may do'),
    'deletion': ('Changes how stored data is deleted or irreversibly altered?', 'changes how stored data is deleted'),
}
MAX_BYTES = 65536
SHA = re.compile(r'[0-9a-f]{40}(?:[0-9a-f]{24})?\Z')
# What a question may not contain outside its details: code marks, commit ids, issue numbers, paths.
TECHNICAL = re.compile(r'[`{}]|#\d|\b(?=[0-9a-f]*\d)[0-9a-f]{7,64}\b|\w*/[\w.-]+/|/\w+\.\w+|\b[\w-]+\.(?:py|[cm]?[jt]sx?|json|ya?ml|toml|sql|sh|vue|swift)\b')


class FormError(ValueError):
    pass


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


def _payload(returns):
    if returns == 'change':
        return _obj(commit=_text('git rev-parse HEAD'))
    if returns == 'plan':
        return _obj(works=_list(_obj(issues=_list({'type': 'integer'}), goal=_text(), done_when=_list(_text()), risk=_enum(*RISKS),
                                     needs=_list(_text(), 'Beyond a normal Linux toolchain: postgres, redis, mongodb, mac, '
                                                          'or a tool such as sqlite>=3.51.3'))))
    verdict = dict(verdict=_enum('pass', 'changes'),
                   findings=_list(_obj(file=_text(), line={'type': ['integer', 'null']}, problem=_text()),
                                  'What must change. Empty for pass.'))
    if returns == 'security':
        verdict['risks'] = {**_obj(**{name: {'type': 'boolean', 'description': question}
                                      for name, (question, _) in RISK_AREAS.items()}), 'description': 'Yes when unsure.'}
        verdict['concern'] = {**_optional(_obj(about=_text(), question=_text('Yes or no, at most 160 characters'), details=_text())),
                              'description': 'For any yes: what a person without technical knowledge should decide.'}
    return _obj(**verdict)


def schema(template):
    """Root object, every field required: the subset both providers' structured output accepts."""
    return _obj(
        outcome={**_enum('done', 'blocked', 'failed'),
                 'description': 'blocked: something the job needs is not here. List it in missing; do not work around it.'},
        summary=_text('One sentence for a person'),
        missing=_list(_obj(kind=_enum(*MISSING), name=_text('Such as sqlite>=3.51.3, or the question to answer'), why=_text()),
                      'Only when blocked'),
        why={**_optional(_text()), 'description': 'Only when failed'},
        **{template.returns: {**_optional(_payload(template.returns)), 'description': 'Only when done'}})


def _need(condition, message):
    if not condition:
        raise FormError(message)


def _filled(value):
    if isinstance(value, dict):
        return all(map(_filled, value.values()))
    if isinstance(value, list):
        return all(map(_filled, value))
    return not isinstance(value, str) or bool(value.strip())


def _concern(risks, words):
    """Code decides that a person is asked. The worker's words are used only when a person can read them."""
    areas = [phrase for name, (_, phrase) in RISK_AREAS.items() if risks[name]]
    if not areas and words is None:
        return None
    words = words or dict(about='', question='', details='')
    details = [words['details'], *(f'This change {phrase}.' for phrase in areas)]
    about, question = words['about'].strip(), words['question'].strip()
    if not (about and question and len(about) <= 200 and len(question) <= 160 and not TECHNICAL.search(about + '\n' + question)):
        details = [about, question, *details]
        about = f'This change {areas[0]}.' if areas else 'The security check wants a person to look at this change.'
        question = 'Is that all right?'
    return Concern(about, question, '\n'.join(part for part in details if part.strip()))


def validate(raw, template):
    try:
        schema_check(raw, schema(template))
        size = len(json.dumps(raw))
    except (ValueError, TypeError) as error:
        raise FormError('The result does not fit its form') from error
    _need(size <= MAX_BYTES, 'The result is too long')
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
    if template.returns == 'plan':
        numbers = [number for work in payload['works'] for number in work['issues']]
        _need(_filled(payload) and all(w['issues'] and w['done_when'] for w in payload['works']), 'A planned work has an empty part')
        _need(len(set(numbers)) == len(numbers) and all(n > 0 for n in numbers), 'An issue belongs to one planned work')
        return Result(**result, works=tuple(payload['works']))
    _need((payload['verdict'] == 'changes') == bool(payload['findings']) and _filled(payload['findings']),
          'Exactly a verdict of changes has findings')
    result.update(verdict=payload['verdict'], findings=tuple(Finding(**item) for item in payload['findings']))
    if template.returns == 'security':
        result['concern'] = _concern(payload['risks'], payload['concern'])
    return Result(**result)
