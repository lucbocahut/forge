"""What the installer may say about its test issue: only what Forge itself saved."""
from ..store.runtime import required
from . import work as works


def proof(root, *, repository, number, started_at, clock):
    """`merged` only for a Work made after `started_at` that a Forge build, review and GitHub's own merge finished."""
    result = dict(status='waiting', observed_at=clock(), repository=repository, number=number,
                  candidate=None, evidence=None, attempts={'total': 0, 'charged_failures': 0})
    with required(root).read_snapshot() as db:
        row = db.execute('SELECT w.id,w.merge_oid FROM works w JOIN work_issues i ON i.work_id=w.id WHERE '
                         'i.repository_id=? AND i.number=? ORDER BY w.created_at DESC LIMIT 1', (repository['id'], number)).fetchone()
        if row is None:
            return result
        work = works.get(db, row['id'])
        runs = list(db.execute('SELECT id,returns,ending FROM runs WHERE work_id=? ORDER BY ordinal', (work.id,)))
        merge = db.execute("SELECT id FROM effects WHERE work_id=? AND kind='merge' AND status='confirmed'", (work.id,)).fetchone()
    done = {run['returns']: run['id'] for run in runs if run['ending'] == 'done'}
    result.update(work_state=work.state, attempts={'total': len(runs), 'charged_failures': sum(run['ending'] == 'failed' for run in runs)})
    if work.problem or work.ask:
        result['reason'] = work.problem or work.ask.question
    if work.pull_number:
        result['candidate'] = dict(id=work.id, pull_number=work.pull_number, head_sha=work.head_oid,
                                   base_sha=work.base_oid, merge_sha=row['merge_oid'])
    if work.outcome == 'merged' and work.created_at >= started_at and {'change', 'verdict'} <= set(done):
        result.update(status='merged', evidence=dict(
            merge_effect_id=merge and merge['id'], confirmed_at=work.moved_at, approval_hold_observed=merge is None,
            role_jobs=dict(build=done['change'], review=done['verdict'], audit=done.get('security'))))
    return result
