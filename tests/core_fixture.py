"""A whole installation for the Work core: a real store, runner, mirror and publisher
over a Docker engine and a GitHub that live in memory and in one bare repository."""
import base64
from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
from urllib.parse import unquote

from forge.app_access import RANK, ROLE_PERMISSIONS
from forge.core import templates, work as works
from forge.core.containers import Containers
from forge.core.engine import Engine
from forge.core.forms import RISK_AREAS
from forge.core.github_effects import GitHubEffects
from forge.core.people import Actor
from forge.core.store import CoreStore
from forge.core.types import WaitNext
from forge.factory import config as factory_config
from forge.factory.github import COMPARISONS, GitHub, GitHubUnavailable
from forge.factory.runner import ContainerRunner
from forge.factory.source_inputs import digest
from forge.factory.source_preparation import SourcePreparation
from forge.mirror import git_store
from forge.mirror.git_store import GitStore, environment, run_git
from tests.test_mirror_service import no_credentials
from tests.test_source_preparation import Access, Settings
from tests.test_worker_boundary import Engine as BoundaryEngine

REPO, NAME, BOT = 1, 'acme/project', 'forge[bot]'
IMAGE = 'sha256:' + 'a' * 64
AUTHOR = {'GIT_AUTHOR_NAME': 'Fixture', 'GIT_AUTHOR_EMAIL': 'fixture@example.test',
          'GIT_COMMITTER_NAME': 'Fixture', 'GIT_COMMITTER_EMAIL': 'fixture@example.test'}
FACTS = {'version': 1, 'tools': {'git': '2.50', 'python': '3.13', 'node': '24.0', 'npm': '11.0', 'pnpm': '10.0', 'cc': '14.2',
                                 'chromium': '140.0', 'sqlite': '3.99.0'}, 'services': {}, 'providers': {'codex': '1.0', 'claude': '1.0'}}


def tar(name, raw):
    content = io.BytesIO()
    with tarfile.open(fileobj=content, mode='w') as archive:
        member = tarfile.TarInfo(name)
        member.size = len(raw)
        archive.addfile(member, io.BytesIO(raw))
    return content.getvalue()


class Docker(BoundaryEngine):
    """The boundary's engine, and workers with files in them. `broken` answers nothing clearly."""

    def __init__(self):
        super().__init__()
        self.files, self.broken, self.log, self.before, self.facts = {}, False, [], lambda args: None, FACTS
        self.services, self.printed = '', 'output'

    def run(self, argv, **kwargs):
        args = argv[3:]
        self.before(args)
        if self.broken:
            return SimpleNamespace(returncode=1, stdout=b'', stderr=b'')
        self.log.append(args)
        try:
            out = self.worker(args, kwargs.get('input'))
            if out is None:
                out = self(args).stdout
        except LookupError:
            return SimpleNamespace(returncode=1, stdout=b'', stderr=b'')
        return SimpleNamespace(returncode=0, stdout=out if isinstance(out, bytes) else out.encode(), stderr=b'')

    def workers(self):
        return {name: value for name, value in self.resources['container'].items() if name.startswith('forge-job-')}

    def by_id(self, identifier):
        return {value['Id']: (name, value) for name, value in self.workers().items()}[identifier]

    def worker(self, args, given):
        """What the runner itself asks. None: the boundary asked."""
        if args[0] == 'info':
            return ''
        if args[0] == 'run':
            return json.dumps(self.facts)
        if args[:2] == ['container', 'ls'] and '--filter' in args:
            wanted = args[args.index('--filter') + 1]
            if wanted == 'label=forge.execution':
                return '\n'.join(value['Id'] for value in self.workers().values())
            name = wanted.removeprefix('name=^/').removesuffix('$')
            return json.dumps({'ID': self.workers()[name]['Id'], 'Names': name}) if name in self.workers() else ''
        if args[:2] == ['container', 'inspect'] and len(args[2]) == 64:
            return json.dumps([self.by_id(identifier)[1] for identifier in args[2:]])
        if args[0] == 'create' and args[args.index('--name') + 1].startswith('forge-job-'):
            name = args[args.index('--name') + 1]
            labels = dict(args[i + 1].split('=', 1) for i, value in enumerate(args) if value == '--label')
            assert name not in self.resources['container']
            self.resources['container'][name] = dict(
                Id=hashlib.sha256(name.encode()).hexdigest(), Name='/' + name, Image=IMAGE, Args=args, HostConfig={'Memory': 4 * 1024 ** 3},
                Config={'Labels': {**labels, 'org.forge.services': self.services, 'org.forge.exit-protocol': '1', 'org.forge.startup-protocol': '1'}},
                State=dict(Status='created', Running=False, ExitCode=0, OOMKilled=False, StartedAt='0001-01-01T00:00:00Z',
                           FinishedAt='0001-01-01T00:00:00Z'))
            return ''
        if args[:2] == ['cp', '-a']:
            with tarfile.open(fileobj=io.BytesIO(given)) as archive:
                for member in archive.getmembers():
                    self.files[args[3].split(':')[0], '/work/' + member.name] = archive.extractfile(member).read()
            return ''
        if args[0] == 'cp':
            identifier, path = args[1].split(':')
            return tar(Path(path).name, self.files[identifier, path])
        if args[0] == 'logs':
            return self.printed
        if args[0] == 'start' and len(args[1]) == 64:
            self.by_id(args[1])[1]['State'].update(Status='running', Running=True, StartedAt='1970-01-01T00:20:00Z')
            return ''
        if args[0] == 'stop':
            self.by_id(args[-1])[1]['State'].update(Status='exited', Running=False, FinishedAt='1970-01-01T00:30:00Z')
            return ''
        if args[0] == 'rm':
            del self.resources['container'][self.by_id(args[-1])[0]]
            return ''
        return None


