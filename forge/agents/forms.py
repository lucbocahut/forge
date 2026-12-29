"""The answer an agent hands in. One strict form for each kind of agent, checked by code on both sides."""
import json
import unicodedata

LIMIT = 64 * 1024
TEXT = {'type': 'string'}
WHOLE = {'type': 'integer'}
YES = {'type': 'boolean'}


def form(**fields):
    return {'type': 'object', 'properties': fields, 'required': list(fields), 'additionalProperties': False}


def many(item):
    return {'type': 'array', 'items': item}


def maybe(kind):
    return {'anyOf': [kind, {'type': 'null'}]}


# What comes back from each kind of agent. The commits themselves travel beside the answer, and the runner checks them.
RESULTS = {
    'builder': ('report', form(title=TEXT, changes=many(TEXT), how_tested=TEXT)),
    'inspector': ('verdict', form(passed=YES, findings=many(form(where=TEXT, problem=TEXT, happens_when=TEXT)), looked_at=many(TEXT))),
    'deployer': ('live', form(commit=TEXT, where=TEXT, how_checked=TEXT)),
    # The first three decisions. The rest follow with the manager itself.
    'manager': ('decisions', form(
        make=many(form(ref=TEXT, title=TEXT, goal=TEXT, done_when=many(TEXT), why=TEXT, issues=many(WHOLE),
                       after=maybe(TEXT), builder=TEXT, builder_why=TEXT)),
        close=many(form(issue=WHOLE, same_as=WHOLE, why=TEXT)),
        ask=many(form(issue=WHOLE, question=TEXT, answers=many(TEXT), why_no_agent=TEXT)),
        says=TEXT)),
}


def schema(kind):
    name, payload = RESULTS[kind]
    return form(outcome={'type': 'string', 'enum': ['done', 'blocked', 'failed']}, summary=TEXT,
                missing=many(form(kind={'type': 'string', 'enum': ['tool', 'service', 'access', 'answer']}, name=TEXT, why=TEXT)),
                why=maybe(TEXT), **{name: maybe(payload)})


class Wrong(ValueError):
    pass


def fits(value, rule, where='answer'):
    if 'anyOf' in rule:
        if value is None:
            return
        rule = rule['anyOf'][0]
    of = {'object': dict, 'array': list, 'string': str, 'integer': int, 'boolean': bool}[rule['type']]
    if type(value) is not of:
        raise Wrong(f'{where} must be of type {rule["type"]}')
    if of is dict:
        if set(value) != set(rule['properties']):
            different = sorted(set(value) ^ set(rule['properties']))
            raise Wrong(f'{where} has missing or unknown fields: {", ".join(different)[:200]}')
        for name, inner in rule['properties'].items():
            fits(value[name], inner, f'{where}.{name}')
    elif of is list:
        for index, item in enumerate(value):
            fits(item, rule['items'], f'{where}[{index}]')
    elif 'enum' in rule and value not in rule['enum']:
        raise Wrong(f'{where} must be one of {", ".join(rule["enum"])}')


def clean(value):
    """Hidden characters can change what a person sees; they never belong in an answer."""
    if isinstance(value, str):
        return ''.join(c for c in value if c in '\n\t' or unicodedata.category(c) not in ('Cc', 'Cf', 'Co', 'Cs'))
    if isinstance(value, list):
        return [clean(x) for x in value]
    return {name: clean(x) for name, x in value.items()} if isinstance(value, dict) else value


def once(pairs):
    if len({name for name, _ in pairs}) != len(pairs):
        raise Wrong('a field is there twice')
    return dict(pairs)


def check(kind, raw, commit=None):
    """The answer as a dictionary, or Wrong with one reason. `raw` is what came out of the agent, untrusted."""
    raw = raw if isinstance(raw, bytes) else raw.encode()
    if len(raw) > LIMIT:
        raise Wrong('the answer is larger than 64 KB')
    try:
        answer = json.loads(raw, object_pairs_hook=once)
    except (ValueError, RecursionError) as error:
        if isinstance(error, Wrong):
            raise
        raise Wrong('the answer is not valid JSON') from None
    fits(answer, schema(kind))
    answer, name = clean(answer), RESULTS[kind][0]
    outcome, payload = answer['outcome'], answer[name]
    if not answer['summary'].strip():
        raise Wrong('the summary is empty')
    if (outcome == 'blocked') != bool(answer['missing']):
        raise Wrong('exactly a blocked answer says what is missing')
    if (outcome == 'failed') != bool(answer['why']):
        raise Wrong('exactly a failed answer says why')
    if (outcome == 'done') != (payload is not None):
        raise Wrong(f'exactly a finished answer has its {name}')
    if name == 'report' and payload and not payload['changes']:
        raise Wrong('a report without changes')
    if name == 'verdict' and payload:
        if payload['passed'] != (not payload['findings']):
            raise Wrong('passed is true exactly when there are no findings')
        if not payload['looked_at']:
            raise Wrong('nothing was looked at')
    if name == 'live' and payload and commit and payload['commit'] != commit:
        raise Wrong('something else is live than what was asked')
    return answer
