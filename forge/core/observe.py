"""What GitHub says right now, read into the core's own objects. Never writes."""
from dataclasses import dataclass
from urllib.parse import quote

from ..factory.github import GitHubUnavailable
from ..store.remote_time import instant
from . import mac, planner
from .people import Actor, is_person
from .types import Check, Finding, ProblemNext

LATE = 30 * 60           # Seconds a workflow may take to appear for a new head.

GROUP = '''query IssueGroup($id: ID!) { node(id: $id) { ... on Issue {
  number lastEditedAt repository { databaseId }
  subIssues(first: 50) { pageInfo { hasNextPage } nodes {
    number title body state lastEditedAt repository { databaseId }
    timelineItems(last: 1, itemTypes: [RENAMED_TITLE_EVENT]) { nodes { ... on RenamedTitleEvent { createdAt } } } } }
  timelineItems(last: 1, itemTypes: [SUB_ISSUE_ADDED_EVENT, SUB_ISSUE_REMOVED_EVENT]) { nodes {
    ... on SubIssueAddedEvent { createdAt } ... on SubIssueRemovedEvent { createdAt } } } } } }'''

OPEN_ISSUES = '''query OpenIssues($id: ID!, $after: String) { node(id: $id) { ... on Repository { databaseId
  issues(states: OPEN, first: 100, after: $after, orderBy: {field: CREATED_AT, direction: ASC}) {
    pageInfo { hasNextPage endCursor } nodes { number title body createdAt updatedAt author { login __typename }
      labels(first: 50) { nodes { name } } parent { number repository { databaseId } } subIssuesSummary { total } } } } } }'''


@dataclass(frozen=True)
class Ready:
    """A `ready` label by a person, and exactly what it covers."""
    title: str
    issues: tuple        # (number, title, body): the issue itself, or those below it.
    actor: Actor
    labeled_at: float
    edited_at: float | None
    parent: int | None = None  # The issue with the label, when it is a group.
    members: tuple = ()        # Every issue below it, open or closed.
    body: str = ''             # The text of the issue with the label.


def ready(github, item, issue, label):
    """-> Ready, or None when this label approves nothing. The store checks the order of the times again."""
    item = {**item, 'number': issue['number']}
    found = []

    def person(event):
        found.append(actor(github, item, event.get('login'), event['__typename']))
        return is_person(found[-1])
    approval = github.ready_approval(item, issue, label, person)
    if approval is None:
        return None
    group = _group(github, item, issue)
    if group is None:
        return None
    members, below, times = group
    times = [time for time in (approval['edited_at'], *times) if time is not None]
    return Ready(issue['title'], below or ((issue['number'], issue['title'], issue.get('body') or ''),),
                 found[-1], approval['at'], max(times, default=None), issue['number'] if members else None, members, issue.get('body') or '')


def actor(github, item, login, kind):
    """GitHub's own words about someone. Only people.is_person draws a conclusion from them."""
    permission = ''
    if login and kind == 'User':
        try:
            permission = str(github.call('controller', item, 'GET', f'/collaborators/{login}/permission').get('permission'))
        except GitHubUnavailable as error:
            if error.status != 404:
                raise
    return Actor(login, 'github', kind or '', permission)


def _group(github, item, issue):
    """(every issue below this one, the open ones with their text, every edit of the list and of each issue),
    or None for no approval."""
    try:
        node = github.graphql('controller', item, GROUP, {'id': issue['node_id']})['node']
        below = node['subIssues']
        if (node['number'] != issue['number'] or below['pageInfo']['hasNextPage']
                or any(i['repository']['databaseId'] != item['repo_id'] for i in (node, *below['nodes']))):
            return None
        times = [row['createdAt'] for part in (node, *below['nodes']) for row in part['timelineItems']['nodes']]
        times += [i['lastEditedAt'] for i in below['nodes']]
        still_open = tuple((i['number'], i['title'], i['body'] or '') for i in below['nodes'] if i['state'] == 'OPEN')
        if below['nodes'] and not still_open:
            return None  # The group is done. Its parent alone is not a request.
        return (tuple(sorted(i['number'] for i in below['nodes'])), still_open, [instant(time).timestamp() for time in times if time])
    except (KeyError, TypeError, ValueError):
        return None


