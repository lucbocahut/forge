"""The board: Work, Run and Check as `GET /api/board` shows them.

A projection and nothing more. Every value is a field of one of the three, so
the board can never say something the store does not hold.
"""
from .plain import clean
from .work import LAPSED


def board(snapshot):
    """types.Snapshot -> the JSON of `GET /api/board`."""
    works = sorted(snapshot.works, key=lambda work: -work.moved_at if work.state == 'finished' else work.position)
    return {'version': snapshot.version, 'works': [_work(work, snapshot) for work in works]}


def _work(work, snapshot):
    page = 'https://github.com/' + work.repository
    runs = [run for run in snapshot.runs if run.work_id == work.id]
    # The store counts all runs of a Work; people count builds and reviews apart.
    nth = {run.id: sum(other.template == run.template and other.ordinal <= run.ordinal for other in runs) for run in runs}
    live = next((run for run in runs if run.state != 'ended'), None)
    return {
        'id': work.id,
        'goal': clean(work.goal),
        'repository': work.repository,
        'state': work.state,
        'approved': work.approval.source if work.approved else None,
        'issues': [{'number': issue.number, 'title': clean(issue.title), 'url': f'{page}/issues/{issue.number}',
                    'changed': issue.changed} for issue in work.issues],
        'run': live and {'template': live.template, 'ordinal': nth[live.id], 'started_at': live.started_at},
        'runs': [{'template': run.template, 'ordinal': nth[run.id], 'ending': run.ending,
                  'started_at': run.started_at, 'ended_at': run.ended_at} for run in runs],
        'checks': _checks(work, snapshot.checks),
        'why': LAPSED if work.lapsed else None,
        'problem': work.problem and clean(work.problem),
        'ask': work.ask and _ask(work.ask),
        'pull_url': f'{page}/pull/{work.pull_number}' if work.pull_number else None,
        'outcome': work.outcome,
        'moved_at': work.moved_at,
    }


def _checks(work, checks):
    """The verdicts on the exact commit, base and scope a merge would use.

    A required check that has not spoken is pending; one not required is None.
    """
    exact = (work.id, work.head_oid, work.base_oid, work.scope_hash)
    spoken = {check.name: check.verdict for check in checks
              if (check.work_id, check.commit_oid, check.base_oid, check.scope_hash) == exact}
    return {name: spoken.get(name, 'pending') if name in work.required else None
            for name in ('tests', 'review', 'security', 'mac')}


def _ask(ask):
    # What an answer does, and what it was bound to, stay on the server.
    return {'id': ask.id, 'about': ask.about, 'question': ask.question,
            'answers': [{'id': answer.id, 'label': answer.label, 'then': answer.then} for answer in ask.answers],
            'if_silent': ask.if_silent, 'details': ask.details}