# The first part of a path -> the permission GitHub asks for it.
NEEDS = {'': 'metadata', 'collaborators': 'metadata', 'issues': 'issues', 'labels': 'issues', 'pulls': 'pull_requests',
         'check-runs': 'checks', 'check-suites': 'checks', 'actions': 'actions',
         **dict.fromkeys(('git', 'contents', 'compare', 'commits', 'branches'), 'contents')}


class Hub(GitHub):
    """The kept GitHub client over a repository whose commits are real git objects."""

    def __init__(self, git, base, runtime):
        self.runtime, self.clock, self.git, self.tokens = runtime, lambda: 0, git, {}
        self.settings = Settings()
        self.refs = {'main': base}
        self.issue_rows, self.pull, self.comments, self.checks = {}, None, [], []
        self.actions, self.labels, self.groups, self.writers = [], {}, {}, {'octo'}
        self.writes, self.lose, self.refuse, self.on_call = [], set(), {}, lambda method, path: None
        self.private, self.mergeable = True, True
        self.made_at, self.page = lambda: 0, 2
        self.has_workflows, self.workflow = lambda oid: True, True  # A .github/workflows folder on a commit, and ci.yml.
        self.client = SimpleNamespace(jwt=lambda connection: 'app', request=lambda method, path, token: {
            'id': 43, 'app_id': 42, 'permissions': {'contents': 'write', 'pull_requests': 'write'}})

    def connection(self, role, repo_id=None):
        return {'app_id': 42, 'installation_id': 43}

    def app_ids(self, role):
        return [42]

    def publisher(self, role):
        return BOT

    def publishers(self, role):
        return [BOT]

    def identity(self, role, repo_id):
        return {'id': 42, 'login': BOT, 'type': 'Bot'}

    def pages(self, role, item, suffix, key=None):
        value = self.call(role, item, 'GET', suffix)
        return value[key] if key else value

    def issue_row(self, number, title='Add alerts', body='An alert arrives.', labels=('ready',), at='2026-01-02T00:00:00Z', by='octo',
                  kind='User', edited=None, made_at=0):
        self.issue_rows[number] = dict(number=number, id=1000 + number, made_at=made_at, by=by, node_id=f'I_{number}', title=title, body=body, state='open',
                                       labels=[{'name': label} for label in labels])
        self.labels[number] = dict(at=at, by=by, kind=kind, edited=edited)

    def _done(self, name, value):
        if name in self.lose:  # GitHub did it, and the answer never came.
            self.lose.remove(name)
            raise GitHubUnavailable('lost', status=None)
        return value

    def _pull(self):
        value = json.loads(json.dumps(self.pull))
        if not value['merged']:
            value['head']['sha'] = self.refs[value['head']['ref']]
            value['base']['sha'] = self.refs['main']
        value['mergeable'] = self.mergeable
        return value

    def _compare(self, path):
        one, two = path.removeprefix('/compare/').split('...')
        try:
            run_git([*self.git, 'merge-base', '--is-ancestor', one, two])
            return {'status': 'identical' if one == two else 'ahead'}
        except Exception:
            return {'status': 'diverged'}

    def _permitted(self, role, method, path):
        """GitHub's 403 when the role lacks what this request needs, also when the caller asks for it as an extra."""
        parts = path.split('?')[0].split('/')
        area = {'/check-runs': 'checks', '/merge': 'contents'}.get('/' + parts[-1]) or NEEDS[parts[1] if path else '']
        if RANK[{'metadata': 'read', **ROLE_PERMISSIONS[role]}.get(area, 'none')] < RANK['read' if method == 'GET' else 'write']:
            raise GitHubUnavailable(f'{role} may not {method} {path}', status=403)

    def call(self, role, item, method, path, payload=None, *, extra=None):
        self._permitted(role, method, path)
        self.on_call(method, path)
        if method != 'GET':
            self.writes.append((method, path, payload))
            for key, code in self.refuse.items():
                if key in path:
                    raise GitHubUnavailable('refused', status=code)
        plain = path.split('?')[0]
        if path == '':
            return dict(id=REPO, node_id='R_1', default_branch='main', private=self.private)
        if plain.startswith('/compare/'):
            return self._compare(plain)
        if plain.startswith('/collaborators/'):
            return {'permission': 'write' if plain.split('/')[2] in self.writers else 'read'}
        if plain.startswith('/git/ref/heads/'):
            branch = unquote(plain.removeprefix('/git/ref/heads/'))
            if branch not in self.refs:
                raise GitHubUnavailable('missing', status=404)
            return {'ref': 'refs/heads/' + branch, 'object': {'type': 'commit', 'sha': self.refs[branch]}}
        if plain.startswith(('/git/blobs/', '/git/trees/')) and method == 'GET':
            try:
                self.object('cat-file', '-e', plain.rsplit('/', 1)[1])
            except Exception:
                raise GitHubUnavailable('missing', status=404) from None
            return {'sha': plain.rsplit('/', 1)[1]}
        if path == '/git/blobs':
            return {'sha': self.object('hash-object', '-w', '--stdin', data=base64.b64decode(payload['content']))}
        if path == '/git/trees':
            rows = ''.join(f"{e['mode']} {e['type']} {e['sha']}\t{e['path']}\n" for e in payload['tree'])
            return self._done('tree', {'sha': self.object('mktree', data=rows.encode())})
        if path == '/git/commits':
            parents = [part for parent in payload['parents'] for part in ('-p', parent)]
            return self._done('commit', {'sha': self.object('commit-tree', payload['tree'], *parents, '-m', payload['message'])})
        if plain.startswith('/git/commits/'):
            oid = plain.rsplit('/', 1)[1]
            return dict(sha=oid, tree={'sha': self.show('%T', oid)}, parents=[{'sha': p} for p in self.show('%P', oid).split()],
                        message=self.show('%B', oid), verification={'verified': True})
        if plain.endswith('/check-runs') and plain.startswith('/commits/'):
            return {'check_runs': [c for c in self.checks if c['head_sha'] == plain.split('/')[2]]}
        if plain.startswith('/commits/'):
            return {'sha': plain.rsplit('/', 1)[1], 'author': self.identity(None, None)}
        if path == '/check-runs':
            self.checks.append({'id': len(self.checks) + 1, 'app': {'id': 42}, 'conclusion': None, **payload})
            return self._done('check', self.checks[-1])
        if plain.startswith('/check-runs/'):
            row = self.checks[int(plain.rsplit('/', 1)[1]) - 1]
            row.update(payload or {})
            return row
        if plain.startswith('/check-suites/'):
            return {'id': 5, 'app': {'id': 15368}, 'head_sha': self.actions[-1]['head_sha']}
        if plain.startswith('/actions/workflows/'):
            if not self.workflow:
                raise GitHubUnavailable('missing', status=404)
            return {'id': 77}
        if plain == '/contents/.github/workflows':
            if not self.has_workflows(path.split('?ref=')[1]):
                raise GitHubUnavailable('missing', status=404)
            return [{'name': 'ci.yml'}]
        if plain.startswith('/contents/'):
            return {'sha': 'd' * 40}
        if plain == '/actions/runs':
            return {'workflow_runs': [r for r in self.actions if r['head_sha'] in path]}
        if plain.startswith('/actions/runs/'):
            return {'jobs': [], 'artifacts': []}
        if plain == '/pulls' and method == 'GET':
            return [self._pull()] if self.pull else []
        if plain == '/pulls':
            self.pull = dict(number=7, state='open', draft=False, merged=False, merge_commit_sha=None, merged_by=None, body=payload['body'],
                             head=dict(ref=payload['head'], repo={'id': REPO}), base=dict(ref='main', repo={'id': REPO}),
                             user=self.identity(None, None))
            return self._done('pull', self._pull())
        if plain == '/pulls/7/merge':
            assert payload['sha'] == self.refs[self.pull['head']['ref']]
            self.merged(BOT, 'Bot')
            return self._done('merge', {'merged': True})
        if plain.startswith('/pulls/'):
            if method == 'PATCH':
                self.pull.update(payload)
            return self._pull()
        if plain == '/issues' and method == 'POST':
            number = max(self.issue_rows) + 1
            self.issue_row(number, payload['title'], payload['body'], labels=(), by=BOT, made_at=self.made_at())
            return self._done('issue', self.issue_rows[number])
        if plain.endswith('/sub_issues'):
            below = self.groups.setdefault(int(plain.split('/')[2]), dict(below=(), changed=None))
            below['below'] += (payload['sub_issue_id'] - 1000,)
            return {}
        if plain == '/issues':
            return [i for i in self.issue_rows.values() if i['state'] == 'open' and 'ready' in {x['name'] for x in i['labels']}]
        if plain.endswith('/comments') and method == 'GET':
            return json.loads(json.dumps(self.comments))
        if plain.endswith('/comments'):
            self.comments.append(dict(id=len(self.comments) + 1, body=payload['body'], user={'login': BOT}))
            return self._done('comment', self.comments[-1])
        if plain.startswith('/issues/comments/'):
            self.comments[int(plain.rsplit('/', 1)[1]) - 1]['body'] = payload['body']
            return {}
        if plain.startswith('/issues/'):
            row = self.issue_rows[int(plain.rsplit('/', 1)[1])]
            row.update(payload or {})
            return row
        raise AssertionError((method, path))

    def object(self, *args, **values):
        return run_git([*self.git, *args], env={**environment(), **AUTHOR}, **values).decode().strip()

    def show(self, form, oid):
        return self.object('show', '-s', '--format=' + form, oid)

    def merged(self, login, kind):
        self.pull['head']['sha'], self.pull['base']['sha'] = self.refs[self.pull['head']['ref']], self.refs['main']
        self.pull.update(merged=True, state='closed', merge_commit_sha='c' * 40, merged_by={'login': login, 'type': kind})

    def graphql(self, role, item, query, variables, *, extra=None):
        self._permitted(role, *(('POST', '/git/refs') if query.startswith('mutation') else ('GET', '/issues')))
        if 'IssueReadyApproval' in query:
            number = int(variables['id'][2:])
            row, label = self.issue_rows[number], self.labels[number]
            return {'node': dict(number=number, title=row['title'], body=row['body'], lastEditedAt=label['edited'], timelineItems=dict(
                pageInfo=dict(hasPreviousPage=False, startCursor=None), nodes=[dict(
                    __typename='LabeledEvent', createdAt=label['at'], label={'name': 'ready'},
                    actor={'__typename': label['kind'], 'login': label['by']})]))}
        if 'OpenIssues' in query:
            time = lambda seconds: datetime.fromtimestamp(seconds, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
            parents = {n: number for number, group in self.groups.items() for n in group['below']}
            rows = [row for row in self.issue_rows.values() if row['state'] == 'open']
            start = int(variables['after'] or 0)
            return {'node': dict(databaseId=REPO, issues=dict(
                pageInfo=dict(hasNextPage=start + self.page < len(rows), endCursor=str(start + self.page)), nodes=[dict(
                    number=row['number'], title=row['title'], body=row['body'], createdAt=time(row['made_at']), updatedAt=time(row['made_at']),
                    author=dict(login=row['by'].removesuffix('[bot]'), __typename='Bot' if row['by'] == BOT else 'User'),
                    labels=dict(nodes=row['labels']), subIssuesSummary=dict(total=len(self.groups.get(row['number'], {'below': ()})['below'])),
                    parent=dict(number=parents[row['number']], repository=dict(databaseId=REPO)) if row['number'] in parents else None)
                    for row in rows[start:start + self.page]]))}
        if 'IssueGroup' in query:
            number = int(variables['id'][2:])
            group = self.groups.get(number, dict(below=(), changed=None))
            return {'node': dict(number=number, lastEditedAt=None, repository={'databaseId': REPO},
                                 timelineItems={'nodes': [{'createdAt': group['changed']}] if group['changed'] else []},
                                 subIssues=dict(pageInfo={'hasNextPage': False}, nodes=[dict(
                                     number=n, title=self.issue_rows[n]['title'], body=self.issue_rows[n]['body'],
                                     state=self.issue_rows[n]['state'].upper(), lastEditedAt=self.labels[n]['edited'],
                                     repository={'databaseId': REPO}, timelineItems={'nodes': []}) for n in group['below']]))}
        update = variables['input']['refUpdates'][0]
        self.writes.append(('REF', update['name'], update))
        branch = update['name'].removeprefix('refs/heads/')
        if update['beforeOid'] != self.refs.get(branch, '0' * 40):
            raise GitHubUnavailable('CAS', status=200)
        self.refs[branch] = update['afterOid']
        return self._done('ref', {'updateRefs': {'clientMutationId': None}})

    def count(self, part, method=None):
        return sum(part in path and method in (None, kind) for kind, path, _ in self.writes)


class CoreCase(unittest.TestCase):
    """`self.next` is what recovery answers. Nothing here knows how recovery decides."""

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory(dir='/private/tmp' if Path('/private/tmp').is_dir() else None)))
        (self.root / 'registry/socket').mkdir(mode=0o700, parents=True)
        self.store = CoreStore.create(self.root / 'database')
        self.now = 1767400000.0
        self.own_tests = dict(result='passed', what='SECRET npm test ran and passed.')
        self.clock = lambda: self.now
        with self.store.write() as db:
            db.execute('INSERT INTO repositories VALUES(?,?,1)', (REPO, NAME))
        COMPARISONS.clear()
        # Its clock is the real one: it would soon ask the real GitHub.
        cache = GitStore(self.root / 'cache', credentials=no_credentials, refresh_seconds=float('inf'))
        asked, spool = [], git_store.spool_git
        self.addCleanup(lambda: self.assertEqual(asked, [], 'A test went to the network'))

        def offline(args, **values):
            if any('://' in str(arg) for arg in args):
                asked.append(args)
                raise AssertionError('A test went to the network')
            return spool(args, **values)
        stack.enter_context(mock.patch.object(git_store, 'spool_git', offline))
        self.git = ['--git-dir', str(cache.path(REPO))]
        run_git(['init', '--bare', str(cache.path(REPO))])
        self.base = self.commit(None, 'first')
        run_git([*self.git, 'update-ref', 'refs/heads/main', self.base])
        run_git([*self.git, 'symbolic-ref', 'HEAD', 'refs/heads/main'])
        (cache.path(REPO) / 'forge-refreshed').touch()
        self.config = {**factory_config.DEFAULT, 'image': IMAGE, 'enabled': True, 'merge_enabled': True, 'engine_socket': str(self.root / 'docker.sock'),
                       'seccomp_profile_env': None, 'provider_environment': ['OPENAI_API_KEY'],
                       'repository_merge_policies': {str(REPO): 'auto'}}
        self.docker, self.hub = Docker(), Hub(self.git, self.base, self.config)
        self.sources = SourcePreparation(self.root, self.store, settings=Settings(), access=Access(), git_store=cache, clock=self.clock)
        self.environ = {'OPENAI_API_KEY': 'provider-secret-value', 'FORGE_CREDENTIAL_ROOT': str(self.root)}
        stack.enter_context(mock.patch('forge.factory.runner.observe_capacity', lambda *a, **k: {'allowed': self.room}))
        self.sql("INSERT INTO operator_identities(id,github_id,login) VALUES('one',1,'octo')")
        self.room, self.next, self.pool = True, WaitNext('the test'), [dict(provider='codex', model=None), dict(provider='claude', model=None)]
        self.templates = {t.name: t for t in templates.load()}
        self.restart()
        self.engine.set_mode('running')

    def restart(self):
        """Everything a process holds is new. Only the disk, Docker and GitHub stay."""
        def runner(provider, model):
            return ContainerRunner({**self.config, 'provider': provider, 'model': model}, run=self.docker.run,
                                   environ=self.environ, source=self.sources, revoke=lambda token: 'revoked')
        self.containers = Containers(self.store, runner, root=self.root, clock=self.clock)
        self.effects = GitHubEffects(self.store, self.hub, self.sources, self.containers.captures, clock=self.clock,
                                     signing_capability=lambda job: dict(app_id=42, strategy='rest', qualified=True))
        self.engine = Engine(self.store, self.hub, self.containers, self.effects, config=lambda: self.config, clock=self.clock,
                             after=lambda *given: self.next(*given) if callable(self.next) else self.next, providers=lambda: self.pool)

    # Shortcuts.

    def do(self, operation, *args, **values):
        with self.store.write() as db:
            return operation(db, *args, **values)

    def sql(self, statement, *values):
        with self.store.write() as db:
            return [tuple(row) for row in db.execute(statement, values)]

    def snapshot(self):
        with self.store.read_snapshot() as db:
            return works.snapshot(db)

    def work(self):
        return self.snapshot().works[0]

    def last(self):
        return self.snapshot().runs[0]

    def approve(self, needs=()):
        """An approved Work, without the engine."""
        self.hub.issue_row(1)
        key = self.do(works.propose, repository_id=REPO, issues=[(1, 'Add alerts', 'An alert arrives.')], goal='Add alerts',
                      done_when=(), risk='normal', needs=needs, base_branch='main', now=self.now)
        self.do(works.approve, key, scope_hash=self.work().scope_hash, actor=Actor('octo', 'github', 'User', 'write'),
                labeled_at=20, edited_at=10, now=self.now)
        return key

    def begin(self, name='builder', provider='codex', planner=False):
        """A saved Run that has no container yet."""
        self.now += 1
        work, template, count = None if planner else self.work(), self.templates[name], len(self.snapshot().runs)
        head = work and work.head_oid or self.base
        with self.store.write() as db:
            run = works.start_run(db, work and work.id, version=work and work.version, template=template, provider=provider, model=None,
                                  input_oid=head, base_oid=work and work.base_oid or self.base, slot='build-1', now=self.now,
                                  container=f'forge-job-00000000-0000-4000-8000-{count:012d}', repository_id=REPO)
            self.containers.captures.begin(run.id, template, templates.launch(
                work, run, **({} if work else dict(repository=(REPO, NAME), issues=()))))
        return run

    def worker(self):
        return next(iter(self.docker.workers().values()))

    def finish(self, run, returns, payload=None, *, status='ok', files=(), **form):
        """The worker of this Run ends with a form, as the harness would leave it."""
        if returns == 'verdict' and payload and self.own_tests and self.work().github_tests == 0:
            payload = {**payload, 'own_tests': self.own_tests}
        code = 0 if status == 'ok' else 1
        self.worker()['State'].update(Status='exited', Running=False, ExitCode=code, FinishedAt='1970-01-01T00:30:00Z')
        envelope = dict(version=1, attempt=run.id, harness_status=status, exit_code=code)
        if status == 'provider_error':
            envelope['provider_error'] = dict(code='rate_limit')
        if status == 'harness_error':
            envelope['harness_error'] = dict(phase='harness', exception='OSError', file='/opt/forge/harness.py', line=1, signature='a' * 64)
        self.put('/work/home/forge-exit.json', envelope)
        self.put('/work/result.json', {'outcome': 'done', 'summary': 'It is done.', 'missing': [], 'why': None, returns: payload, **form})
        for path, content in files:
            self.put(path, content)

    def put(self, path, content):
        self.docker.files[self.worker()['Id'], path] = content if isinstance(content, bytes) else json.dumps(content).encode()

    def finish_build(self, run, text='second', **receipt):
        """A real commit on top of the input, its bundle and the trusted receipt."""
        head = self.commit(run.input_oid, text, base=run.base_oid)
        checkout, made = self.root / 'checkout', self.root / 'made.bundle'
        run_git([*self.git, 'worktree', 'add', '--force', '--detach', str(checkout), head])
        run_git(['-C', str(checkout), 'bundle', 'create', str(made), 'HEAD', '^' + run.base_oid, '^' + run.input_oid])
        run_git([*self.git, 'worktree', 'remove', '--force', str(checkout)])
        bundle, source = made.read_bytes(), self.sources.mirror.prepared(run.id)['source_input']
        proof = dict(version=1, job_id=run.id, input_manifest_hash=source['manifest_digest'], base_oid=run.base_oid, local_head_oid=head,
                     object_format='sha1', source_digest=digest(source), bundle_digest=hashlib.sha256(bundle).hexdigest(), bundle_size=len(bundle))
        self.finish(run, 'change', {'commit': head}, files=[('/work/output.bundle', bundle),
                                                            ('/work/home/forge-output.json', {**proof, **receipt})])
        return head

    def commit(self, parent, text, base=None):
        """With `base`, a merge of it when the parent does not hold it yet."""
        def git(*args, **values):
            return run_git([*self.git, *args], env={**environment(), **AUTHOR}, **values).decode().strip()
        blob = git('hash-object', '-w', '--stdin', data=(text + '\n').encode())
        tree = git('mktree', data=f'100644 blob {blob}\tREADME\n'.encode())
        parents = [parent] if parent else []
        if base and git('rev-list', '--max-count=1', base, '^' + parent):
            parents.append(base)
        return git('commit-tree', tree, *(part for oid in parents for part in ('-p', oid)), '-m', text)

    def built(self):
        """An approved Work whose build ended and whose container is gone."""
        self.approve()
        run = self.begin()
        self.containers.step(run.id)
        self.finish_build(run)
        self.assertEqual(self.containers.step(run.id), 'released')
        self.assertEqual(self.last().ending, 'done', self.last())
        return run

    def published(self):
        self.assertEqual(self.push(self.built().id), 'published')
        return self.work()

    def push(self, run_id, visits=20):
        """Publish, over as many visits as it takes."""
        for _ in range(visits):
            result = self.effects.publish(run_id, dict(pr_title='Add alerts', commit_message='Add alerts', pr_body='Alerts work.'))
            if result != 'pending':
                break
            self.now += 31
        return result

    def judged(self):
        """Everything passed."""
        self.published()
        self.ran_and_passed()
        self.judge('reviewer')
        self.judge('security')
        return self.work()

    def judge(self, name, verdict='pass', findings=(), risks=(), provider='claude'):
        run = self.begin(name, provider=provider)
        self.containers.step(run.id)
        returns, payload = self.templates[name].returns, dict(verdict=verdict, findings=list(findings))
        if returns == 'security':
            payload.update(risks={area: area in risks for area in RISK_AREAS}, concern=None)
        self.finish(run, returns, payload)
        self.assertEqual(self.containers.step(run.id), 'released')
        self.assertEqual(self.last().ending, 'done', self.last())
        return self.last()

    def ran(self, conclusion='success', number=1):
        """What GitHub Actions shows for the newest head."""
        self.hub.actions = [dict(id=900 + number, run_number=number, run_attempt=1, head_sha=self.work().head_oid, status='completed',
                                 path='.github/workflows/ci.yml', workflow_id=77, event='pull_request', repository={'id': REPO},
                                 conclusion=conclusion, head_repository={'id': REPO}, check_suite_id=5,
                                 html_url='https://github.com/acme/project/actions')]

    def ran_and_passed(self):
        self.ran()
        work = self.work()
        self.do(works.record_check, work.id, 'tests', commit_oid=work.head_oid, base_oid=work.base_oid, scope_hash=work.scope_hash,
                verdict='pass', source=(901, 1, 1), now=self.now)
