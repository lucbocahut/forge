"""The only code that writes to GitHub.

Every write is saved as an intent first, its attempt is counted before it is
sent, and only a fresh read confirms it. The comment and the checks carry their
own marker and may be sent again. A commit or a merge that may have been sent is
only ever observed.

A build is published in steps by the kept publisher, in the publication tables.
Everything else is one row in `effects`.
"""
import json
import time
import uuid

from ..factory.github import GitHubBudgetExhausted, GitHubUnavailable
from ..factory.publisher_runtime import PublicationRuntime
from ..factory.source_inputs import digest
from ..request_metrics import RequestBudgetExhausted
from ..store.models import IdempotencyConflict, TransitionError
from ..store.publication_steps import PublicationSteps
from ..store.runtime import writable
from . import observe, work as works
from .containers import exclusive

UNSETTLED = ('sent', 'uncertain')
PERMIT_SECONDS = 60      # How old the last look at GitHub may be when a merge is sent.
RETRY_SECONDS, RETRY_CAP = 30, 900
MAX_REFUSALS = 3
UNCERTAIN_SECONDS = 900  # After this, an unclear merge is a problem for Forge.
REFUSED = frozenset({400, 401, 403, 404, 405, 409, 422})  # GitHub said no to exactly this request.
ROLES = {'review': 'review', 'security': 'audit'}         # The check names repositories already require.
# A finding is for the next builder. It is not published: the repository may be public.
SUMMARIES = {'pass': 'Passed.', 'changes': 'Changes are needed. Forge has the details.', 'ask': 'A person decides about this on the Forge board.'}
CONCLUSIONS = {'pass': 'success', 'changes': 'failure', 'ask': 'action_required'}


# What a Work should show on GitHub.

def announce(db, work, checks, now, *, status=None):
    """Save the intent of every check and of the comment this Work now calls for. Safe to repeat.

    `status` is the text from status.text(). An effect never changes once saved,
    so each new text is a new row; `flush` sends only the newest.
    """
    for check in checks:
        if (check.name in ROLES and check.verdict in CONCLUSIONS and work.pull_number
                and (check.commit_oid, check.base_oid, check.scope_hash) == (work.head_oid, work.base_oid, work.scope_hash)):
            marker = f'{work.id}:{check.name}:{check.commit_oid}:{check.base_oid}:{check.scope_hash[:12]}'
            _intend(db, work, f'check:{marker}:{check.verdict}:{".".join(map(str, check.source))}', 'check', dict(
                role=ROLES[check.name], pull=work.pull_number, head=check.commit_oid, marker=marker,
                conclusion=CONCLUSIONS[check.verdict], summary=SUMMARIES[check.verdict]), now)
    if status and work.issues:
        rows = db.execute("SELECT payload_json FROM effects WHERE work_id=? AND kind='comment' ORDER BY rowid", (work.id,)).fetchall()
        if not rows or json.loads(rows[-1][0])['body'] != status:
            _intend(db, work, f'status:{work.id}:{len(rows) + 1}', 'comment',
                    dict(number=work.issues[0].number, marker=f'forge-status {work.id}', body=status), now)


def _intend(db, work, key, kind, payload, now):
    if not db.execute('SELECT 1 FROM effects WHERE key=?', (key,)).fetchone():
        works.intend(db, work.id, key=key, kind=kind, payload=payload, now=now)


# The ledger the kept publisher works with.

