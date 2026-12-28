"""Kinds of worker, read from forge/templates/*.toml, and what each one is handed."""
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import re
import tomllib

from . import forms
from .types import RETURNS, Missing, Template

DIRECTORY = Path(__file__).resolve().parents[1] / 'templates'
CHECKOUT = '/work/repository'
SERVICES = ('mongodb', 'postgres', 'redis')
GETS = ('issues', 'work', 'change', 'findings', 'test_results')
MAX_JOB = 300  # One or two sentences. Anything longer belongs in a field, a tool or a check.
REQUIREMENT = re.compile(r'([a-z][a-z0-9_-]*)(?:>=([0-9]+(?:\.[0-9]+)*))?\Z')

# The most a file may ask for, by what the worker returns. Only code widens this.
CEILING = {
    'change': dict(code=('write',), network=('none', 'packages'), services=SERVICES, model=('any', 'other'), minutes=50),
    'verdict': dict(code=('read',), network=('none', 'packages'), services=SERVICES, model=('other',), minutes=50),
    'security': dict(code=('read',), network=('none', 'packages'), services=(), model=('other',), minutes=50),
    'plan': dict(code=('read',), network=('none',), services=(), model=('any', 'other'), minutes=50),
}
LISTS = ('gets', 'tools', 'services')


class TemplateError(ValueError):
    pass


def parse(raw, stem):
    try:
        value = tomllib.loads(raw.decode())
    except ValueError as error:
        raise TemplateError(f'{stem}: not readable as TOML') from error
    fields = set(Template.__dataclass_fields__) - {'hash'}
    if set(value) != fields:
        raise TemplateError(f'{stem}: unknown or missing fields: {", ".join(sorted(set(value) ^ fields))}')
    for key, item in value.items():
        if key in LISTS:
            good = isinstance(item, list) and all(isinstance(v, str) for v in item) and len(set(item)) == len(item)
        else:
            good = type(item) is int if key == 'minutes' else isinstance(item, str) and bool(item.strip())
        if not good:
            raise TemplateError(f'{stem}: {key} has the wrong form')
    if value['name'] != stem or len(value['job']) > MAX_JOB or value['returns'] not in RETURNS:
        raise TemplateError(f'{stem}: name, job or returns is not allowed')
    if not all(REQUIREMENT.match(tool) for tool in value['tools']) or set(value['gets']) - set(GETS):
        raise TemplateError(f'{stem}: tools or gets is not allowed')
    ceiling = CEILING[value['returns']]
    above = [key for key in ('code', 'network', 'model') if value[key] not in ceiling[key]]
    above += ['services'] if set(value['services']) - set(ceiling['services']) else []
    above += ['minutes'] if not 1 <= value['minutes'] <= ceiling['minutes'] else []
    if above:
        raise TemplateError(f'{stem}: asks for more than a {value["returns"]} worker may have: {", ".join(above)}')
    value.update({key: tuple(value[key]) for key in LISTS})
    return Template(**value, hash=hashlib.sha256(raw).hexdigest())


def load(directory=DIRECTORY):
    return tuple(parse(path.read_bytes(), path.stem) for path in sorted(Path(directory).glob('*.toml')))


def _version(text):
    parts = [int(part) for part in (text or '0').split('.')]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def _declares(template, need):
    match = REQUIREMENT.match(need)
    if not match:
        return False
    name, wanted = match.groups()
    declared = {m[1]: m[2] for m in map(REQUIREMENT.match, template.tools)}
    return (name in template.services and wanted is None
            or name in declared and _version(declared[name]) >= _version(wanted))


def match(needs, templates):
    """Every template that has all the needs, narrowest access first. A Mac is a check, not a worker."""
    needs = [need for need in needs if need != 'mac']
    found = [t for t in templates if all(_declares(t, need) for need in needs)]
    return tuple(sorted(found, key=lambda t: (t.code == 'write', t.network == 'packages', len(t.services), t.minutes, t.name)))


def image_facts(text):
    """The tools manifest the image build recorded (deploy/runner/tools_manifest.py)."""
    facts = json.loads(text)
    if (not isinstance(facts, dict) or facts.get('version') != 1
            or any(not isinstance(facts.get(key), dict) or not all(
                isinstance(v, str) and re.fullmatch(r'[0-9]+(?:\.[0-9]+)*', v) for v in facts[key].values())
                for key in ('tools', 'services', 'providers'))):
        raise ValueError('The worker image has no usable tools manifest')
    return facts


def preflight(template, provider, facts):
    """What the image lacks for this template, before anything starts. Empty means ready."""
    missing = []
    for tool in template.tools:
        name, wanted = REQUIREMENT.match(tool).groups()
        found = facts['tools'].get(name)
        if found is None or _version(found) < _version(wanted):
            missing.append(Missing('tool', tool, f'The image has {found}.' if found else 'The image does not have it.'))
    missing += [Missing('service', name, 'The image does not have it.')
                for name in template.services if name not in facts['services']]
    if provider not in facts['providers']:
        missing.append(Missing('tool', provider, 'The image does not have it.'))
    return tuple(missing)


def _of(run, templates):
    for template in load() if templates is None else templates:
        if (template.name, template.hash) == (run.template, run.template_hash):
            return template
    raise TemplateError(f'{run.template}: the version this run was given is not loaded')


def assignment(work, run, findings=(), test_results=(), templates=None):
    """The JSON a worker gets: the Work itself. `test_results` are Checks on the run's commit."""
    template = _of(run, templates)
    if run.work_id != work.id or run.scope_hash != work.scope_hash:
        raise ValueError('The run belongs to another work or scope')
    if any(check.commit_oid != run.input_oid for check in test_results):
        raise ValueError('Test results are for another commit')
    gets, value = template.gets, {}
    if 'work' in gets:
        value.update(goal=work.goal, done_when=list(work.done_when))
    if 'work' in gets or 'issues' in gets:
        value['issues'] = [dict(number=i.number, title=i.title, text=i.body) for i in work.issues]
    value.update(checkout=CHECKOUT, commit=run.input_oid)
    if 'change' in gets:
        value['base'] = run.base_oid
    if 'findings' in gets and findings:
        value['findings'] = [asdict(finding) for finding in findings]
    if 'test_results' in gets and test_results:
        value['test_results'] = [dict(name=c.name, verdict=c.verdict, findings=[asdict(f) for f in c.findings])
                                 for c in test_results]
    if 'work' in gets and 'mac' in work.needs:
        value['tested_separately'] = ['mac']
    if template.services:
        value['services'] = dict(names=list(template.services), run_with='forge-services COMMAND')
    value['minutes'] = run.minutes_reserved
    return value


def launch(work, run, findings=(), test_results=(), templates=None):
    """What the harness needs to run a template. Only `prompt` and `result_schema` reach the model."""
    template = _of(run, templates)
    given = assignment(work, run, findings, test_results, templates)
    return dict(id=run.id, repo=work.repository, repo_id=work.repository_id, publisher='forge-' + template.name,
                branch=work.branch or 'work', input_oid=run.input_oid, provider=run.provider, model=run.model,
                template=dict(name=template.name, hash=template.hash, code=template.code, returns=template.returns),
                environment=dict(services=list(template.services)),
                prompt=template.job + '\n' + json.dumps(given, ensure_ascii=False), result_schema=forms.schema(template))
