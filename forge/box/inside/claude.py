"""Claude Code in a session. Its policy file (claude-policy.json) belongs to the image; without its sandbox it does not start."""
import json
from pathlib import Path
import re
import shutil
import uuid

TOOLS = {'phone': '/opt/forge/phone.py', 'mac': '/opt/forge/workshop.py'}       # the policy allows exactly these
CONTROL = Path('/opt/forge/claude-control')      # an empty folder of the image, so no settings of a repository are read
READ, WRITE = 'Bash,Read,Glob,Grep', 'Bash,Read,Edit,Write,Glob,Grep'


def talks(job):
    return job.home / '.claude/projects' / re.sub('[^A-Za-z0-9]', '-', str(CONTROL))


def command(job, secret, kept):
    task, tools = job.task, WRITE if job.task.get('code') == 'write' else READ
    login = secret.pop('login', None)
    if login is not None:
        path = job.home / '.claude/.credentials.json'
        path.parent.mkdir(mode=0o700, exist_ok=True)
        path.touch(0o600)
        path.write_text(json.dumps(login))
    # Its sandbox lays a device over this name in every command. Git would see a file that nobody made, and `git add -A` would fail on it.
    ignored = job.repository / '.git/info/exclude'
    if ignored.is_file():
        with ignored.open('a') as stream:
            stream.write('\n/.mcp.json\n')
    env = {**job.env, **secret, 'CLAUDE_CODE_SUBPROCESS_ENV_SCRUB': '1', 'DISABLE_AUTOUPDATER': '1', 'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1',
           'PATH': '/opt/forge/claude-tools:' + job.env['PATH']}
    more = {name: {'type': 'stdio', 'command': '/usr/local/bin/python3', 'args': ['-I', file]} for name, file in TOOLS.items() if task.get(name)}
    argv = ['claude', '-p', '--output-format', 'stream-json', '--verbose', '--json-schema', json.dumps(task['schema']), '--setting-sources', '',
            '--strict-mcp-config', '--mcp-config', json.dumps({'mcpServers': more}), '--tools', tools, '--allowedTools', tools + ''.join(',mcp__' + name for name in more), '--permission-mode', 'acceptEdits',
            '--add-dir', str(job.repository), '--append-system-prompt', task['instructions']]
    argv += ['--resume', kept] if kept else ['--session-id', str(uuid.uuid5(uuid.NAMESPACE_URL, 'forge:' + task['fence']))]
    if task.get('model'):
        argv += ['--model', task['model']]
    return argv, json.dumps(task['facts'], ensure_ascii=False), env, CONTROL


def events(tail):
    for line in tail.splitlines():
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            yield value


def outcome(job, code, tail):
    last = next((e for e in reversed(list(events(tail))) if e.get('type') == 'result'), {})
    return {**ending(code, last), 'tokens': tokens(last)}


def tokens(last):
    """All it read, and how much of that came from the cache. Claude counts the three kinds apart."""
    use = last.get('usage')
    if not isinstance(use, dict):
        return None
    fresh, made, cached = (use.get(k) or 0 for k in ('input_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens'))
    return {'in': fresh + made + cached, 'cached': cached, 'out': use.get('output_tokens') or 0}


def ending(code, last):
    if not code and not last.get('is_error') and isinstance(last.get('structured_output'), dict):
        return {'status': 'ok', 'answer': last['structured_output']}
    status = last.get('api_error_status')          # a number of the program itself, never words of the model
    if last.get('is_error') and type(status) is int:
        why = 'signed out' if status in (401, 403) else 'limit' if status == 429 else 'busy'
        after = last.get('retry_after')
        return {'status': 'refused', 'why': why, **({'seconds': min(18000, max(60, after))} if type(after) in (int, float) else {})}
    return {'status': 'failed', 'why': 'Claude Code ended without a usable answer.'}


def conversation(job):
    found = sorted(talks(job).glob('*.jsonl'), key=lambda p: p.stat().st_mtime)
    if not found:
        return None
    shutil.copyfile(found[-1], job.home / 'conversation')
    return found[-1].stem


def restore(job, source):
    name = str(uuid.UUID(job.task['conversation']))
    talks(job).mkdir(mode=0o700, parents=True, exist_ok=True)
    shutil.copyfile(source, talks(job) / (name + '.jsonl'))
    return name
