"""The installer's own test issue: its exact text, and the plan that approved it."""
import json

from ..store.canonical import manifest_hash

TITLE = 'Verify Forge installation with a documentation change'


def marker(binding):
    return '<!-- forge-install-smoke:' + manifest_hash(binding) + ' -->'


def body(binding):
    return (marker(binding) + '\n\nCreate `.forge/smoke/' + binding['intent_digest'][:12] + '.md` documenting that this '
            'Forge installation completed its normal issue-to-merge pipeline. Keep this change documentation-only. '
            'Acceptance: the file exists, explains the smoke check in a short paragraph, and contains no credentials. '
            'Use the repository\'s normal checks, independent Review and Audit, and configured merge approval policy.')


def approved_in(db):
    """The whole scope the approved installation plan covers, and who approved it.

    None once setup is done. The branch is the default one when the issue was made.

    An existing issue that a person chose (`binding.number`) is not the
    installer's own: it needs a `ready` label like any other.
    """
    def read(domain):
        row = db.execute("SELECT c.settings_json FROM configuration c JOIN setup_instances s ON s.scope='live' "
                         "AND s.phase IN ('setup','active') AND c.subject=s.generation "
                         "WHERE c.domain=? AND c.active=1", (domain,)).fetchone()
        return json.loads(row[0]) if row else None
    issue, plan = read('installation_smoke_issue'), read('installation_smoke')
    if not issue or not plan or plan['phase'] != 'pending' or issue['binding']['number'] is not None:
        return None
    binding, approved = issue['binding'], plan['binding']
    if not issue.get('base_branch') or approved['number'] != issue['number'] or any(
            binding[key] != approved[key] for key in ('intent_digest', 'repository', 'setup_id', 'generation')):
        return None
    scope = dict(repository_id=binding['repository']['id'], issues=[(issue['number'], TITLE, body(binding))], goal=TITLE,
                 done_when=[], risk='low', needs=[], base_branch=issue['base_branch'])
    return scope, 'operator:installation:' + binding['setup_id']
