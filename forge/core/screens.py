"""What the operator's screens read from the new store, and the one thing they may answer.

Every function takes the installation's root and returns None while the new store
is not selected.
"""
import time

from .board import board
from .people import Actor
from .store import selected
from .work import answer, snapshot


def board_view(root):
    store = selected(root)
    if store is None:
        return None
    with store.read_snapshot() as db:
        return board(snapshot(db))


def give_answer(root, work_id, *, ask_id, answer_id, login, clock=time.time):
    """The signed-in operator answers. The store checks and uses the question once, in one transaction."""
    store = selected(root)
    if store is None:
        return None
    with store.write() as db:
        return answer(db, work_id, ask_id=ask_id, answer_id=answer_id, actor=Actor(login, 'operator'), now=clock())


def runtime_view(root, *, clock=time.time):
    store = selected(root)
    if store is None:
        return None
    from ..factory.config import load
    from ..settings import digest
    config = load(root, database=store)
    with store.read_snapshot() as db:
        active = db.execute("SELECT 1 FROM runtime_controls WHERE name='factory_active' AND enabled=1").fetchone()
        seen = db.execute('SELECT MAX(heartbeat_at) FROM runtime_controls').fetchone()[0]
        return {'active': bool(active), 'runtime': config, 'runtime_revision': digest(config),
                'coding_accounts': coding_accounts(db, config, clock()), 'observation': {'at': seen, 'errors': []},
                'operator': None, 'actions': [], 'deployments': {}}


def save_runtime(root, config, revision, *, actor):
    store = selected(root)
    if store is None:
        return None
    from ..factory.config import save
    from ..mutation_audit import MutationAudit, request_context
    # The session is recorded in the store that signed it in, so name the person only.
    audit = MutationAudit(store, '/api/runtime')
    audit.details['actor'] = actor
    with request_context(audit):
        save(root, config, revision=revision, database=store)
    return runtime_view(root)


def coding_accounts(db, config, now, waiting=lambda: 0):
    """One row per provider in the pool. `waiting` counts the issues held up by a missing account.

    A failure stands until the account works again. That its rest is over says only that Forge tries it again.
    """
    accounts, pool, ready = [], config.get('provider_pool', []), config.get('provider_ready')
    for provider in dict.fromkeys(entry['provider'] for entry in pool):
        cooldown = db.execute('SELECT * FROM provider_cooldowns WHERE provider=? '
                              'ORDER BY observed_at DESC LIMIT 1', (provider,)).fetchone()
        login = db.execute("SELECT json_extract(details_json,'$.problem') FROM provider_observations WHERE provider=? AND id LIKE 'login-check:%' "
                           'ORDER BY observed_at DESC LIMIT 1', (provider,)).fetchone()
        verified = ready is None or any(entry['id'] in ready for entry in pool if entry['provider'] == provider)
        code = cooldown['reason_code'] if cooldown else None if verified else 'verification_required'
        status = {'blocked_auth': 'sign_in_expired', 'blocked_quota': 'quota'}.get(code, 'unavailable' if code else 'ok')
        accounts.append(dict(provider=provider, name=provider.capitalize(), ready=status == 'ok', status=status, reason_code=code,
                             since=cooldown['observed_at'] if cooldown else None, until=cooldown['retry_at'] if cooldown and cooldown['retry_at'] > now else None,
                             detail=login[0] if login else None, waiting_issues=waiting() if code else 0))
    return accounts