class Publications(PublicationSteps):
    """Which Run may publish, and exactly what. The steps themselves are inherited."""

    def _ready(self, db, row):
        run = db.execute('SELECT r.*, l.released_at FROM runs r JOIN leases l ON l.run_id=r.id WHERE r.id=?',
                         (row['job_id'],)).fetchone()
        work = works.get(db, row['unit_id'])
        newest = db.execute("SELECT max(ordinal) FROM runs WHERE work_id=? AND returns='change'", (work.id,)).fetchone()[0]
        if (run is None or run['work_id'] != work.id or run['fence'] != row['execution_fence'] or run['ordinal'] != newest
                or run['ending'] != 'done' or not run['output_oid'] or run['released_at'] is None
                or run['scope_hash'] != work.scope_hash or not work.approved or work.state != 'building'
                or work.problem or any(issue.changed for issue in work.issues)):
            raise TransitionError('Only the last finished and cleaned up build of an approved Work is published')

    def queue(self, command, run_id, *, execution_fence, input_manifest, output, target, report):
        """Save the whole publication before its first step: this bundle, this tree, this branch."""
        identity, now = output.identity(), self.clock()
        row = dict(job_id=run_id, unit_id=command.unit_id, execution_fence=execution_fence)
        with self.store.write() as db:
            writable(db)
            self._ready(db, row)
            run = db.execute('SELECT output_oid FROM runs WHERE id=?', (run_id,)).fetchone()
            source = db.execute('SELECT source_digest FROM mirror_job_inputs WHERE job_id=?', (run_id,)).fetchone()
            if (output.head_oid != run['output_oid'] or source is None or source[0] != digest(output.source)
                    or digest(input_manifest) != output.source['manifest_digest']
                    or target['repository_id'] != output.source['repository_id']):
                raise TransitionError('The bundle is not the one this Run was captured with')
            saved = db.execute('SELECT id,output_digest,target_json FROM publication_intents WHERE job_id=?', (run_id,)).fetchone()
            if saved:
                if saved['output_digest'] != output.digest() or json.loads(saved['target_json']) != target:
                    raise IdempotencyConflict('This Run already publishes something else')
                return {'intent_id': saved['id']}
            identifier = str(uuid.uuid5(uuid.NAMESPACE_URL, 'forge:publication:' + run_id))
            encode = lambda value: json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)
            db.execute('INSERT INTO publication_intents(id,job_id,unit_id,execution_fence,input_manifest_json,output_digest,'
                       "output_json,target_json,report_json,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,'pending',?,?)",
                       (identifier, run_id, command.unit_id, execution_fence, encode(input_manifest), output.digest(),
                        encode(identity), encode(target), encode(report), now, now))
        return {'intent_id': identifier}

    def reopen(self, identifier):
        """The fault is fixed: try what GitHub refused once more. A commit that may have been sent stays closed."""
        intent = self.get(identifier)
        claim = intent['claim'] or {}
        if intent['status'] != 'blocked' or claim.get('code') == 'publication_uncertain' and claim.get('step') == 'commit':
            return
        with self.store.write() as db:
            writable(db)
            db.execute("UPDATE publication_steps SET status=CASE WHEN ?='publication_refused' THEN 'refused' ELSE status END,"
                       'retry_at=NULL,uncertain_since=NULL,escalation_at=NULL,updated_at=? '
                       "WHERE intent_id=? AND key=? AND status!='confirmed'",
                       (claim.get('code'), self.clock(), identifier, claim.get('step')))
            db.execute("UPDATE publication_intents SET status='pending',claim_json=NULL,version=version+1,updated_at=? WHERE id=?",
                       (self.clock(), identifier))


class Builds:
    """Finished builds, in the words of the kept publisher."""

    def __init__(self, store, captures, github):
        self.store, self.captures, self.github = store, captures, github

    def job(self, run_id):
        with self.store.read_snapshot() as db:
            run = db.execute('SELECT * FROM runs WHERE id=?', (run_id,)).fetchone()
            work = works.get(db, run['work_id'])
            row = db.execute('SELECT s.source_json FROM mirror_job_inputs i JOIN mirror_sources s ON s.digest=i.source_digest '
                             'WHERE i.job_id=?', (run_id,)).fetchone()
            saved = db.execute('SELECT input_manifest_json, target_json FROM publication_intents WHERE job_id=?', (run_id,)).fetchone()
        from .containers import _manifest
        branch = work.branch or 'forge/work-' + work.id
        target = json.loads(saved['target_json']) if saved else None
        item = dict(repo=work.repository, repo_id=work.repository_id)
        return dict(id=run_id, unit_id=work.id, unit_version=work.version, **item, branch=branch, target_branch=work.base_branch,
                    execution_fence=run['fence'], input_manifest=_manifest(run), source_input=json.loads(row[0]) if row else None,
                    members=[dict(issue_number=issue.number, repository_id=work.repository_id) for issue in work.issues],
                    publication_authorization=target['authorization'] if target else dict(
                        kind='forge_owned', branch=branch, expected_head_oid=work.head_oid, pull_number=work.pull_number,
                        author=self.github.identity('controller', work.repository_id),
                        replace_ref=work.head_oid is not None))

    def _ref(self, run_id):
        with self.store.read_snapshot() as db:
            return db.execute('SELECT log_ref FROM runs WHERE id=?', (run_id,)).fetchone()[0]

    def capture(self, run_id):
        with self.store.read_snapshot() as db:
            return {'result': {'output_commit': db.execute('SELECT output_oid FROM runs WHERE id=?', (run_id,)).fetchone()[0]}}

    def bundle(self, run_id):
        return self.captures.bundle(self._ref(run_id))


