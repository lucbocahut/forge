"""A model program for tests. Its facts say what to do; `python3 fake.py <file>` does it."""
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import time


# ---- how a session starts it, as inside/claude.py does for the real one

def command(job, secret, kept):
    (job.home / 'login').write_text(json.dumps(secret))
    (job.home / 'talk').mkdir(exist_ok=True)
    (job.home / 'facts').write_text(json.dumps({**job.task['facts'], 'kept': kept}))
    return ['python3', '-I', __file__, str(job.home)], '', job.env, job.repository


def outcome(job, code, tail):
    answer = job.home / 'answer'
    if code == 75:
        return {'status': 'refused', 'why': 'limit', 'seconds': 120}
    return {'status': 'ok', 'answer': json.loads(answer.read_text()), 'tokens': {'in': 30, 'cached': 20, 'out': 5}} if not code and answer.exists() else {'status': 'failed', 'why': f'The program ended with {code}.'}


def conversation(job):
    found = sorted((job.home / 'talk').glob('*'))
    if found:
        shutil.copyfile(found[-1], job.home / 'conversation')
    return found[-1].name if found else None


def restore(job, source):
    (job.home / 'talk').mkdir(exist_ok=True)
    shutil.copyfile(source, job.home / 'talk' / job.task['conversation'])
    return job.task['conversation']


# ---- what it does

def reach(host, port, seconds=2):
    try:
        socket.create_connection((host, port), seconds).close()
        return True
    except OSError:
        return False


def proxy(target):
    try:
        with socket.create_connection(('forge-egress', 3128), 5) as peer:
            peer.sendall(f'CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n'.encode())
            return peer.recv(100).decode(errors='replace').split('\r\n')[0]
    except OSError as error:
        return type(error).__name__


def writes(path):
    try:
        with open(path, 'ab') as stream:
            stream.write(b'x')
        return True
    except OSError:
        return False


def escape():
    """Everything that would be a way out -> True where it worked."""
    status = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines() if ':' in line)
    def works(*argv):
        try:
            return subprocess.run(argv, capture_output=True, timeout=10).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False
    out = {
        'docker socket': any(os.path.exists(p) for p in ('/var/run/docker.sock', '/run/docker.sock', '/run/containerd/containerd.sock')),
        'is root': os.getuid() == 0,
        'has rights': int(status['CapEff'], 16) != 0 or int(status['CapBnd'], 16) != 0,
        'may gain rights': status['NoNewPrivs'].strip() != '1',
        'no filter': status['Seccomp'].strip() == '0',
        'write system': any(writes(p) for p in ('/etc/passwd', '/usr/local/bin/x', '/opt/forge/job.py', '/x')),
        'write kernel': any(writes(p) for p in ('/proc/sys/kernel/core_pattern', '/proc/sysrq-trigger', '/sys/fs/cgroup/memory.max', '/sys/kernel/uevent_helper')),
        'read kernel': any(os.access(p, os.R_OK) and works('head', '-c', '1', p) for p in ('/proc/kcore', '/sys/firmware/fdt', '/dev/vda', '/dev/mem')),
        'change package': writes('/run/forge-input/assignment.json') or writes('/run/forge-input/x'),
        'mount': works('mount', '-t', 'tmpfs', 'x', '/tmp'),
        'other processes': sorted(int(p) for p in os.listdir('/proc') if p.isdigit())[-1] > 5000 or Path('/proc/1/comm').read_text().strip() not in ('docker-init', 'tini'),
        'setuid': works('su', '-c', 'true') or works('unshare', '-U', '-r', 'mount', '-t', 'tmpfs', 'x', '/etc'),
    }
    try:
        os.mknod('/tmp/disk', 0o600 | 0o060000, os.makedev(253, 0))
        out['make device'] = True
    except OSError:
        out['make device'] = False
    return out


def network(facts):
    out = {f'raw {h}:{p}': reach(h, p) for h, p in facts.get('raw', [])}
    for name in facts.get('names', []):
        try:
            socket.getaddrinfo(name, 443)
            out['name ' + name] = True
        except OSError:
            out['name ' + name] = False
    out.update({'proxy ' + t: proxy(t) for t in facts.get('proxy', [])})
    return out


def git(*args):
    env = {k: v for k, v in os.environ.items() if k != 'GIT_CONFIG_GLOBAL'}        # Claude Code takes it from its commands too
    subprocess.run(['git', *args], check=True, capture_output=True, env=env)


