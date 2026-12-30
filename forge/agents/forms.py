"""The answer an agent hands in. One strict form for each kind of agent, checked by code on both sides."""
import json
import unicodedata

LIMIT = 64 * 1024
TEXT = {'type': 'string'}
WHOLE = {'type': 'integer'}
YES = {'type': 'boolean'}
TYPES = {'object': dict, 'array': list, 'string': str, 'integer': int, 'boolean': bool, 'null': type(None)}


def form(**fields):
    return {'type': 'object', 'properties': fields, 'required': list(fields), 'additionalProperties': False}


def many(item):
    return {'type': 'array', 'items': item}


def maybe(*kinds):
    return {'anyOf': [*kinds, {'type': 'null'}]}


# What comes back from each kind of agent, as `result`: the runner and the engine read that name. The commits themselves travel beside the answer, and the runner checks them.
RESULTS = {
    'builder': form(title=TEXT, changes=many(TEXT), how_tested=TEXT),
    'inspector': form(passed=YES, findings=many(form(where=TEXT, problem=TEXT, happens_when=TEXT, breaks={'type': 'string', 'enum': ['issue', 'standard', 'use']})), earlier=many(form(finding=WHOLE, repaired=YES)), advice=many(form(where=TEXT, text=TEXT)), looked_at=many(TEXT)),
    'deployer': form(commit=TEXT, where=TEXT, how_checked=TEXT),
    'watch': form(found=many(form(key=TEXT, title=TEXT, urgent=YES, break_in=YES))),
    # As `done_manage` in forge/engine/reports.py reads it. `after` is a place in `works`, counted from 0, or work that is already there.
    'manager': form(
        works=many(form(title=TEXT, why=TEXT, issues=many(WHOLE), checks=many(TEXT), needs=many(TEXT), wish=maybe(TEXT), urgent=YES,
                        after=maybe(WHOLE, form(work=WHOLE)), final=YES, permit=maybe(WHOLE))),
        ask=many(form(number=WHOLE, text=TEXT, why=TEXT, options=many(form(text=TEXT, then=TEXT, allows=YES)), advice=WHOLE, final=YES)),
        drop=many(WHOLE), go_on=many(form(work=WHOLE, why=TEXT, wish=maybe(TEXT), needs=many(TEXT), lacks=maybe(TEXT))), because=many(form(work=WHOLE, text=TEXT)), judged=many(form(finding=WHOLE, word={'type': 'string', 'enum': ['right', 'more than asked', 'wrong', 'unclear']})), leave_out=many(form(work=WHOLE, check=TEXT, why=TEXT)), overrule=many(form(work=WHOLE, check=TEXT, why=TEXT)), nothing=many(WHOLE)),
}


def schema(kind):
    return form(outcome={'type': 'string', 'enum': ['done', 'blocked', 'failed', *(['waits'] if kind == 'builder' else [])]}, summary=TEXT,
                missing=many(form(kind={'type': 'string', 'enum': ['tool', 'service', 'access', 'answer']}, name=TEXT, why=TEXT)),
                why=maybe(TEXT), result=maybe(RESULTS[kind]))


class Wrong(ValueError):
    pass


def fits(value, rule, where='answer'):
    if 'anyOf' in rule:
        if value is None:
            return
        rule = next((r for r in rule['anyOf'] if type(value) is TYPES[r['type']]), rule['anyOf'][0])
    of = TYPES[rule['type']]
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


def full(value, where='result'):
    """The engine takes no empty text. Only a reason or a consequence may be left out."""
    for name, x in value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ():
        if isinstance(x, str) and not x.strip() and name not in ('why', 'then'):
            raise Wrong(f'{where}.{name} is empty')
        full(x, f'{where}.{name}')


def plan(result):
    works = result['works']
    for place, x in enumerate(works):
        if not x['issues']:
            raise Wrong('work without an issue')
        if type(x['after']) is int and (not 0 <= x['after'] < len(works) or x['after'] == place):
            raise Wrong('after is the place of other work in this list, counted from 0')
        if x['final'] != (x['permit'] is not None):
            raise Wrong('exactly a final step has the question that allowed it')
    if any(not x['text'].strip() for x in result['because']):
        raise Wrong('because needs words')
    for x in result['ask']:
        if not 2 <= len(x['options']) <= 3 or not 0 <= x['advice'] < len(x['options']):
            raise Wrong('a question has two or three answers, and advice is the place of one, counted from 0')
        if x['final'] != any(o['allows'] for o in x['options']):
            raise Wrong('exactly a question about a final step has an answer that allows it')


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
    answer = clean(answer)
    outcome, result = answer['outcome'], answer['result']
    if not answer['summary'].strip():
        raise Wrong('the summary is empty')
    if (outcome == 'blocked') != bool(answer['missing']):
        raise Wrong('exactly a blocked answer says what is missing')
    if (outcome == 'failed') != bool(answer['why']):
        raise Wrong('exactly a failed answer says why')
    if (outcome == 'done') != (result is not None):
        raise Wrong('exactly a finished answer has a result')
    if kind == 'builder' and result and not result['changes']:
        raise Wrong('a report without changes')
    if kind == 'inspector' and result:
        if result['passed'] != (not result['findings']):
            raise Wrong('passed is true exactly when there are no findings')
        if not result['looked_at']:
            raise Wrong('nothing was looked at')
    if kind == 'deployer' and result and commit and result['commit'] != commit:
        raise Wrong('something else is live than what was asked')
    if result:
        full(result)
    if kind == 'manager' and result:
        plan(result)
    return answer
