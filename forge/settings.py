"""Portable configuration, GitHub access observations, and explicit activation.

Configuration is operator intent; the access observation is replaceable. An
unknown/failed observation never silently removes configured repositories.
"""
import argparse
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
import fcntl
from functools import cached_property
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time

from .store.configuration import Configuration
from .store.runtime import writable
from .app_access import (AppClient, AccessError, ROLE_PERMISSIONS, OPTIONAL_PERMISSIONS, REPO_PATTERN,
                         lacks, missing_permissions, recommended_permissions)

ROLES = tuple(ROLE_PERMISSIONS)
DEFAULT = {'version': 1, 'sync_interval_seconds': 300, 'access_max_age_seconds': 900,
           'connections': {}, 'repositories': []}
# Optional: Apps a role used before it moved to the single Forge App. They stay
# resolvable so earlier check runs, reviews and PR authorship remain history,
# never a current credential.
OPTIONAL = ('retired_apps',)


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate configuration key: ' + key)
        result[key] = value
    return result


def read_json(path):
    return json.loads(Path(path).read_text(), object_pairs_hook=_object)


def deployment(value):
    """The confirmed deployment profile; only an operator confirmation writes it."""
    from .deployments import STRATEGIES, host  # Deferred: the store pulls in the runner.
    def texts(item, keys):
        return (isinstance(item, dict) and set(item) == set(keys)
                and all(item[key] is None or isinstance(item[key], str) for key in keys))
    if (not isinstance(value, dict)
            or set(value) != {'strategy', 'deploy', 'domain', 'exposure', 'workflows_digest', 'confirmed_at', 'exposure_issue'}
            or value['strategy'] not in STRATEGIES
            or not texts(value['deploy'], ('workflow', 'environment', 'trigger'))
            or not texts(value['exposure'], ('kind', 'path', 'field', 'header'))
            or value['exposure']['kind'] not in ('health', 'header', 'none')
            or not isinstance(value['workflows_digest'], str) or not value['workflows_digest']
            or type(value['confirmed_at']) not in (int, float)
            or (value['exposure_issue'] is not None
                and (type(value['exposure_issue']) is not int or value['exposure_issue'] <= 0))):
        raise ValueError('A deployment profile needs a strategy, deploy workflow, exposure, and the digest it was read from')
    host(value['domain'])
    return value


def validate(config):
    if (not isinstance(config, dict) or set(config) - set(OPTIONAL) != set(DEFAULT)
            or type(config.get('version')) is not int or config['version'] != 1):
        raise ValueError('Expected version 1 settings with connections, repositories, and sync limits')
    for key in ('sync_interval_seconds', 'access_max_age_seconds'):
        if type(config[key]) is not int or not 30 <= config[key] <= 86400:
            raise ValueError(key + ' must be between 30 and 86400')
    if config['access_max_age_seconds'] < config['sync_interval_seconds']:
        raise ValueError('Access maximum age must be at least the sync interval')
    connections = config['connections']
    if not isinstance(connections, dict) or set(connections) - set(ROLES):
        raise ValueError('Connection roles must be build, review, audit, or controller')
    for role, value in connections.items():
        if not isinstance(value, dict) or set(value) not in ({'app_id', 'installation_id', 'private_key_env'}, {'app_id', 'installation_ids', 'private_key_env'}):
            raise ValueError(role + ': provide App ID, installation ID(s), and private key environment reference')
        ids = value.get('installation_ids', [value.get('installation_id')])
        if not isinstance(ids, list) or not 1 <= len(ids) <= 20:
            raise ValueError(role + ': provide one to twenty installation IDs')
        if any(type(v) is not int or not 0 < v < 2**53 for v in [value['app_id'], *ids]) or len(set(ids)) != len(ids):
            raise ValueError(role + ': App and installation IDs must be distinct positive integers')
        if not isinstance(value['private_key_env'], str) or not re.fullmatch(r'[A-Z][A-Z0-9_]{0,127}', value['private_key_env']):
            raise ValueError(role + ': private_key_env must be an environment variable name, not a secret')
    # Roles may share one App only by sharing the controller's exact connection:
    # that is the single Forge App. Any other reuse is an ambiguous identity.
    controller = connections.get('controller')
    for role, value in connections.items():
        others = [other for name, other in connections.items() if name != role and other['app_id'] == value['app_id']]
        if others and (value != controller or any(other != value for other in others)):
            raise ValueError('Use a distinct App for each role, or point every role at the one Forge App')
    if 'retired_apps' in config:
        retired_apps(config['retired_apps'], connections)
    if not isinstance(config['repositories'], list) or len(config['repositories']) > 10000:
        raise ValueError('repositories must be a bounded list')
    ids, names = set(), set()
    for row in config['repositories']:
        if (not isinstance(row, dict) or set(row) - {'deployment', 'mirror_denied_repositories', 'github_protection'} != {'id', 'name', 'enabled'}
                or type(row['id']) is not int or row['id'] <= 0
                or type(row['enabled']) is not bool or not isinstance(row['name'], str)
                or not REPO_PATTERN.fullmatch(row['name'])):
            raise ValueError('Each repository needs a GitHub numeric id, owner/name, and enabled boolean')
        if row.get('github_protection', 'required') not in ('required', 'optional'):
            raise ValueError('GitHub protection must be required or optional')
        if 'deployment' in row:
            deployment(row['deployment'])
        if 'mirror_denied_repositories' in row:
            mirror_denied_repositories(row['mirror_denied_repositories'])
        if row['id'] in ids or row['name'].lower() in names:
            raise ValueError('Duplicate repository configuration')
        ids.add(row['id']); names.add(row['name'].lower())
    return config


