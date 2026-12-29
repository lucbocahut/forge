"""The planner's turn for one repository: read its open issues, start a planner, and put groups on GitHub.

planner.py decides everything and touches only the store. This module gives it what
GitHub shows and sends what it wants, on every pass of the engine.
"""
from ..factory.github import GitHubUnavailable
from . import observe, planner, projects, templates, work as works
from .github_effects import RETRY_CAP, RETRY_SECONDS, admit

MAX_GIVEN = 40            # Issues for one planner run. The rest waits for the next one.
MAX_TEXT = 150_000        # Characters of issue text for one run.


def step(engine, item):
    with engine.store.read_snapshot() as db:
        if not projects.plans(db, item['repo_id']):
            return
    repository = engine.repositories[item['repo_id']]
    public, base_branch = repository.get('private') is not True, repository['default_branch']
    config, read_at = engine.config(), engine.clock()
    issues, hold = observe.open_issues(engine.github, item, repository['node_id']), tuple(config['hold_labels'])
    with engine.store.write() as db:
        waiting = planner.refresh(db, item['repo_id'], issues=issues, read_at=read_at, public=public,
                                  base_branch=base_branch, now=engine.clock(), hold=hold)
        grouped = {i.number for w in works.snapshot(db).works if w.repository_id == item['repo_id'] and w.state == 'planned'
                   and not w.approval and len(w.issues) > 1 for i in w.issues}
        for issue in issues:
            if issue.number in grouped and config['ready_label'] in issue.labels:  # Says on the board why nothing starts.
                planner.alone(db, item['repo_id'], issue.number, issues=issues, base_branch=base_branch, now=engine.clock(), hold=hold)
    _send(engine, item, public)
    _start(engine, item, waiting, public, base_branch)


# A planner run.

def _given(waiting):
    """The oldest that fit in one run, and always one."""
    given, size = [], 0
    for issue in waiting[:MAX_GIVEN]:
        size += len(issue.title) + len(issue.body)
        if given and size > MAX_TEXT:
            break
        given.append(issue)
    return given


def _start(engine, item, waiting, public, base_branch):
    template = next((t for t in engine.templates if t.returns == 'plan'), None)
    with engine.store.read_snapshot() as db:
        runs = works.planner_runs(db, item['repo_id'], engine.clock() - planner.DAY_SECONDS)
        if template is None or not planner.due(waiting, runs, now=engine.clock(), minutes=template.minutes):
            return
        # Approved work comes first: a planner never takes the last place from it.
        busy = any(w.approval and w.state != 'finished' for w in works.snapshot(db).works)
    slots = engine.free_slots()
    entry, missing = engine.choose(template, engine._pool())
    if entry is None or missing or len(slots) <= busy or not engine.containers.room(entry['provider'], entry['model']):
        return  # The next pass looks again. Nobody waits for it: `ready` works without a plan.
    given, base = _given(waiting), observe.base_tip(engine.github, item, base_branch)
    with engine.store.write() as db:
        admit(db, repository_id=item['repo_id'])
        run = works.start_run(db, None, version=None, repository_id=item['repo_id'], template=template, provider=entry['provider'],
                              model=entry['model'], input_oid=base, base_oid=base, slot=slots[0], container=engine.container(),
                              saw=planner.saw(given, public), now=engine.clock())
        engine.containers.captures.begin(run.id, template, templates.launch(
            None, run, templates=engine.templates, repository=(item['repo_id'], item['repo']), issues=given))
    engine.containers.step(run.id)


# Groups on GitHub.

def _due(engine, db, repository_id):
    return [dict(row) for row in db.execute(
        "SELECT e.* FROM effects e JOIN works w ON w.id=e.work_id WHERE w.repository_id=? AND e.kind='issue' AND (e.status='intended' "
        "OR e.status='uncertain' AND e.payload_json ->> '$.do'='close') ORDER BY e.rowid", (repository_id,))
            if not row['attempts'] or engine.clock() >= row['updated_at'] + min(RETRY_CAP, RETRY_SECONDS * 2 ** min(row['attempts'] - 1, 10))]


def _send(engine, item, public):
    effects, github = engine.effects, engine.github
    with engine.store.read_snapshot() as db:
        if not _due(engine, db, item['repo_id']):
            return
    with effects.lock():
        with engine.store.read_snapshot() as db:
            rows = _due(engine, db, item['repo_id'])
        for row in rows:
            public = effects._public(item)  # Read again right before each one: its text is for these readers.
            with engine.store.write() as db:
                admit(db, repository_id=item['repo_id'])
                wanted = planner.claim(db, row['id'], public=public, now=engine.clock())
            if wanted is None:
                continue
            number = None
            with effects._unclear(row['id']):
                if wanted['do'] == 'create':
                    number = github.call('controller', item, 'POST', '/issues', dict(title=wanted['title'], body=wanted['body'])).get('number')
                    if type(number) is not int:
                        raise GitHubUnavailable('The new issue has no number')
                elif wanted['do'] == 'link':
                    issue = github.call('controller', item, 'GET', f"/issues/{wanted['issue']}")
                    github.call('controller', item, 'POST', f"/issues/{wanted['parent']}/sub_issues", dict(sub_issue_id=issue.get('id')))
                else:
                    github.call('controller', item, 'PATCH', f"/issues/{wanted['parent']}", dict(state='closed', state_reason='completed'))
            if wanted['do'] == 'create':
                with engine.store.write() as db:
                    planner.created(db, row['work_id'], number, now=engine.clock())
            else:
                effects._settle(row['id'], 'confirmed')