def members(github, item, parent):
    """Every issue below `parent` right now, open or closed. Raises unless the list is complete."""
    issue = github.call('controller', item, 'GET', f'/issues/{parent}')
    try:
        node = github.graphql('controller', item, GROUP, {'id': issue['node_id']})['node']
        below = node['subIssues']
        numbers = tuple(sorted(i['number'] for i in below['nodes'] if i['repository']['databaseId'] == item['repo_id']))
        if (issue['number'], node['number'], node['repository']['databaseId']) == (parent, parent, item['repo_id']) \
                and below['pageInfo']['hasNextPage'] is False and len(numbers) == len(below['nodes']):
            return numbers
    except (KeyError, TypeError):
        pass
    raise GitHubUnavailable('The list of a group could not be read')


def open_issues(github, item, node_id):
    """Every open issue, oldest first. Raises unless the list is complete."""
    ours, issues, after = set(github.publishers('controller')), [], None
    try:
        while True:
            node = github.graphql('controller', item, OPEN_ISSUES, {'id': node_id, 'after': after})['node']
            if node['databaseId'] != item['repo_id']:
                raise GitHubUnavailable('The repository could not be read')
            for i in node['issues']['nodes']:
                author, parent = i['author'] or {}, i['parent']
                if parent:  # 0: below an issue of another repository.
                    parent = parent['number'] if parent['repository']['databaseId'] == item['repo_id'] else 0
                issues.append(planner.Open(
                    i['number'], i['title'], i['body'] or '', instant(i['updatedAt']).timestamp(),
                    tuple(label['name'] for label in i['labels']['nodes']), parent, i['subIssuesSummary']['total'] > 0,
                    author.get('__typename') == 'Bot' and author['login'] + '[bot]' in ours, instant(i['createdAt']).timestamp()))
            page = node['issues']['pageInfo']
            if not page['hasNextPage']:
                return tuple(issues)
            after = page['endCursor']
    except (KeyError, TypeError, ValueError):
        raise GitHubUnavailable('The open issues could not be read') from None


# Tests and Mac builds, read by workflow file and app. A name proves nothing.

def base_tip(github, item, branch):
    value = github.call('controller', item, 'GET', '/git/ref/heads/' + quote(branch))
    oid = ((value or {}).get('object') or {}).get('sha')
    if (value or {}).get('ref') != 'refs/heads/' + branch or not oid:
        raise GitHubUnavailable('The base branch could not be read')
    return oid


def has_workflows(github, item, oid, apart=()):
    """Whether this commit has a .github/workflows folder with more than the files in `apart`. Only a 404 for the folder of a commit that
    can be read before and after it says no: GitHub also answers 404 while access is gone."""
    def readable():
        if _get(github, item, '/git/commits/' + oid).get('sha') != oid:
            raise GitHubUnavailable('The commit could not be read')
    readable()
    try:
        files = _get(github, item, '/contents/.github/workflows?ref=' + oid)
    except GitHubUnavailable as error:
        if error.status != 404:
            raise
        readable()
        return False
    return not isinstance(files, list) or not files or any(file.get('path') not in apart for file in files)


def _get(github, item, path):
    return github.call('controller', item, 'GET', path)


def workflow_id(github, item, workflow):
    """GitHub's own number of a workflow file, or None when it knows no such workflow."""
    try:
        return _get(github, item, '/actions/workflows/' + quote(workflow.rsplit('/', 1)[1])).get('id')
    except GitHubUnavailable as error:
        if error.status == 404:
            return None
        raise


def workflow_runs(github, item, work):
    value = _get(github, item, f'/actions/runs?head_sha={work.head_oid}&per_page=100')
    if not isinstance(value.get('workflow_runs'), list):
        raise GitHubUnavailable('Workflow runs are malformed')
    return value['workflow_runs']


