"""What was sent and that nobody follows any more: read back and settled, never sent.

The loop settles what it sends for the Works it brings forward. It does not visit
a repository that was switched off, or a publication whose Work has a problem or
a changed issue. An answer that was lost there is looked for here. Without it, a
read that began RETIRE_SECONDS after the request left proves that it never
arrived, because no request lives that long.
"""
import json

from ..factory.github import GitHubUnavailable
from . import work as works

OPEN = "('sent','uncertain')"


def left(effects):
    """The Works with something to settle here."""
    now = effects.clock()
    with effects.store.read_snapshot() as db:
        ids = {row[0] for row in db.execute(f'SELECT work_id FROM effects WHERE status IN {OPEN}')}
        return sorted({key for key in ids if _effects(effects, db, works.get(db, key), now)}
                      | {row['unit_id'] for row in _publications(effects, db)})


def settle(effects, work_id):
    with effects.lock():
        with effects.store.read_snapshot() as db:
            work = works.get(db, work_id)
            rows = _effects(effects, db, work, effects.clock())
            intents = [row['id'] for row in _publications(effects, db) if row['unit_id'] == work_id]
        item = dict(repo=work.repository, repo_id=work.repository_id)
        for row in rows:
            _effect(effects, work, item, row)
        for identifier in intents:
            _publication(effects, item, effects.publications.get(identifier))


def _effects(effects, db, work, now):
    from .github_effects import STATUS_SECONDS, enabled, owned  # It imports this module.
    off, done = not enabled(db, work.repository_id), work.state == 'finished'
    unseen = off or done and now - work.moved_at > STATUS_SECONDS or work.pull_number and not owned(db, work)
    return [dict(row) for row in db.execute(f'SELECT * FROM effects WHERE work_id=? AND status IN {OPEN} ORDER BY rowid', (work.id,))
            if (off or done if row['kind'] == 'merge' else unseen and row['kind'] in ('comment', 'check'))]


def _publications(effects, db):
    return [row for row in db.execute(f"SELECT * FROM publication_intents WHERE status IN ('working','uncertain') "
                                      f"OR status='pending' AND {works._BEGUN}").fetchall() if not effects.publications.wanted(db, row)]


def _effect(effects, work, item, row):
    read_at, payload = effects.clock(), json.loads(row['payload_json'])
    gone = read_at - row['updated_at'] >= works.RETIRE_SECONDS
    if row['kind'] == 'merge':
        effects.settle_merge(work, effects.github.pr(item, work.pull_number), read_at)
    elif row['kind'] == 'check':
        found = effects.check(item, payload, observe_only=True)
        if found or gone:
            effects._settle(row['id'], 'confirmed' if found else 'refused', found)
    else:
        mine, marker = effects.find_comment(work, item)
        with effects.store.write() as db:
            text, revision = db.execute('SELECT body,revision FROM comments WHERE work_id=?', (work.id,)).fetchone()
            if mine and revision == payload['revision'] and mine['body'] == text + '\n\n' + marker:
                works.status_shown(db, work.id, revision=revision, remote_id=mine['id'], now=effects.clock())
            elif gone:
                db.execute("UPDATE effects SET status='refused',updated_at=? WHERE id=?", (effects.clock(), row['id']))
                if revision == payload['revision']:
                    db.execute("UPDATE comments SET body='' WHERE work_id=?", (work.id,))  # The same text is then new again.


def _publication(effects, item, intent):
    ledger, waiting, missing = effects.publications, False, None
    for key, step in intent['steps'].items():
        if key.startswith('read:'):
            if step['status'] != 'confirmed':
                ledger.record_step(intent['id'], key, {'observed_at': effects.clock()}, resume=False)
        elif step['status'] == 'sending':
            read_at = effects.clock()
            receipt = _arrived(effects, item, intent, key)
            if receipt:
                ledger.record_step(intent['id'], key, receipt, resume=False)
            elif read_at - step['updated_at'] < works.RETIRE_SECONDS:
                waiting = True
            else:
                missing = key
    if not waiting:  # `reopen` goes on from here, once this may be published again. An unclear commit stays closed.
        ledger.block(intent['id'], dict(code='publication_uncertain' if missing == 'commit' else 'publication_stopped', step=missing))


def _arrived(effects, item, intent, key):
    """The receipt of this step when GitHub shows its effect, or None."""
    target, call = intent['target'], lambda path: effects.github.call('controller', item, 'GET', path)
    marker = 'Forge-Publication: ' + intent['id']
    kind, _, oid = key.partition(':')
    try:
        if kind in ('blob', 'tree'):
            return {'sha': oid} if call(f'/git/{kind}s/{oid}').get('sha') == oid else None
        if key in ('ref', 'initial_ref', 'commit'):
            head = effects.runtime.publisher._ref(item, target['branch'])
            if key == 'commit':  # One that no branch names cannot be found.
                commit = call('/git/commits/' + head) if head else {}
                same = marker in commit.get('message', '') and commit['tree']['sha'] == intent['output']['tree_oid']
                return {'sha': head} if same else None
            wanted = intent['steps']['commit']['receipt']['sha'] if key == 'ref' else intent['output']['source_input']['base_oid']
            return {'head_oid': head} if head == wanted else None
        for pr in effects.pulls(item, target['branch']):
            if marker in (pr.get('body') or '') and (pr.get('user') or {}).get('login') in effects.github.publishers('controller'):
                return {'number': pr['number']}
    except GitHubUnavailable as error:
        if error.status != 404:
            raise
    return None