class GitHubEffects:
    def __init__(self, store, github, sources, captures, *, signing_capability, clock=time.time, reliability=None):
        self.store, self.github, self.clock = store, github, clock
        self.publications = Publications(store, clock=clock, reliability=reliability)
        self.runtime = PublicationRuntime(
            store, github, sources, jobs=Builds(store, captures, github), signing_capability=signing_capability,
            commands=self.publications, lock=self.lock, clock=clock, reliability=reliability)

    def lock(self):
        return exclusive(self.store.root / '.github-effects.lock')

    def _read(self, work_id):
        with self.store.read_snapshot() as db:
            snapshot = works.snapshot(db)
        work = next(w for w in snapshot.works if w.id == work_id)
        return work, tuple(c for c in snapshot.checks if c.work_id == work_id)

    # A build.

    def publish(self, run_id, report):
        """One pass -> 'published', 'pending', or the claim (a dict) that stopped it."""
        with self.store.read_snapshot() as db:
            intent = db.execute('SELECT id,status FROM publication_intents WHERE job_id=?', (run_id,)).fetchone()
        if intent and intent['status'] == 'blocked':
            self.publications.reopen(intent['id'])
        result = self.runtime.ensure(self.runtime.jobs.job(run_id), report)
        if result['status'] == 'blocked':
            return result['claim']
        if result['status'] != 'confirmed':
            return 'pending'
        receipt = result['receipt']
        with self.store.write() as db:
            work_id = db.execute('SELECT work_id FROM runs WHERE id=?', (run_id,)).fetchone()[0]
            work = works.get(db, work_id)
            works.published(db, work_id, version=work.version, branch=receipt['branch'], pull_number=receipt['pull_number'],
                            head_oid=receipt['head_oid'], base_oid=receipt['base_oid'], now=self.clock())
        return 'published'

    # The comment and the checks.

    def flush(self, work_id):
        """Send what is due for one Work. An effect that stays unclear is tried again later, more slowly."""
        with self.lock():
            with self.store.read_snapshot() as db:
                rows = [dict(row) for row in db.execute(
                    "SELECT * FROM effects WHERE work_id=? AND kind IN ('comment','check') "
                    "AND status IN ('intended','sent','uncertain') ORDER BY rowid", (work_id,))]
            work, _ = self._read(work_id)
            item = dict(repo=work.repository, repo_id=work.repository_id)
            newest = {self._subject(row): row['id'] for row in rows}
            for row in rows:
                if newest[self._subject(row)] != row['id']:
                    self._settle(row['id'], 'refused')  # Something newer replaces it.
                elif not row['attempts'] or self.clock() >= row['updated_at'] + min(
                        RETRY_CAP, RETRY_SECONDS * 2 ** min(row['attempts'] - 1, 10)):
                    self._count(row['id'])
                    try:
                        remote = getattr(self, '_' + row['kind'])(item, json.loads(row['payload_json']))
                    except (GitHubUnavailable, RequestBudgetExhausted):
                        self._settle(row['id'], 'uncertain')
                        raise
                    self._settle(row['id'], 'confirmed', remote)

    @staticmethod
    def _subject(row):
        payload = json.loads(row['payload_json'])
        return row['kind'], payload['marker']

    def _count(self, effect_id):
        """Before the request leaves: count it, and remember that it may have arrived."""
        with self.store.write() as db:
            writable(db)
            db.execute("UPDATE effects SET status='sent',attempts=attempts+1,updated_at=? WHERE id=?", (self.clock(), effect_id))

    def _settle(self, effect_id, status, remote_id=None):
        with self.store.write() as db:
            db.execute('UPDATE effects SET status=?,remote_id=?,updated_at=? WHERE id=?',
                       (status, None if remote_id is None else str(remote_id), self.clock(), effect_id))

    def _comment(self, item, payload):
        """One comment per Work: found by its marker, written by Forge itself, and edited from then on."""
        path, marker = f"/issues/{payload['number']}/comments", f"<!-- {payload['marker']} -->"
        logins, body = set(self.github.publishers('controller')), payload['body'] + '\n\n' + marker

        def found():
            return next((c for c in self.github.pages('controller', item, path)
                         if marker in (c.get('body') or '') and (c.get('user') or {}).get('login') in logins), None)
        mine = found()
        if mine is None:
            self.github.call('controller', item, 'POST', path, {'body': body})
        elif mine['body'] != body:
            self.github.call('controller', item, 'PATCH', f"/issues/comments/{mine['id']}", {'body': body})
        mine = found()
        if mine is None or mine['body'] != body:
            raise GitHubUnavailable('The comment is not there yet')
        return mine['id']

    def _check(self, item, payload):
        return self.github.check(item, payload['role'], {'head': payload['head'], 'pr': payload['pull']},
                                 payload['marker'], payload['conclusion'], payload['summary'])

    # The merge.

    def unsettled_merge(self, work_id):
        """A merge that may have been sent, whatever happened to the Work since."""
        with self.store.read_snapshot() as db:
            row = db.execute("SELECT * FROM effects WHERE work_id=? AND kind='merge' AND status IN ('sent','uncertain')",
                             (work_id,)).fetchone()
        return dict(row) if row else None

    @staticmethod
    def _pull_is(work, pr, head):
        return (pr.get('number') == work.pull_number and (pr.get('head') or {}).get('sha') == head
                and ((pr.get('head') or {}).get('repo') or {}).get('id') == work.repository_id
                and ((pr.get('base') or {}).get('repo') or {}).get('id') == work.repository_id
                and (pr.get('base') or {}).get('ref') == work.base_branch)

    def observe_merged(self, work, pr):
        """Finish the Work when this fresh read shows its pull request merged, by Forge or by a person."""
        if (pr.get('merged') is not True or not pr.get('merge_commit_sha')
                or not self._pull_is(work, pr, (pr.get('head') or {}).get('sha'))):
            return False
        effect, by, head = self.unsettled_merge(work.id), pr.get('merged_by') or {}, pr['head']['sha']
        actor = observe.actor(self.github, dict(repo=work.repository, repo_id=work.repository_id), by.get('login'), by.get('type'))
        with self.store.write() as db:
            done = works.merged(db, work.id, pull_number=pr['number'], head_oid=head, merge_oid=pr['merge_commit_sha'],
                                actor=actor, now=self.clock())
            if done and effect:
                sent = json.loads(effect['payload_json'])['head_oid'] == head
                db.execute('UPDATE effects SET status=?,remote_id=?,updated_at=? WHERE id=?',
                           ('confirmed' if sent else 'refused', pr['merge_commit_sha'], self.clock(), effect['id']))
        return done

    def settle_merge(self, work, pr):
        """Only observe a merge that may have been sent -> 'merged', 'gone', 'waiting' or 'stuck'."""
        if self.observe_merged(work, pr):
            return 'merged'
        effect = self.unsettled_merge(work.id)
        if effect is None:
            return 'gone'
        head = json.loads(effect['payload_json'])['head_oid']
        if pr.get('merged') is False and (pr.get('state') == 'closed' or (pr.get('head') or {}).get('sha') != head):
            self._settle(effect['id'], 'refused')  # That request named a head this pull request no longer has.
            return 'gone'
        if effect['status'] == 'sent':
            self._settle_unclear(effect['id'])
        return 'stuck' if self.clock() - effect['updated_at'] >= UNCERTAIN_SECONDS else 'waiting'

    def _settle_unclear(self, effect_id):
        """Keep the time it was sent, so the wait for an answer has an end."""
        with self.store.write() as db:
            db.execute("UPDATE effects SET status='uncertain' WHERE id=? AND status='sent'", (effect_id,))

    def merge(self, work_id, refresh):
        """One try -> 'merged', 'waiting', 'changed', 'refused' or 'stuck'.

        `refresh()` reads issues and checks from GitHub into the store again.
        It runs right before the request, and so does the last read of the pull request.
        """
        with self.lock():
            work, checks = self._read(work_id)
            item = dict(repo=work.repository, repo_id=work.repository_id)
            pr = self.github.pr(item, work.pull_number)
            if self.unsettled_merge(work_id):
                return self.settle_merge(work, pr)
            if self.observe_merged(work, pr):
                return 'merged'
            state = self._mergeable(work, pr, observe.base_tip(self.github, item, work.base_branch))
            if state != 'ready':
                return state
            key = f'merge:{work.id}:{work.head_oid}:{work.base_oid}:{work.scope_hash[:12]}'
            with self.store.write() as db:
                if not works.may_merge(work, checks):
                    return 'changed'
                _intend(db, work, key, 'merge', dict(head_oid=work.head_oid, base_oid=work.base_oid, pull=work.pull_number), self.clock())
                effect = dict(db.execute('SELECT * FROM effects WHERE key=?', (key,)).fetchone())
            if effect['status'] == 'refused':
                if effect['attempts'] >= MAX_REFUSALS:
                    return 'refused'
                if self.clock() < effect['updated_at'] + RETRY_SECONDS * 2 ** effect['attempts']:
                    return 'waiting'
            self._summary(work, item, key)
            seen_at = self.clock()
            refresh()
            fresh = self.github.pr(item, work.pull_number)
            if self.observe_merged(work, fresh):
                return 'merged'
            tip = observe.base_tip(self.github, item, work.base_branch)
            state = self._mergeable(work, fresh, tip)
            if state != 'ready':
                return state
            permit = dict(head=fresh['head']['sha'], base=tip, at=seen_at)
            if not self.claim_merge(work_id, effect['id'], permit):
                return 'changed'
            return self._send_merge(work, item, effect['id'])

    def summarize(self, work_id):
        """Everything passed, but in this repository a person merges: say so with the summary check."""
        work, checks = self._read(work_id)
        if works.may_merge(work, checks):
            self._summary(work, dict(repo=work.repository, repo_id=work.repository_id),
                          f'merge:{work.id}:{work.head_oid}:{work.base_oid}:{work.scope_hash[:12]}')

    def _summary(self, work, item, key):
        self.github.check(item, 'controller', {'head': work.head_oid, 'pr': work.pull_number}, key, 'success',
                          'Every required check passed for this exact version.')

    def _mergeable(self, work, pr, tip):
        # The pull request's own base commit can be old, so the branch itself is read.
        if (not self._pull_is(work, pr, work.head_oid) or tip != work.base_oid
                or pr.get('state') != 'open' or pr.get('merged') or pr.get('draft') is not False):
            return 'changed'
        return 'ready' if pr.get('mergeable') is True else 'waiting'

    def claim_merge(self, work_id, effect_id, permit):
        """The last check and the count of the attempt, in one transaction. True: the request may leave now."""
        now = self.clock()
        with self.store.write() as db:
            writable(db)
            snapshot = works.snapshot(db)
            work = next(w for w in snapshot.works if w.id == work_id)
            other = db.execute("SELECT 1 FROM effects e JOIN works w ON w.id=e.work_id WHERE w.repository_id=? "
                               "AND e.kind='merge' AND e.status IN ('sent','uncertain')", (work.repository_id,)).fetchone()
            row = db.execute('SELECT * FROM effects WHERE id=?', (effect_id,)).fetchone()
            payload = json.loads(row['payload_json'])
            if (other or row['status'] not in ('intended', 'refused') or not now - PERMIT_SECONDS <= permit['at'] <= now
                    or not works.may_merge(work, tuple(c for c in snapshot.checks if c.work_id == work_id))
                    or not (permit['head'] == payload['head_oid'] == work.head_oid)
                    or not (permit['base'] == payload['base_oid'] == work.base_oid)):
                return False
            db.execute("UPDATE effects SET status='sent',attempts=attempts+1,updated_at=? WHERE id=?", (now, effect_id))
        return True

    def _send_merge(self, work, item, effect_id):
        try:
            self.github.merge({**item, 'candidate': {'pr': work.pull_number, 'head': work.head_oid}})
        except (GitHubUnavailable, RequestBudgetExhausted) as error:
            pr = self.github.pr(item, work.pull_number)
            if self.observe_merged(work, pr):
                return 'merged'
            if getattr(error, 'status', None) in REFUSED and pr.get('merged') is False:
                self._settle(effect_id, 'refused')
                return 'waiting'
            self._settle_unclear(effect_id)
            return 'waiting'
        # A success code is not a merge. Only this read is.
        if self.observe_merged(work, self.github.pr(item, work.pull_number)):
            return 'merged'
        self._settle_unclear(effect_id)
        return 'waiting'