def _suite(github, item, run):
    return github.call('controller', item, 'GET', f"/check-suites/{int(run['check_suite_id'])}")


def _jobs(github, item, run):
    return _get(github, item, f"/actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs?per_page=100").get('jobs') or []


def tests(github, item, work, runs, workflow, workflow_id, now):
    """-> mac.Reading for the newest run of the project's test workflow on the exact head."""
    run = mac.newest(work, runs, workflow_id=workflow_id, workflow=workflow)

    def reading(verdict, findings=(), problem=None, text=''):
        check = Check(work.id, 'tests', work.head_oid, work.base_oid, work.scope_hash, verdict, now, tuple(findings),
                      url=run.get('html_url') if run else None, source=mac.source(run) if run else ())
        return mac.Reading(check, ProblemNext(problem, text) if problem else None)

    name = workflow.rsplit('/', 1)[1]
    gone = ' If you removed all workflows of this project on purpose, switch it off and on again in Settings.'
    if workflow_id is None:
        return reading('pending', (), 'tests-missing', f'This project has no workflow {name} that runs its tests.' + gone)
    if run is None:
        if now - work.moved_at < LATE:
            return reading('pending')
        return reading('pending', (), 'tests-not-started', f'GitHub did not start the tests in {name}.' + gone)
    if ((_suite(github, item, run).get('app') or {}).get('id')) != mac.GITHUB_ACTIONS_APP:
        return reading('pending', (), 'tests-other-app', 'The test result did not come from GitHub Actions.')
    if run.get('status') != 'completed':
        return reading('pending')
    if run.get('conclusion') == 'success':
        return reading('pass')
    if run.get('conclusion') not in ('failure', 'timed_out'):
        return reading('pending', (), 'tests-not-finished', 'The tests stopped before they gave a result.')
    failed = [Finding(workflow, None, 'Failed: ' + ' / '.join(
        [str(job.get('name'))[:200], *(str(step.get('name'))[:200] for step in job.get('steps') or ()
                                      if step.get('conclusion') == 'failure')]) + f" ({job.get('html_url') or ''})")
              for job in _jobs(github, item, run) if job.get('conclusion') in ('failure', 'timed_out')][:mac.MAX_FINDINGS]
    return reading('changes', failed or [Finding(workflow, None, 'The tests failed. ' + (run.get('html_url') or ''))])


def _blob(github, item, path, oid):
    try:
        return github.call('controller', item, 'GET', f'/contents/{path}?ref={oid}').get('sha')
    except GitHubUnavailable as error:
        if error.status == 404:
            return None
        raise


def mac_build(github, item, work, runs, workflow_id, runner_id, now):
    run, extra = mac.newest(work, [run for run in runs if mac.same_pull(work, run)], workflow_id=workflow_id), {}
    if run is not None:
        extra = dict(suite=_suite(github, item, run), jobs=_jobs(github, item, run))
        if run.get('conclusion') == 'failure':
            extra['artifacts'] = _get(github, item, f"/actions/runs/{run['id']}/artifacts").get('artifacts') or []
    return mac.read(work, run, now=now, published_at=work.moved_at, workflow_id=workflow_id, runner_id=runner_id,
                    workflow_blob=_blob(github, item, mac.WORKFLOW, work.head_oid),
                    trusted_blob=_blob(github, item, mac.WORKFLOW, work.base_oid), **extra)


def stale(work, now):
    """The Mac builds the head itself. Without the newest base in it, that head can never pass."""
    return Check(work.id, 'mac', work.head_oid, work.base_oid, work.scope_hash, 'changes', now, (merge_base(work, work.base_oid),),
                 source=(0, 2 ** 31, 0))


def merge_base(work, base):
    return Finding('', None, f'Merge commit {base}, the newest version of {work.base_branch}, into this work first and '
                             'resolve what conflicts.')