def retired_apps(value, connections=None):
    """Historical App identities: readable evidence, never a minting credential."""
    if not isinstance(value, list) or len(value) > 16:
        raise ValueError('Retired Apps must be a bounded list')
    seen = set()
    active = {c['app_id'] for c in (connections or {}).values()}
    for row in value:
        if (not isinstance(row, dict) or set(row) != {'app_id', 'slug', 'roles', 'retired_at'}
                or type(row['app_id']) is not int or not 0 < row['app_id'] < 2**53
                or row['slug'] is not None and (not isinstance(row['slug'], str) or not re.fullmatch(r'[A-Za-z0-9-]{1,100}', row['slug']))
                or not isinstance(row['roles'], list) or not row['roles'] or any(r not in ROLES for r in row['roles'])
                or len(set(row['roles'])) != len(row['roles'])
                or type(row['retired_at']) not in (int, float)):
            raise ValueError('Each retired App needs an App ID, its slug if known, its former roles and when it retired')
        if row['app_id'] in seen or row['app_id'] in active:
            raise ValueError('A retired App cannot also be active or listed twice')
        seen.add(row['app_id'])
    return value


def retired_for(config, role):
    """Former App identities for a role, oldest first."""
    role = 'controller' if role == 'recovery' else role
    return [row for row in config.get('retired_apps', []) if role in row['roles']]


def mirror_denied_repositories(value):
    """Explicit project restrictions; both numeric IDs and names remain binding."""
    if not isinstance(value, list) or len(value) > 2048:
        raise ValueError('Mirror deny list must be a bounded list')
    names, identities = set(), set()
    for row in value:
        if (not isinstance(row, dict) or set(row) not in ({'canonical_name'}, {'canonical_name', 'repository_id'})
                or not isinstance(row['canonical_name'], str) or not REPO_PATTERN.fullmatch(row['canonical_name'])
                or 'repository_id' in row and (type(row['repository_id']) is not int or row['repository_id'] <= 0)):
            raise ValueError('Mirror deny entries require owner/name and an optional numeric repository ID')
        name, identifier = row['canonical_name'].lower(), row.get('repository_id')
        if name in names or identifier is not None and identifier in identities:
            raise ValueError('Duplicate mirror deny entry')
        names.add(name)
        if identifier is not None:
            identities.add(identifier)
    return value


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.settings-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(value, stream, indent=2)
            stream.write('\n'); stream.flush(); os.fsync(stream.fileno())
        os.replace(name, path)
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        if os.path.exists(name):
            os.unlink(name)


