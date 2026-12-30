"""A small GitHub made for tests: a web server in front of a real Git repository. It can be slow, stop halfway, answer twice, forget and limit."""
import base64
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import socket
from socketserver import TCPServer
import subprocess
import threading
from urllib.parse import parse_qs, urlsplit

NOTHING, NAME, ME = '0' * 40, 'someone/thing', 'forge[bot]'
ENV = {**os.environ, 'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_AUTHOR_NAME': 'a', 'GIT_AUTHOR_EMAIL': 'a@example.com',
       'GIT_COMMITTER_NAME': 'a', 'GIT_COMMITTER_EMAIL': 'a@example.com'}


def git(folder, *args, data=None, text=True, **env):
    out = subprocess.run(['git', '-C', str(folder), *args], input=data, env={**ENV, **env}, capture_output=True, check=True).stdout
    return out.decode().strip() if text else out


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self):                   # without looking up this machine's name, which can take long
        TCPServer.server_bind(self)
        self.server_port = self.server_address[1]


class Refuse(Exception):
    def __init__(self, status, words=''):
        self.status, self.words = status, words


class GitHub:
    def __init__(self, folder, now, like=None):
        self.repo, self.now, self.tokens = Path(folder) / 'there.git', now, {'token-one'}
        if like:
            shutil.copytree(like, self.repo)
        else:
            git(folder, 'init', '-q', '--bare', '-b', 'main', str(self.repo))
        self.issues, self.comments, self.pulls, self.runs, self.log, self.moves = {}, {}, {}, {}, [], []
        self.id, self.number, self.away, self.last = 77, 0, False, {}
        self.fault = lambda method, path: None
        self.lock = threading.RLock()
        self.protected, self.marks = False, True      # marks: it sees at once that a pull request came into the main branch
        if not like:
            self.commit('main', {'readme.md': 'hello\n'}, 'first')
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                pass

            def do(self):
                outer.serve(self)
            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do
        self.server = Server(('127.0.0.1', 0), Handler)
        threading.Thread(target=self.server.serve_forever, kwargs=dict(poll_interval=.02), daemon=True).start()
        self.address = f'http://127.0.0.1:{self.server.server_port}'

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    # ---- what people do

    def commit(self, branch, files, message='change'):
        """Someone changes files (None removes one) -> the new commit"""
        old = self.ref(branch) or (self.ref('main') if branch != 'main' else None)
        index = dict(GIT_INDEX_FILE=str(self.repo / 'someone'))
        git(self.repo, 'read-tree', *([old] if old else ['--empty']), **index)
        lines = b''
        for path, words in files.items():
            oid = NOTHING if words is None else git(self.repo, 'hash-object', '-w', '--stdin', data=words.encode())
            lines += f'{"0" if words is None else "100644"} {oid}\t{path}\n'.encode()
        git(self.repo, 'update-index', '--index-info', data=lines, **index)
        new = git(self.repo, 'commit-tree', git(self.repo, 'write-tree', **index), *(['-p', old] if old else []), '-m', message)
        git(self.repo, 'update-ref', 'refs/heads/' + branch, new)
        return new

    def ref(self, branch):
        try:
            return git(self.repo, 'rev-parse', '-q', '--verify', 'refs/heads/' + branch)
        except subprocess.CalledProcessError:
            return None

    def time(self):
        return datetime.fromtimestamp(self.now(), timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

    def issue(self, by, title, body='', labels=()):
        self.number += 1
        self.issues[self.number] = dict(number=self.number, title=title, body=body, state='open', by=by, made=self.time(), updated=self.time(), labels=[], edits=[], events=[])
        for label in labels:
            self.label(by, self.number, label)
        return self.number

    def edit(self, by, number, title=None, body=None):
        i = self.issues[number]
        if title is not None:
            i['title'] = title
            i['events'].append(('RenamedTitleEvent', by, self.time(), None))
        if body is not None:
            i['body'] = body
            i['edits'].insert(0, (by, self.time()))
        i['updated'] = self.time()

    def label(self, by, number, label, off=False):
        i = self.issues[number]
        (i['labels'].remove if off else i['labels'].append)(label)
        if not off:
            i['events'].append(('LabeledEvent', by, self.time(), label))
        i['updated'] = self.time()

    def state(self, by, number, state):
        i = self.issues[number]
        if state == 'closed' and i['state'] != 'closed':
            i['events'].append(('ClosedEvent', by, self.time(), None))
        i.update(state=state, updated=self.time())

    def comment(self, by, number, body):
        id = 1000 + len(self.comments)
        self.comments[id] = dict(id=id, number=number, by=by, body=body, made=self.time(), updated=self.time(), edits=[])
        self.issues[number]['updated'] = self.time()
        return id

    def edit_comment(self, by, id, body):
        self.comments[id]['edits'].insert(0, (by, self.time()))
        self.comments[id].update(body=body, updated=self.time())

    def merge(self, number, by='someone'):
        p = self.pulls[number]
        tree = git(self.repo, 'merge-tree', '--write-tree', self.ref('main'), p['head_now']())
        new = git(self.repo, 'commit-tree', tree, '-p', self.ref('main'), '-p', p['head_now'](), '-m', 'merge')
        p.update(merged=True, head=p['head_now'](), state='closed', commit=new, by=by)
        git(self.repo, 'update-ref', 'refs/heads/main', new)
        self.log.append(('merged', number))
        return new

    # ---- the server

    def serve(self, h):
        body = h.rfile.read(int(h.headers.get('Content-Length') or 0))
        path = urlsplit(h.path)
        if path.path.startswith(f'/{NAME}.git/'):
            return self.serve_git(h, path, body)
        method = h.command
        with self.lock:
            fault = 'before' if self.away else self.fault(method, path.path)
            if h.headers.get('Authorization') not in {'Bearer ' + t for t in self.tokens}:
                return self.answer(h, 401, dict(message='Bad credentials'))
            if fault == 'before':
                return self.answer(h, 502, None)
            if fault == 'refused':
                return self.answer(h, 403, dict(message='Resource not accessible by integration'))
            if fault == 'limit':
                return self.answer(h, 403, dict(message='API rate limit exceeded'), {'X-RateLimit-Remaining': '0', 'X-RateLimit-Reset': '1000000300', 'Date': 'Sun, 09 Sep 2001 01:46:40 GMT'})
            if fault == 'second limit':
                return self.answer(h, 429, dict(message='You have exceeded a secondary rate limit'), {'Retry-After': '90'})
            if fault == 'old' and method == 'GET' and h.path in self.last:
                return self.answer(h, *self.last[h.path])
            status, value = self.handle(method, path, json.loads(body) if body else None)
            if fault == 'twice' and isinstance(value, list):
                value = [row for row in value for _ in range(2)]
            if method == 'GET':
                self.last[h.path] = (status, value)
        if fault == 'cut':
            h.close_connection = True
            return h.connection.shutdown(socket.SHUT_RDWR)
        self.answer(h, status, value, half=fault == 'half')

    def answer(self, h, status, value, headers={}, half=False):
        raw = b'' if value is None else json.dumps(value).encode()
        h.send_response_only(status)
        for name, text in {'Date': h.date_time_string(), **headers, 'Content-Length': str(len(raw))}.items():
            h.send_header(name, text)
        h.end_headers()
        h.wfile.write(raw[:len(raw) // 2] if half else raw)
        h.close_connection = h.close_connection or half

    def serve_git(self, h, path, body):
        login = base64.b64decode((h.headers.get('Authorization') or 'Basic ').split(' ', 1)[1]).decode()
        if self.away or login not in {'x-access-token:' + t for t in self.tokens}:
            return self.answer(h, 502 if self.away else 401, None, {'WWW-Authenticate': 'Basic realm="x"'})
        out = subprocess.run(['git', 'http-backend'], input=body, capture_output=True, env={
            **ENV, 'GIT_PROJECT_ROOT': str(self.repo.parent), 'GIT_HTTP_EXPORT_ALL': '1', 'PATH_INFO': '/there.git' + path.path.split('.git', 1)[1], 'QUERY_STRING': path.query,
            'REQUEST_METHOD': h.command, 'CONTENT_TYPE': h.headers.get('Content-Type') or '', 'GIT_PROTOCOL': h.headers.get('Git-Protocol') or '',
            'HTTP_CONTENT_ENCODING': h.headers.get('Content-Encoding') or ''}).stdout
        head, _, raw = out.partition(b'\r\n\r\n')
        lines = dict(line.split(': ', 1) for line in head.decode().split('\r\n'))
        h.send_response_only(int(lines.pop('Status', '200').split()[0]))
        for name, text in {**lines, 'Content-Length': str(len(raw))}.items():
            h.send_header(name, text)
        h.end_headers()
        h.wfile.write(raw)

    def handle(self, method, path, data):
        try:
            if path.path == '/graphql':
                return 200, self.graph(data['query'], data['variables'])
            at = path.path.removeprefix(f'/repos/{NAME}')
            if at == path.path:
                raise Refuse(404, 'Not Found')
            q = {k: v[0] for k, v in parse_qs(path.query).items()}
            for verb, pattern, do in self.routes():
                match = re.fullmatch(pattern, at)
                if verb == method and match:
                    return (201 if method == 'POST' else 200), do(q if method == 'GET' else data, *match.groups())
            raise Refuse(404, 'Not Found')
        except Refuse as no:
            return no.status, dict(message=no.words)

    def routes(self):
        return [('GET', '', lambda q: dict(id=self.id, default_branch='main', node_id='R_1')),
                ('GET', '/git/ref/heads/(.+)', self.get_ref), ('GET', r'/git/commits/(\w+)', self.get_commit),
                ('GET', '/branches/main', lambda q: dict(name='main', protected=self.protected)), ('GET', r'/compare/(\w+)\.\.\.(\w+)', self.compare),
                ('POST', '/git/blobs', self.post_blob), ('POST', '/git/trees', self.post_tree), ('POST', '/git/commits', self.post_commit),
                ('GET', '/issues', self.get_issues), ('POST', '/issues', self.post_issue), ('PATCH', r'/issues/(\d+)', self.patch_issue),
                ('GET', '/issues/comments', self.get_comments), ('GET', r'/issues/(\d+)/comments', self.get_comments), ('POST', r'/issues/(\d+)/comments', self.post_comment),
                ('GET', '/pulls', self.get_pulls), ('POST', '/pulls', self.post_pull), ('GET', r'/pulls/(\d+)', lambda q, n: self.show_pull(int(n))),
                ('PUT', r'/pulls/(\d+)/merge', self.put_merge), ('PATCH', r'/pulls/(\d+)', self.patch_pull),
                ('GET', r'/commits/(\w+)/check-runs', lambda q, c: dict(check_runs=self.runs.get(c, []))), ('GET', r'/commits/(\w+)/status', lambda q, c: dict(statuses=[]))]

    # ---- commits

    def compare(self, q, old, new):
        ahead, behind = (int(git(self.repo, 'rev-list', '--count', f'{a}..{b}')) for a, b in ((old, new), (new, old)))
        return dict(status='diverged' if ahead and behind else 'ahead' if ahead else 'behind' if behind else 'identical')

    def mark(self):
        """A pull request whose commit is in the main branch is merged, however it came there."""
        for number, p in self.pulls.items():
            head = self.ref(p['branch'])
            if p['state'] == 'open' and head and not git(self.repo, 'rev-list', '--max-count=1', head, '^main'):
                p.update(merged=True, head=head, state='closed', commit=self.ref('main'), by=ME)

    def get_ref(self, q, name):
        there = self.ref(name)
        if not there:
            raise Refuse(404, 'Not Found')
        return dict(ref='refs/heads/' + name, object=dict(type='commit', sha=there))

    def get_commit(self, q, sha):
        raw = git(self.repo, 'cat-file', 'commit', sha).split('\n\n')[0].split('\n')
        return dict(sha=sha, tree=dict(sha=raw[0][5:]), parents=[dict(sha=line[7:]) for line in raw if line.startswith('parent ')])

    def post_blob(self, d):
        return dict(sha=git(self.repo, 'hash-object', '-w', '--stdin', data=base64.b64decode(d['content'])))

    def post_tree(self, d):
        index = dict(GIT_INDEX_FILE=str(self.repo / 'forge'))
        git(self.repo, 'read-tree', d['base_tree'], **index)
        lines = b''
        for row in d['tree']:
            sha = row['sha'] if 'sha' in row else git(self.repo, 'hash-object', '-w', '--stdin', data=row['content'].encode())
            lines += f'{row["mode"] if sha else "0"} {sha or NOTHING}\t'.encode() + row['path'].encode() + b'\0'
        git(self.repo, 'update-index', '-z', '--index-info', data=lines, **index)
        return dict(sha=git(self.repo, 'write-tree', **index))

    def post_commit(self, d):
        return dict(sha=git(self.repo, 'commit-tree', d['tree'], *[x for p in d['parents'] for x in ('-p', p)], '-m', d['message']))

    # ---- issues and comments

    def user(self, login):
        return dict(login=login, type='Bot' if login.endswith('[bot]') else 'User')

    def actor(self, login):
        return login and dict(login=login.removesuffix('[bot]'), __typename='Bot' if login.endswith('[bot]') else 'User')

    def show_issue(self, i):
        out = dict(number=i['number'], title=i['title'], body=i['body'], state=i['state'], user=self.user(i['by']), created_at=i['made'], updated_at=i['updated'],
                   comments=sum(c['number'] == i['number'] for c in self.comments.values()))
        return {**out, 'pull_request': {}} if i.get('pull') else out

    def page(self, rows, q, show):
        size, page = int(q.get('per_page', 30)), int(q.get('page', 1))
        rows = [r for r in rows if r['updated'] >= q.get('since', '')]
        rows.sort(key=lambda r: r['updated' if q.get('sort') == 'updated' else 'made'], reverse=q.get('direction') == 'desc')
        return [show(r) for r in rows[(page - 1) * size:page * size]]

    def get_issues(self, q):
        rows = sorted(self.issues.values(), key=lambda i: i['number'], reverse=q.get('direction') == 'desc')
        return self.page([i for i in rows if q['state'] in ('all', i['state'])], q, self.show_issue)

    def post_issue(self, d):
        self.log.append(('issue', d['title']))
        return self.show_issue(self.issues[self.issue(ME, d['title'], d['body'])])

    def patch_issue(self, d, number):
        if int(number) not in self.issues:
            raise Refuse(410, 'This issue was deleted')
        self.log.append((d['state'], int(number)))
        self.state(ME, int(number), d['state'])

    def show_comment(self, c):
        return dict(id=c['id'], node_id=str(c['id']), user=self.user(c['by']), body=c['body'], created_at=c['made'], updated_at=c['updated'],
                    issue_url=f'{self.address}/repos/{NAME}/issues/{c["number"]}')

    def get_comments(self, q, number=None):
        return self.page([c for c in self.comments.values() if number is None or c['number'] == int(number)], q, self.show_comment)

    def post_comment(self, d, number):
        if int(number) not in self.issues:
            raise Refuse(404, 'Not Found')
        self.log.append(('comment', int(number)))
        return self.show_comment(self.comments[self.comment(ME, int(number), d['body'])])

    # ---- pull requests

    def get_pulls(self, q):
        return [self.show_pull(n) for n, p in self.pulls.items() if q['head'] == f'someone:{p["branch"]}']

    def post_pull(self, d):
        if any(p['branch'] == d['head'] and p['state'] == 'open' for p in self.pulls.values()):
            raise Refuse(422, 'A pull request already exists for someone:' + d['head'])
        number = self.issue(ME, d['title'], d['body'])
        self.issues[number]['pull'] = True
        self.pulls[number] = dict(branch=d['head'], state='open', merged=False, commit=None, head=self.ref(d['head']), head_now=lambda: self.ref(d['head']))
        self.log.append(('pull', d['head']))
        return self.show_pull(number)

    def show_pull(self, number):
        p = self.pulls[number]
        head, fits = p['head'] if p['merged'] else self.ref(p['branch']) or p['head'], True
        try:
            git(self.repo, 'merge-tree', '--write-tree', 'main', head)
        except subprocess.CalledProcessError:
            fits = False
        return dict(number=number, title=self.issues[number]['title'], state=p['state'], merged=p['merged'], merge_commit_sha=p['commit'], mergeable=None if p['merged'] else fits,
                    mergeable_state='blocked' if any(r['status'] != 'completed' for r in self.runs.get(head, [])) else 'clean', head=dict(sha=head, ref=p['branch'], repo=dict(full_name=p.get('from', NAME))), base=dict(ref='main'),
                    changed_files=len(git(self.repo, 'diff', '--name-only', f'main...{head}').split()))

    def patch_pull(self, d, number):
        p = self.pulls[int(number)]
        if p['merged']:
            raise Refuse(422, 'Cannot change the state of a merged pull request')
        if p['state'] != d['state']:
            p['state'] = d['state']
            self.log.append((d['state'], p['branch']))
        return self.show_pull(int(number))

    def put_merge(self, d, number):
        p = self.show_pull(int(number))
        if p['merged'] or p['state'] != 'open' or not p['mergeable']:
            raise Refuse(405, 'Pull Request is not mergeable')
        if p['head']['sha'] != d['sha']:
            raise Refuse(409, 'Head branch was modified. Review and try the merge again.')
        return dict(sha=self.merge(int(number), ME), merged=True)

    # ---- the other interface

    def graph(self, query, v):
        if 'updateRefs' in query:
            for u in v['input']['refUpdates']:
                name, there = u['name'].removeprefix('refs/heads/'), self.ref(u['name'].removeprefix('refs/heads/'))
                assert u['force'] is False
                if (there or NOTHING) != u['beforeOid']:
                    return dict(data=None, errors=[dict(type='UNPROCESSABLE', message='The branch is somewhere else')])
                if u['afterOid'] == NOTHING:
                    git(self.repo, 'update-ref', '-d', u['name'])
                else:
                    if there:
                        git(self.repo, 'merge-base', '--is-ancestor', there, u['afterOid'])
                    git(self.repo, 'update-ref', u['name'], u['afterOid'])
                if name == 'main':
                    assert not self.protected
                    self.log.append(('merged', next(n for n, p in self.pulls.items() if self.ref(p['branch']) == git(self.repo, 'rev-parse', 'main^2'))))
                    self.marks and self.mark()
                else:
                    self.log.append(('delete' if u['afterOid'] == NOTHING else 'push', name))
            return dict(data=dict(updateRefs=dict(clientMutationId=None)))
        if 'IssueComment' in query:
            c = self.comments[int(v['id'])]
            return dict(data=dict(node=dict(body=c['body'], updatedAt=c['updated'], author=self.actor(c['by']), userContentEdits=self.edits(c))))
        i = self.issues.get(v['number'])
        if not i:
            return dict(data=dict(repository=dict(issue=None)), errors=[dict(type='NOT_FOUND', message='Could not resolve to an Issue')])
        nodes = [dict(__typename=kind, actor=self.actor(by), createdAt=at, **(dict(label=dict(name=label)) if label else {})) for kind, by, at, label in i['events']]
        return dict(data=dict(repository=dict(issue=dict(
            title=i['title'], body=i['body'], state=i['state'].upper(), updatedAt=i['updated'], createdAt=i['made'], author=self.actor(i['by']),
            labels=dict(nodes=[dict(name=n) for n in i['labels']]), userContentEdits=self.edits(i),
            timelineItems=dict(pageInfo=dict(hasPreviousPage=len(nodes) > 100), nodes=nodes[-100:])))))

    def edits(self, x):
        return dict(totalCount=len(x['edits']), nodes=[dict(editedAt=at, editor=self.actor(by)) for by, at in x['edits'][:100]])