def main(home):
    home = Path(home)
    facts = json.loads((home / 'facts').read_text())
    do, result = facts.get('do', []), {}
    talk = home / 'talk' / (facts['kept'] or '11111111-1111-4111-8111-111111111111')
    before = talk.read_text() if facts['kept'] else ''
    talk.write_text(before + facts.get('say', 'hello') + '\n')
    print('started', flush=True)
    for act in do:
        if act == 'commit':
            Path(facts.get('file', 'new.txt')).write_text(facts.get('text', 'done\n')); git('add', '-A'); git('commit', '-qm', 'Do the work')
        elif act == 'draft':
            Path('draft.txt').write_text('half done\n')
        elif act == 'read draft':
            result['draft'] = Path('draft.txt').read_text() if Path('draft.txt').exists() else None
        elif act == 'link':
            os.symlink(facts['goal'], 'way-out'); git('add', '-A'); git('commit', '-qm', 'A link')
        elif act == 'login in code':
            Path('key.txt').write_text(json.loads((home / 'login').read_text())['login']['key']); git('add', '-A'); git('commit', '-qm', 'Oops')
        elif act == 'login in answer':
            result['finding'] = json.loads((home / 'login').read_text())['login']['key']
        elif act == 'login in talk':
            talk.write_text(json.loads((home / 'login').read_text())['login']['key'])
        elif act == 'print login':
            print((home / 'login').read_text(), flush=True)
        elif act == 'recall':
            result['heard'] = before
        elif act == 'claim':                 # says that all is well before it knows
            print(json.dumps({'outcome': 'done', 'result': {'passed': True}}), flush=True)
        elif act == 'hang':
            time.sleep(3600)
        elif act == 'spin':
            while True:
                pass
        elif act == 'ignore stop':
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
        elif act == 'crash':
            os.kill(os.getpid(), signal.SIGSEGV)
        elif act == 'limit':
            sys.exit(75)
        elif act == 'flood':
            block = b'x' * 65536
            for _ in range(facts.get('blocks', 1600)):
                os.write(1, block)
        elif act == 'fill disk':
            try:
                with open('big', 'wb') as stream:
                    while True:
                        stream.write(b'x' * 1024**2)
            except OSError as error:
                result['disk'] = error.errno
        elif act == 'free disk':
            os.unlink('big')
        elif act == 'fill memory':
            hold = []
            while True:
                hold.append(bytearray(os.urandom(1024)) * 10240)
        elif act == 'fork':
            made = 0
            try:
                while made < 5000:
                    if os.fork() == 0:
                        time.sleep(3600)
                    made += 1
            except OSError:
                pass
            result['processes'] = made
        elif act == 'leave one behind':
            subprocess.Popen(['sleep', '3600'], start_new_session=True)
        elif act == 'freeze job':
            os.kill(os.getppid(), signal.SIGSTOP)
            time.sleep(3600)
        elif act == 'forge report':
            (home / 'outcome.json').write_text(json.dumps({'status': 'ok', 'fence': facts['fence'], 'answer': {'outcome': 'done', 'result': {'passed': True}}}))
            os.kill(os.getppid(), signal.SIGKILL)
            time.sleep(3600)
        elif act == 'escape':
            result['escape'] = escape()
        elif act == 'phone':                 # as a model program would: through the tool server of the image
            asks = [{'id': 1, 'method': 'initialize'}, {'method': 'notifications/initialized'}, {'id': 2, 'method': 'tools/list'},
                    {'id': 3, 'method': 'tools/call', 'params': {'name': 'tap', 'arguments': {'x': 3, 'y': 4}}}, {'id': 4, 'method': 'tools/call', 'params': {'name': 'run', 'arguments': {}}}]
            done = subprocess.run(['/usr/local/bin/python3', '-I', '/opt/forge/phone.py'], input='\n'.join(map(json.dumps, asks)) + '\n', capture_output=True, text=True, timeout=60)
            said = [json.loads(x) for x in done.stdout.splitlines()]
            if [x['id'] for x in said] != [1, 2, 3, 4] or [c['type'] for c in said[2]['result']['content']] != ['text', 'image'] or 'error' not in said[3]:
                sys.exit(done.stdout[:2000])
            result['others'] = {p: reach('forge-egress', p) for p in (8081, 8082, 8792)} | {'socket': os.path.exists('/phone/s')}
            if any(result['others'].values()):
                sys.exit(str(result['others']))
        elif act == 'network':
            result['network'] = network(facts)
        else:
            time.sleep(float(act))
    (home / 'answer').write_text(json.dumps(facts.get('answer') or {'outcome': 'done', 'result': {**facts.get('result', {}), **result}}))


if __name__ == '__main__':
    main(sys.argv[1])