class Settings:
    def __init__(self, root, *, client=None, clock=time.time, scope=None):
        from .configuration_authority import ConfigurationAuthority
        self.authority = ConfigurationAuthority(root, scope=scope)
        self.database = self.authority.database
        self.root = self.authority.path
        self.scope = self.authority.scope
        self.state = self.root / 'state' / 'github-access'
        if client is not None:
            self.client = client
        self.clock = clock

    @cached_property
    def client(self):
        # Saved evidence can be projected without opening credentials. Explicit
        # discovery initializes its client once, before parallel role requests.
        from .credentials import Credentials
        return AppClient(environ=Credentials(self.authority.root).environment())

    @property
    def domain(self):
        return self.authority.domain('factory.json')

    def load(self):
        return self.config_snapshot()[0]

    def configured(self):
        return Configuration(self.database).get(self.domain) is not None

    def generation(self):
        with self.database.read_snapshot() as db:
            row = db.execute("SELECT generation FROM setup_instances WHERE scope='live'").fetchone()
            return row[0] if row else ''

    @staticmethod
    def _generation(db, expected):
        if expected is not None:
            row = db.execute("SELECT generation FROM setup_instances WHERE scope='live'").fetchone()
            if (row[0] if row else '') != expected:
                raise ValueError('Factory setup changed while the operation was running')

    def config_snapshot(self):
        row = Configuration(self.database).get(self.domain)
        return (validate(row['settings']) if row else json.loads(json.dumps(DEFAULT)),
                row['revision'] if row else 0)

    def save_config(self, config, *, expected_generation=None, expected_revision=None):
        validate(config)
        if expected_revision is None:
            _, expected_revision = self.config_snapshot()
        with self.database.write() as db:
            writable(db)
            self._generation(db, expected_generation)
            from .install_scope import check_repositories_in
            check_repositories_in(db, config['repositories'])
            Configuration(self.database, clock=self.clock).replace_in(
                db, self.domain, config, expected_revision=expected_revision)
            if self.scope == 'live':
                # Only a real change counts as switching off.
                db.execute('UPDATE repositories SET enabled=0 WHERE enabled=1 AND id NOT IN (SELECT value FROM json_each(?))',
                           (json.dumps([repo['id'] for repo in config['repositories'] if repo['enabled']]),))
                for repo in config['repositories']:
                    db.execute('INSERT INTO repositories(id,full_name,enabled) VALUES(?,?,?) '
                               'ON CONFLICT(id) DO UPDATE SET full_name=excluded.full_name,enabled=excluded.enabled',
                               (repo['id'], repo['name'], int(repo['enabled'])))

    def observation(self):
        with self.database.read_snapshot() as db:
            result = {'roles': {}}
            header = db.execute('SELECT details_json FROM runtime_controls WHERE name=?', (self.scope + ':access',)).fetchone()
            if header:
                result.update(json.loads(header[0]))
            for row in db.execute('SELECT * FROM access_role_observations WHERE scope=?', (self.scope,)):
                value = {**json.loads(row['details_json']), 'status': row['status'], 'observed_at': row['observed_at']}
                rows = db.execute('SELECT * FROM access_repository_observations WHERE scope=? AND role=? ORDER BY position',
                                  (self.scope, row['role'])).fetchall()
                if rows or row['status'] == 'ok':
                    value['repositories'] = [dict(id=r['repository_id'], name=r['full_name'], archived=bool(r['archived']),
                                                  disabled=bool(r['disabled'])) for r in rows]
                result['roles'][row['role']] = value
            return result

    def save_observation(self, value, *, expected_generation=None):
        with self.database.write() as db:
            writable(db)
            self._generation(db, expected_generation)
            for role, row in value['roles'].items():
                details = {k: v for k, v in row.items() if k not in {'status', 'observed_at', 'repositories'}}
                db.execute('INSERT INTO access_role_observations VALUES(?,?,?,?,?) '
                           'ON CONFLICT(scope,role) DO UPDATE SET status=excluded.status,observed_at=excluded.observed_at,details_json=excluded.details_json',
                           (self.scope, role, row['status'], row['observed_at'], json.dumps(details, allow_nan=False)))
                db.execute('DELETE FROM access_repository_observations WHERE scope=? AND role=?', (self.scope, role))
                for index, repo in enumerate(row.get('repositories', [])):
                    db.execute('INSERT INTO access_repository_observations VALUES(?,?,?,?,?,?,?)',
                               (self.scope, role, repo['id'], repo['name'], int(repo.get('archived', False)),
                                int(repo.get('disabled', False)), index))
            self._control(db, self.scope + ':access', {k: v for k, v in value.items() if k != 'roles'})

    def _control(self, db, name, value):
        db.execute('INSERT INTO runtime_controls(name,heartbeat_at,updated_at,details_json) VALUES(?,?,?,?) '
                   'ON CONFLICT(name) DO UPDATE SET generation=generation+1,heartbeat_at=excluded.heartbeat_at,'
                   'updated_at=excluded.updated_at,details_json=excluded.details_json',
                   (name, value.get('observed_at', value.get('finished_at')), self.clock(), json.dumps(value, allow_nan=False)))

    def sync(self):
        with self.database.read_snapshot() as db:
            row = db.execute('SELECT details_json FROM runtime_controls WHERE name=?', (self.scope + ':access_sync',)).fetchone()
            return json.loads(row[0]) if row else {'status': 'never'}

    def save_sync(self, value):
        with self.database.write() as db:
            writable(db)
            self._control(db, self.scope + ':access_sync', value)

    def paused(self):
        with self.database.read_snapshot() as db:
            row = db.execute("SELECT enabled FROM runtime_controls WHERE name='factory_paused'").fetchone()
            return bool(row and row[0])

    @contextmanager
    def locked(self, name, *, blocking=True):
        self.state.mkdir(parents=True, exist_ok=True)
        with open(self.state / (name + '.lock'), 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
            yield

    def save(self, config, revision):
        if self.paused():
            raise ValueError('Factory reset is in progress')
        validate(config)
        with self.locked('config'):
            generation = self.generation()
            previous_config, storage_revision = self.config_snapshot()
            if revision != digest(previous_config):
                raise ValueError('Settings changed; reload before saving')
            # Access checks use the NEW connection configuration. Replacing an
            # App cannot inherit the previous App's successful observation.
            view = self.view(config=config)
            rows = {r['id']: r for r in view['repositories']}
            old = {r['id']: r for r in previous_config['repositories']}
            for row in config['repositories']:
                previous = old.get(row['id'], {})
                newly_enabled = row['enabled'] and (not previous.get('enabled') or previous.get('name') != row['name'])
                if newly_enabled and not rows[row['id']]['access_ready']:
                    raise ValueError(row['name'] + ': verify access for every role before enabling')
                # Initial onboarding stores a selection in its non-live setup
                # directory; its activation step has its own readiness gate.
                if newly_enabled and self.scope != 'setup' and not rows[row['id']]['protection_ready']:
                    raise ValueError(row['name'] + ': finish repository setup and check again before enabling')
            self.save_config(config, expected_generation=generation, expected_revision=storage_revision)
        return self.view()

    def refresh(self):
        if self.paused():
            return False
        try:
            with self.locked('sync', blocking=False):
                if self.paused():
                    return False
                config, previous = self.load(), self.observation()
                generation = self.generation()
                client = self.client if config['connections'] else None
                start = self.clock()
                self.save_sync({'status': 'running', 'started_at': start})
                def collect(role):
                    connection = config['connections'].get(role)
                    if not connection:
                        return role, {'status': 'not_configured', 'observed_at': self.clock()}
                    row = {'connection': digest(connection), 'observed_at': self.clock()}
                    try:
                        row.update(client.discover(connection), status='ok')
                    except Exception as error:
                        reason = str(error) if isinstance(error, AccessError) else 'Access sync failed; retry or inspect server configuration'
                        old = previous['roles'].get(role, {})
                        # Retain last known inventory ONLY for the same identity.
                        if old.get('connection') == row['connection']:
                            row.update({k: old[k] for k in ('repositories', 'app_slug', 'account', 'installation_url', 'permissions') if k in old})
                        row.update(status='unknown', reason=reason)
                    row['observed_at'] = self.clock()
                    return role, row
                # Roles that share the single Forge App observe it once.
                unique = {}
                for role in ROLES:
                    connection = config['connections'].get(role)
                    unique.setdefault(digest(connection) if connection else role, role)
                with ThreadPoolExecutor(max_workers=4) as pool:
                    observed = dict(pool.map(collect, unique.values()))
                roles = {role: dict(observed[unique[digest(config['connections'][role]) if config['connections'].get(role) else role]])
                         for role in ROLES}
                if self.paused():
                    return False
                self.save_observation({'roles': roles, 'observed_at': self.clock()}, expected_generation=generation)
                self.save_sync({'status': 'complete', 'finished_at': self.clock()})
                return True
        except BlockingIOError:
            return False

    def _repository_views(self, config, *, runtime=None):
        observation, now = self.observation(), self.clock()
        role_views, inventories = {}, {}
        candidates = {r['id']: dict(r) for r in config['repositories']}
        for role in ROLES:
            connection = config['connections'].get(role)
            row = observation['roles'].get(role, {})
            matches = bool(connection and row.get('connection') == digest(connection))
            age = now - row.get('observed_at', 0) if type(row.get('observed_at')) in (int, float) else float('inf')
            status = row.get('status', 'unknown') if matches else ('unknown' if connection else 'not_configured')
            if status == 'ok' and not 0 <= age <= config['access_max_age_seconds']:
                status = 'stale'
            inventory = row.get('repositories', []) if matches else []
            inventories[role] = {r['id']: r for r in inventory}
            for repo in inventory:
                candidates.setdefault(repo['id'], {**repo, 'enabled': False})
            missing = missing_permissions(role, row.get('permissions', {})) if matches else []
            if status == 'ok' and missing:
                status = 'missing_permissions'
            role_views[role] = {'status': status, 'missing_permissions': missing,
                                'required_permissions': ROLE_PERMISSIONS[role],
                                'recommended_permissions': OPTIONAL_PERMISSIONS.get(role, {}),
                                'missing_recommended': recommended_permissions(role, row.get('permissions', {})) if matches else [],
                                'reason': lacks(missing) if status == 'missing_permissions' else row.get('reason') if matches else None,
                                'observed_at': row.get('observed_at') if matches else None,
                                'installation_url': row.get('installation_url') if matches else None,
                                'app_slug': row.get('app_slug') if matches else None}
        repositories = []
        configured = {r['id'] for r in config['repositories']}
        for identifier, repo in candidates.items():
            access = {}
            for role in ROLES:
                status = role_views[role]['status']
                observed = inventories[role].get(identifier)
                if status == 'ok':
                    status = ('missing_access' if not observed else
                              'name_changed' if observed['name'].lower() != repo['name'].lower() else
                              'archived' if observed.get('archived') or observed.get('disabled') else 'ready')
                access[role] = status
            ready = all(s == 'ready' for s in access.values())
            repositories.append({'id': identifier, 'name': repo['name'], 'enabled': repo['enabled'],
                                 'configured': identifier in configured, 'access': access,
                                 'access_ready': ready, 'dispatch_allowed': repo['enabled'] and ready})
        from .repository_setup import RepositorySetup
        repositories = RepositorySetup(self).views(repositories, config, runtime=runtime)
        for row in repositories:
            row['dispatch_allowed'] = row['enabled'] and row['access_ready'] and row['protection_ready']
        return role_views, sorted(repositories, key=lambda r: r['name'].lower())

    def repository_views(self, *, runtime):
        """Read repository readiness with the projection's validated runtime."""
        with self.database.read_session():
            return self._repository_views(self.load(), runtime=runtime)[1]

    def view(self, *, config=None):
        with self.database.read_session():
            return self._view(config)

    def _view(self, config):
        config = self.load() if config is None else validate(config)
        role_views, repositories = self._repository_views(config)
        sync = self.sync()
        # A server crash must not leave the UI permanently showing "refreshing".
        try:
            with self.locked('sync', blocking=False):
                if sync.get('status') == 'running':
                    sync = {**sync, 'status': 'interrupted'}
        except BlockingIOError:
            pass
        return {'config': config, 'revision': digest(config), 'configured': self.configured(),
                'roles': role_views, 'repositories': repositories,
                'sync': sync, 'config_file': 'factory.json'}

    def admission(self, repo):
        if self.scope == 'live' and self.paused():
            return {'allowed': False, 'reason': 'factory_paused'}
        with self.database.read_snapshot() as db:
            flags = dict(db.execute("SELECT name,enabled FROM runtime_controls WHERE name IN ('onboarding_active','factory_active')"))
        if self.scope == 'live' and flags.get('onboarding_active') and not flags.get('factory_active'):
            return {'allowed': False, 'reason': 'setup_not_started'}
        if not self.configured():
            return {'allowed': False, 'reason': 'settings_unavailable'}
        row = next((r for r in self.view()['repositories'] if r['name'].lower() == repo.lower()), None)
        if not row or not row['enabled']:
            return {'allowed': False, 'reason': 'repository_not_enabled'}
        # This is the access gate. The supervisor independently checks live protection.
        return {'allowed': row['access_ready'], 'reason': 'access_verified' if row['access_ready'] else 'github_access_unverified',
                'roles': row['access']}

    def start_refresh(self):
        thread = threading.Thread(target=self.refresh_all, daemon=True)
        thread.start()

    def refresh_all(self):
        from .repository_setup import RepositorySetup
        if self.refresh():
            return RepositorySetup(self).check()
        return False

    def watch(self):
        while True:
            try:
                if self.configured():
                    self.refresh_all()
                interval = self.load()['sync_interval_seconds']
            except (OSError, ValueError):
                interval = 300
            time.sleep(interval)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['show', 'sync', 'validate', 'watch', 'mirror', 'project'])
    parser.add_argument('--root', required=True, help='Directory containing factory.json and state/')
    parser.add_argument('--repo-id', type=int, help='Numeric project repository ID for mirror policy or project')
    parser.add_argument('--mac-runner', help='project: the number of its Mac runner on GitHub, or none')
    parser.add_argument('--plan', choices=['on', 'off'], help='project: group its open issues, with a parent issue on GitHub for each group')
    parser.add_argument('--revision', help='Current settings revision, required to change mirror policy')
    parser.add_argument('--denied-json', help='Replace mirror deny list with this JSON array; omit to read')
    args = parser.parse_args(argv)
    settings = Settings(args.root)
    try:
        if args.command == 'mirror':
            from .repository_setup import RepositorySetup
            if args.repo_id is None:
                raise ValueError('--repo-id is required')
            setup = RepositorySetup(settings)
            if args.denied_json is not None:
                if not args.revision:
                    raise ValueError('--revision is required to change mirror policy')
                result = setup.mirror_policy(args.repo_id, args.revision, json.loads(args.denied_json))
            else:
                result = setup.view(args.repo_id)
            print(json.dumps(result, indent=2))
            return 0
        if args.command == 'project':
            from .core.projects import command
            if args.repo_id is None:
                raise ValueError('--repo-id is required')
            print(json.dumps(command(args.root, args.repo_id, args.mac_runner, args.plan), indent=2))
            return 0
        if args.command == 'watch':
            settings.watch()
            return
        if args.command == 'sync':
            if not settings.configured():
                raise ValueError('factory.json does not exist')
            started = settings.refresh()
            result = settings.view()
            print(json.dumps(result, indent=2))
            if not started:
                return 2
            return 0 if result['config']['connections'] and all(
                result['roles'][role]['status'] == 'ok' for role in result['config']['connections']) else 1
        if args.command == 'validate':
            if not settings.configured():
                raise ValueError('factory.json does not exist')
            settings.load()
            print('Configuration is valid')
        else:
            print(json.dumps(settings.view(), indent=2))
    except (ValueError, OSError) as error:
        parser.exit(1, f'Settings unavailable: {error}\n')


if __name__ == '__main__':
    # Use the canonical module's classes, the ones every other module imports.
    from forge.settings import main as canonical_main
    raise SystemExit(canonical_main())
