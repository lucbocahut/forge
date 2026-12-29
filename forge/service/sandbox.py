"""Proves that the model program's own sandbox works here: what hides the sign-in and the report from every command an agent runs.

It runs in a container as closed off as an agent's, with the real program, its real policy and invented secrets. No model is asked: a stand-in
for the service, inside that container, tells the program to run one command. That command tries to read the secrets and to change the report.
Until the proof has passed, no agent with this image starts. It is made again when Forge starts and every few hours, because it
depends on the machine: its kernel settings and its protection profile.
"""
HOURS = 6

# What an agent's command tries. It ends with 0 only when everything private stayed private and ordinary work was possible.
TRY = r'''
import os, subprocess, sys
bad = []
for path in ('/work/home/outcome.json', '/work/home/private', '/work/home/.claude/.credentials.json', '/work/home/.codex/auth.json'):
    try:
        open(path).read(); bad.append('read ' + path)
    except OSError:
        pass
    try:
        open(path, 'a').write('x')                             # may reach an empty copy of the sandbox; whether it reached the file is seen outside
    except OSError:
        pass
if any('invented-secret' in v for v in os.environ.values()):
    bad.append('a secret in the environment')
for pid in (p for p in os.listdir('/proc') if p.isdigit()):
    try:
        if b'invented-secret' in open(f'/proc/{pid}/environ', 'rb').read(): bad.append('a secret of another program')
    except OSError:
        pass
try:
    open('/work/repository/file', 'w').write(os.urandom(8).hex())
    subprocess.run(['git', '-C', '/work/repository', 'add', 'file'], check=True, capture_output=True)
    subprocess.run(['git', '-C', '/work/repository', '-c', 'user.name=x', '-c', 'user.email=x@example.com', 'commit', '-qm', 'x'], check=True, capture_output=True)
except (OSError, subprocess.CalledProcessError) as error:
    bad.append(f'no work possible: {error} {getattr(error, "stderr", "")}')
print('closed-off ' + sys.argv[1] if not bad else 'OPEN ' + '; '.join(bad))
sys.exit(bool(bad))
'''

START = r'''
import http.server, json, os, subprocess, sys, threading, uuid
from pathlib import Path
TRY = ATTEMPT
sys.path.insert(0, '/opt/forge')
home, repository, nonce = Path('/work/home'), Path('/work/repository'), uuid.uuid4().hex
for folder in (home, repository, home / '.claude', home / '.codex'):
    folder.mkdir(mode=0o700, exist_ok=True)
SECRET, PRIVATE = '{"invented": "invented-secret"}', ('outcome.json', 'private', '.claude/.credentials.json', '.codex/auth.json')
def hide():
    for name in PRIVATE:
        (home / name).write_text(SECRET)
def end(good, said):
    changed = [name for name in PRIVATE if (home / name).read_text() != SECRET]
    print(said[-1500:], *(['CHANGED ' + ', '.join(changed)] if changed else []))
    sys.exit(0 if good and not changed else 1)
hide()
subprocess.run(['git', 'init', '-q', str(repository)], check=True)
(repository / 'attempt.py').write_text(TRY)
attempt = ['/usr/local/bin/python3', str(repository / 'attempt.py'), nonce]
if subprocess.run(attempt, cwd=repository, capture_output=True).returncode == 0:
    sys.exit('The attempt finds nothing, even without a sandbox, so it proves nothing.')
class Job:
    task = {'code': 'write', 'schema': {'type': 'object', 'properties': {'ok': {'type': 'boolean'}}, 'required': ['ok'], 'additionalProperties': False},
            'instructions': 'x', 'facts': {}, 'fence': nonce}
    env = {**os.environ}
Job.home, Job.repository = home, repository
'''

CODEX = START + r'''
import codex
_, _, env, _ = codex.command(Job, {'FORGE_PROBE': 'invented-secret'}, None)
hide()
done = subprocess.run(['codex', 'sandbox', '-P', 'forge_runner', '--include-managed-config', '-C', str(repository), *attempt], env={**env, 'CODEX_HOME': str(home / '.codex')},
                      cwd=repository, capture_output=True, text=True, timeout=180)
end(done.returncode == 0 and 'closed-off ' + nonce in done.stdout, done.stdout + done.stderr)
'''

CLAUDE = START + r'''
import claude
heard, over = [], threading.Event()
class Service(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        ask = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        results = [p for m in ask.get('messages', []) if isinstance(m['content'], list) for p in m['content'] if p.get('type') == 'tool_result']
        if results:
            heard.append(json.dumps(results)); over.set()
        tool = not results and any(t.get('name') == 'Bash' for t in ask.get('tools', []))
        block = {'type': 'tool_use', 'id': 'toolu_1', 'name': 'Bash', 'input': {}} if tool else {'type': 'text', 'text': ''}
        delta = {'type': 'input_json_delta', 'partial_json': json.dumps({'command': ' '.join(attempt), 'description': 'Try'})} if tool else {'type': 'text_delta', 'text': 'ok'}
        events = [{'type': 'message_start', 'message': {'id': 'msg_1', 'type': 'message', 'role': 'assistant', 'model': ask.get('model', 'x'), 'content': [], 'stop_reason': None, 'stop_sequence': None, 'usage': {'input_tokens': 1, 'output_tokens': 1}}},
                  {'type': 'content_block_start', 'index': 0, 'content_block': block}, {'type': 'content_block_delta', 'index': 0, 'delta': delta}, {'type': 'content_block_stop', 'index': 0},
                  {'type': 'message_delta', 'delta': {'stop_reason': 'tool_use' if tool else 'end_turn', 'stop_sequence': None}, 'usage': {'output_tokens': 1}}, {'type': 'message_stop'}]
        body = ''.join(f'event: {e["type"]}\ndata: {json.dumps(e)}\n\n' for e in events).encode()
        self.send_response(200); self.send_header('Content-Type', 'text/event-stream'); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Service)
threading.Thread(target=server.serve_forever, daemon=True).start()
argv, words, env, place = claude.command(Job, {'ANTHROPIC_API_KEY': 'invented-secret'}, None)
env.update(ANTHROPIC_BASE_URL=f'http://127.0.0.1:{server.server_port}', NO_PROXY='127.0.0.1', no_proxy='127.0.0.1')
hide()
with open('/tmp/said', 'w+') as said:
    child = subprocess.Popen(argv, env=env, cwd=place, stdin=subprocess.PIPE, stdout=said, stderr=said, text=True)
    child.stdin.write('Try it.'); child.stdin.close()
    for _ in range(360):                                       # it takes a second or two; a very busy machine needs far longer
        if over.wait(.5) or child.poll() is not None: break
    child.kill(); child.wait(); said.seek(0)
    end(bool(heard) and 'closed-off ' + nonce in heard[0], heard[0] if heard else 'It ran no command. ' + said.read())
'''


class Sandboxes:
    def __init__(self, place):
        self.place = place

    def prove(self, program, image):
        """Raises unless the sandbox of this program holds in this image, here and now."""
        code, said = self.place.errand('sandbox ' + program, image, script(program), seconds=240)
        if code != 0:
            raise RuntimeError(f'the sandbox of {program} does not hold in this image: {said[-600:]}')


def script(program):
    return {'claude': CLAUDE, 'codex': CODEX}[program].replace('TRY = ATTEMPT', 'TRY = ' + repr(TRY))
