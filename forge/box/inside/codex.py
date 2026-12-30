"""Codex in a session. Its policy file (codex-policy.toml) belongs to the image and hides the login from every command it runs."""
import json
import re
import shutil
import uuid

PUBLIC = ('NO_PROXY', 'no_proxy', 'HTTP_PROXY', 'HTTPS_PROXY', 'npm_config_registry', 'PIP_INDEX_URL', 'PIP_TRUSTED_HOST')

# Codex runs its tools from small scripts and does not list these ones there by itself.
PHONE = '''

The tools of `phone` are in `exec`: `tools.mcp__phone__look({})`, `tap({x, y})`, `hold({x, y})`, `swipe({x, y, tox, toy})`, `type({text})`, `erase({})`, `back({})`, `restart({})`, `dark({})`, `large_text({on})`, all with the same beginning `mcp__phone__`. You see the picture only when you pass it on:
const r = await tools.mcp__phone__look({}); for (const c of r.content) c.type === "image" ? image(c) : text(c.text)'''
MAC = '''

The tools of `mac` are in `exec`: `tools.mcp__mac__build({})`, `test({only: ["AppTests/LoginTests"]})`, `open({})`, `wait({})`, and for the open app `look({})`, `tap({x, y})`, `hold({x, y})`, `swipe({x, y, tox, toy})`, `type({text})`, `erase({})`, `back({})`, `restart({})`, `dark({})`, `large_text({on})`, all with the same beginning. You see the answer only when you pass it on:
const r = await tools.mcp__mac__build({}); for (const c of r.content) c.type === "image" ? image(c) : text(c.text)'''
TOOLS = {'phone': (PHONE, '/opt/forge/phone.py'), 'mac': (MAC, '/opt/forge/workshop.py')}       # the policy allows exactly these


def command(job, secret, kept):
    task, client = job.task, job.home / '.codex'
    more = {name: x for name, x in TOOLS.items() if task.get(name)}
    client.mkdir(mode=0o700, exist_ok=True)
    login = secret.pop('login', None)
    if login is not None:
        (client / 'auth.json').touch(0o600)
        (client / 'auth.json').write_text(json.dumps(login))
    tools = {**{k: v for k, v in job.env.items() if k in PUBLIC or k.startswith('GIT_') or k in task.get('environment', {})},
             'PATH': job.env['PATH'], 'HOME': '/tmp'}
    config = ['developer_instructions = ' + json.dumps(task['instructions'] + ''.join(text for text, _ in more.values()), ensure_ascii=False), 'default_permissions = "forge_runner"',
              'approval_policy = "never"', 'web_search = "disabled"', 'cli_auth_credentials_store = "file"',
              '[shell_environment_policy]', 'inherit = "none"', '[shell_environment_policy.set]', *(f'{k} = {json.dumps(v)}' for k, v in tools.items())]
    for name, (_, file) in more.items():                   # it has to wait for the slowest action
        config += [f'[mcp_servers.{name}]', 'command = "/usr/local/bin/python3"', f'args = ["-I", "{file}"]', 'required = true', 'tool_timeout_sec = 120', 'default_tools_approval_mode = "approve"']
    (client / 'config.toml').write_text('\n'.join(config) + '\n')
    (job.home / 'schema.json').write_text(json.dumps(task['schema']))
    argv = ['codex', '-a', 'never', 'exec', *(['resume'] if kept else ['--cd', str(job.repository)]), '--json', '--output-last-message', str(job.home / 'answer.json'),
            '--output-schema', str(job.home / 'schema.json'), *(['--model', task['model']] if task.get('model') else []), *([kept] if kept else []), '-']
    return argv, json.dumps(task['facts'], ensure_ascii=False), {**job.env, **secret}, job.repository


def outcome(job, code, tail):
    kinds, use = [], None
    for line in tail.splitlines():
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict) and value.get('type') in ('turn.failed', 'turn.completed'):
            kinds.append(value['type'])
            use = value.get('usage') or use
    tokens = {'in': use.get('input_tokens') or 0, 'cached': use.get('cached_input_tokens') or 0, 'out': use.get('output_tokens') or 0} if isinstance(use, dict) else None
    return {**ending(job, code, kinds), 'tokens': tokens}


def ending(job, code, kinds):
    if kinds and kinds[-1] == 'turn.failed':          # it does not say in a fixed form whether it was the login, a limit or the service
        return {'status': 'refused', 'why': 'busy'}
    try:
        answer = json.loads((job.home / 'answer.json').read_text())
    except (OSError, ValueError):
        answer = None
    if code or not isinstance(answer, dict):
        return {'status': 'failed', 'why': 'Codex ended without a usable answer.'}
    return {'status': 'ok', 'answer': answer}


def conversation(job):
    found = sorted((job.home / '.codex/sessions').rglob('rollout-*.jsonl'), key=lambda p: p.stat().st_mtime)
    name = found and re.search(r'([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\.jsonl$', found[-1].name)
    if not name:
        return None
    shutil.copyfile(found[-1], job.home / 'conversation')
    return name[1]


def restore(job, source):
    """Codex finds a conversation by its number in the file name, in the folder of any day."""
    name = str(uuid.UUID(job.task['conversation']))
    folder = job.home / '.codex/sessions/2000/01/01'
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    shutil.copyfile(source, folder / f'rollout-2000-01-01T00-00-00-{name}.jsonl')
    return name
