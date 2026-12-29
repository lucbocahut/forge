"""What a person set for one project: the Mac that builds it, and whether Forge plans its issues.

    bin/forge settings project --root ROOT --repo-id ID [--mac-runner NUMBER|none] [--plan on|off]
"""
import json

from ..store.configuration import Configuration
from . import mac


class ProjectError(ValueError):
    pass


def _get(db, domain, repository_id):
    row = db.execute('SELECT settings_json FROM configuration WHERE domain=? AND subject=? AND active=1', (domain, str(repository_id))).fetchone()
    return json.loads(row[0]) if row else {}


def mac_runner(db, repository_id):
    """GitHub's number for the runner that setup made for this project, or None."""
    return _get(db, 'mac_runner', repository_id).get('id')


def plans(db, repository_id):
    """Whether Forge groups the open issues here, which makes parent issues on GitHub. Off until a person turns it on."""
    return _get(db, 'planning', repository_id).get('on') is True


def view(db, repository_id):
    return dict(repository_id=repository_id, mac_runner=mac_runner(db, repository_id), plan=plans(db, repository_id))


def _save(store, db, domain, repository_id, value):
    before = db.execute('SELECT revision FROM configuration WHERE domain=? AND subject=? AND active=1', (domain, str(repository_id))).fetchone()
    Configuration(store).replace_in(db, domain, value, subject=str(repository_id), expected_revision=before[0] if before else 0)


def set_plan(store, repository_id, on):
    with store.write() as db:
        _known(db, repository_id)
        _save(store, db, 'planning', repository_id, {'on': bool(on)})


def _known(db, repository_id):
    row = db.execute('SELECT full_name,enabled FROM repositories WHERE id=?', (repository_id,)).fetchone()
    if row is None:
        raise ProjectError('Forge does not know this project. Add it in Settings first, and leave it off')
    return row


def set_mac_runner(store, github, repository_id, number):
    """Save it after GitHub confirmed it. The project must be off: which tests GitHub runs is read when it is switched on."""
    def off(db):
        row = _known(db, repository_id)
        if row['enabled']:
            raise ProjectError('Switch the project off first')
        if db.execute("SELECT 1 FROM works WHERE repository_id=? AND state!='finished'", (repository_id,)).fetchone():
            raise ProjectError('This project has unfinished work, which was approved without this change')
        return dict(repo_id=repository_id, repo=row['full_name'])
    with store.read_snapshot() as db:
        item = off(db)
    if number is not None:
        repository = github.call('controller', item, 'GET', '')
        if repository.get('id') != repository_id or repository.get('private') is not True:
            raise ProjectError('A Mac builds only private projects')
        runner = github.call('controller', item, 'GET', f'/actions/runners/{number}')
        if runner.get('id') != number or mac.LABEL not in {label.get('name') for label in runner.get('labels') or ()}:
            raise ProjectError(f'Runner {number} of this project is not a Forge Mac')
    with store.write() as db:
        off(db)
        _save(store, db, 'mac_runner', repository_id, {'id': number})


def command(root, repository_id, runner=None, plan=None):
    """For `bin/forge settings project` -> what is set now."""
    from ..factory.config import load
    from ..factory.github import GitHub
    from ..settings import Settings
    from .store import required
    store = required(root)
    if runner is not None:
        if runner != 'none' and not (runner.isdecimal() and int(runner) > 0):
            raise ProjectError('--mac-runner takes the number that setup.sh printed, or none')
        settings = Settings(root)
        set_mac_runner(store, GitHub(settings, load(root)), repository_id, None if runner == 'none' else int(runner))
    if plan is not None:
        set_plan(store, repository_id, plan == 'on')
    with store.read_snapshot() as db:
        return view(db, repository_id)
