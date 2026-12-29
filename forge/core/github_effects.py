"""The only code that writes to GitHub.

Every write is saved as an intent first, its attempt is counted before it is
sent, and only a fresh read confirms it. The comment and the checks carry their
own marker and may be sent again. A commit or a merge that may have been sent is
only ever observed.

A build is published in steps by the kept publisher, in the publication tables.
Everything else is one row in `effects`.
"""
from contextlib import contextmanager
import json
import time
from urllib.parse import quote
import uuid

from ..factory.github import GitHubBudgetExhausted, GitHubUnavailable
from ..factory.publisher_runtime import PublicationRuntime
from ..factory.source_inputs import digest
from ..publication_artifacts import PublicationClaim
from ..request_metrics import RequestBudgetExhausted
from ..store.db import StoreError
from ..store.models import IdempotencyConflict, TransitionError
from ..store.publication_steps import PublicationSteps
from ..store.runtime import writable
from . import observe, unattended, work as works
from .containers import exclusive

PERMIT_SECONDS = 60      # How old the last look at GitHub may be when a merge is sent.
RETRY_SECONDS, RETRY_CAP = 30, 900
MAX_REFUSALS = 3
STATUS_SECONDS = 24 * 60 * 60  # How long a finished Work is still shown on GitHub.
COMMENT_SECONDS = 300    # Longer than any request can live: only then is a comment that is not listed not there.
RETIRE_SECONDS = works.RETIRE_SECONDS
MAX_LOST = 3             # Merges of one head that never arrived, before it is Forge's to look at.
UNCERTAIN_SECONDS = 900  # After this, an unclear merge is a problem for Forge.
REFUSED = frozenset({400, 401, 403, 404, 405, 409, 422})  # GitHub said no to exactly this request.
ROLES = {'review': 'review', 'security': 'audit'}         # The check names repositories already require.
# A finding is for the next builder. It is not published: the repository may be public.
SUMMARIES = {'pass': 'Passed.', 'changes': 'Changes are needed. Forge has the details.', 'ask': 'A person decides about this on the Forge board.'}
CONCLUSIONS = {'pass': 'success', 'changes': 'failure', 'ask': 'action_required'}


MODES = ('running', 'paused', 'draining')


class Paused(TransitionError):
    """Forge was told to start or send nothing. That is no failure."""


def mode_in(db):
    row = db.execute("SELECT cursor FROM runtime_controls WHERE name='engine'").fetchone()
    return row[0] if row and row[0] in MODES else 'paused'


def enabled(db, repository_id):
    return db.execute('SELECT 1 FROM repositories WHERE id=? AND enabled=1', (repository_id,)).fetchone() is not None


def admit(db, begun=False, repository_id=None):
    """Call it in the transaction that saves a Run or claims an effect. Draining still finishes what has `begun`.
    Nothing is sent to a repository that was switched off."""
    mode = mode_in(db)
    if repository_id is not None and not enabled(db, repository_id):
        raise Paused('switched off')
    if mode == 'paused' or mode == 'draining' and not begun:
        raise Paused(mode)


def begun(db, now):
    """Whether a draining Forge will still send something: a check or a comment that was intended and is not confirmed."""
    waiting = db.execute("SELECT DISTINCT e.work_id FROM effects e JOIN works w ON w.id=e.work_id JOIN repositories r ON r.id=w.repository_id "
                         "WHERE e.kind IN ('comment','check') AND e.status IN ('intended','sent','uncertain') AND r.enabled=1 "
                         "AND (w.state!='finished' OR w.moved_at>=?)", (now - STATUS_SECONDS,)).fetchall()
    return any(not work.pull_number or owned(db, work) for work in (works.get(db, row[0]) for row in waiting))


def owned(db, work):
    """Whether Forge's own publication receipt names the pull request of this Work."""
    rows = db.execute('SELECT r.receipt_json FROM publication_receipts r JOIN publication_intents i ON i.id=r.intent_id '
                      'WHERE i.unit_id=?', (work.id,))
    return any(tuple(map(json.loads(row[0]).get, ('repository_id', 'branch', 'pull_number')))
               == (work.repository_id, work.branch, work.pull_number) for row in rows)


# What a Work should show on GitHub.

def announce(db, work, checks, now, *, status=None):
    """Save the intent of every check and of the comment this Work now calls for. Safe to repeat.

    `status` is the text from status.text(). The store sends only the newest one.
    """
    for check in works.standing(work, checks).values() if owned(db, work) else ():
        if check.name in ROLES and check.verdict in CONCLUSIONS and work.pull_number:
            marker = f'{work.id}:{check.name}:{check.commit_oid}:{check.base_oid}:{check.scope_hash[:12]}'
            _intend(db, work, f'check:{marker}:{check.verdict}:{".".join(map(str, check.source))}', 'check', dict(
                role=ROLES[check.name], pull=work.pull_number, head=check.commit_oid, marker=marker,
                conclusion=CONCLUSIONS[check.verdict], summary=SUMMARIES[check.verdict]), now)
    if status and work.issues:
        works.show_status(db, work.id, body=status, now=now)


def _intend(db, work, key, kind, payload, now):
    """Once. Only what was given up while Forge was switched off is wanted again, as a new effect."""
    before = db.execute('SELECT status FROM effects WHERE work_id=? AND kind=? AND substr(key||?,1,?)=? ORDER BY rowid',
                        (work.id, kind, ':again', len(key) + 6, key + ':again')).fetchall()
    if not before or before[-1]['status'] == 'refused' and work.state != 'finished':
        works.intend(db, work.id, key=f'{key}:again{len(before)}' if before else key, kind=kind, payload=payload, now=now)


# The ledger the kept publisher works with.

class Publications(PublicationSteps):
    """Which Run may publish, and exactly what. The steps themselves are inherited."""

    def _ready(self, db, row):
        admit(db, begun=True)
        if not self.wanted(db, row):
            raise TransitionError('Only the last finished and cleaned up build of an approved Work is published')

    def wanted(self, db, row):
        run = db.execute('SELECT r.*, l.released_at FROM runs r JOIN leases l ON l.run_id=r.id WHERE r.id=?',
                         (row['job_id'],)).fetchone()
        work = works.get(db, row['unit_id'])
        newest = db.execute("SELECT max(ordinal) FROM runs WHERE work_id=? AND returns='change'", (work.id,)).fetchone()[0]
        return not (run is None or run['work_id'] != work.id or run['fence'] != row['execution_fence'] or run['ordinal'] != newest
                or run['ending'] != 'done' or not run['output_oid'] or run['released_at'] is None
                or run['scope_hash'] != work.scope_hash or not work.approved or work.state != 'building'
                or work.problem or any(issue.changed for issue in work.issues) or not enabled(db, work.repository_id))

    def queue(self, command, run_id, *, execution_fence, input_manifest, output, target, report):
        """Save the whole publication before its first step: this bundle, this tree, this branch."""
        identity, now = output.identity(), self.clock()
        row = dict(job_id=run_id, unit_id=command.unit_id, execution_fence=execution_fence)
        with self.store.write() as db:
            writable(db)
            admit(db)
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
        """The fault is fixed: try what GitHub refused once more. A commit that may have been sent stays closed.

        Nothing changes when this publication moved on since it was read.
        """
        intent = self.get(identifier)
        claim = intent['claim'] or {}
        if intent['status'] != 'blocked' or claim.get('code') == 'publication_uncertain' and claim.get('step') == 'commit':
            return
        with self.store.write() as db:
            writable(db)
            admit(db, begun=True)
            if not db.execute("UPDATE publication_intents SET status='pending',claim_json=NULL,version=version+1,updated_at=? "
                              "WHERE id=? AND status='blocked' AND version=?", (self.clock(), identifier, intent['version'])).rowcount:
                return
            db.execute("UPDATE publication_steps SET status=CASE WHEN ?='publication_refused' THEN 'refused' ELSE status END,"
                       'retry_at=NULL,uncertain_since=NULL,escalation_at=NULL,updated_at=? '
                       "WHERE intent_id=? AND key=? AND status!='confirmed'",
                       (claim.get('code'), self.clock(), identifier, claim.get('step')))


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
        """Only what was compared with the keys its worker had."""
        ref = self._ref(run_id)
        keys = self.captures.capture(ref).get('keys')
        if keys != 'absent':
            raise PublicationClaim(**(keys or {'code': 'keys_unchecked'}))
        return self.captures.bundle(ref)


class GitHubEffects:
    def __init__(self, store, github, sources, captures, *, signing_capability, clock=time.time, reliability=None):
        self.store, self.github, self.clock = store, github, clock
        self.automatic = lambda repository_id: False  # The engine says where Forge merges without a person.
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
        with self.lock():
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
        with self.store.read_snapshot() as db:
            work = works.get(db, db.execute('SELECT work_id FROM runs WHERE id=?', (run_id,)).fetchone()[0])
        pr = self.github.pr(dict(repo=work.repository, repo_id=work.repository_id), receipt['pull_number'])
        if (pr.get('head') or {}).get('ref') != receipt['branch']:
            raise GitHubUnavailable('The pull request is not on the branch that was published')
        with self.store.write() as db:
            works.published(db, work.id, version=work.version, branch=receipt['branch'], pull_number=receipt['pull_number'],
                            head_oid=receipt['head_oid'], base_oid=receipt['base_oid'],
                            base_ref=(pr.get('base') or {}).get('ref'), now=self.clock())
        return 'published'

    # The comment and the checks.

    def recover(self):
        """At a start nobody is sending. What was being sent when Forge died may have arrived."""
        with self.lock(), self.store.write() as db:
            writable(db)
            db.execute("UPDATE effects SET status='uncertain' WHERE status='sent'")

    def flush(self, work_id, render):
        """Send what is due for one Work. An effect that stays unclear is tried again later, more slowly.

        `render(public)` makes the text of the status comment, once it is known who can read it.
        """
        with self.lock():
            with self.store.read_snapshot() as db:
                rows = [dict(row) for row in db.execute(
                    "SELECT * FROM effects WHERE work_id=? AND kind IN ('comment','check') "
                    "AND status IN ('intended','sent','uncertain') ORDER BY rowid", (work_id,))]
                work = works.get(db, work_id)
                if work.pull_number and not owned(db, work):
                    return  # Not a pull request of Forge.
                if work.state == 'finished' and self.clock() - work.moved_at > STATUS_SECONDS:
                    return  # Read under the lock: `drained` does not count it any more.
            item = dict(repo=work.repository, repo_id=work.repository_id)
            newest = {self._subject(row): row['id'] for row in rows}
            for row in rows:
                if newest[self._subject(row)] != row['id']:
                    if row['kind'] == 'check':  # An older comment text is retired by the store, in claim_status.
                        self._settle(row['id'], 'refused')
                elif not row['attempts'] or self.clock() >= row['updated_at'] + min(
                        RETRY_CAP, RETRY_SECONDS * 2 ** min(row['attempts'] - 1, 10)):
                    if row['kind'] == 'comment':
                        self._comment(work, item, render)
                        continue
                    self._count(row['id'], work.repository_id)
                    with self._unclear(row['id']):
                        remote = self.check(item, json.loads(row['payload_json']))
                    self._settle(row['id'], 'confirmed', remote)

    @contextmanager
    def _unclear(self, effect_id):
        """Without a clear answer from GitHub the effect may have happened."""
        try:
            yield
        except (GitHubUnavailable, RequestBudgetExhausted):
            self._settle(effect_id, 'uncertain')
            raise

    @staticmethod
    def _subject(row):
        return row['kind'], json.loads(row['payload_json']).get('marker')  # A Work has one comment.

    def _count(self, effect_id, repository_id):
        """Before the request leaves: count it, and remember that it may have arrived."""
        with self.store.write() as db:
            writable(db)
            admit(db, begun=True, repository_id=repository_id)
            db.execute("UPDATE effects SET status='sent',attempts=attempts+1,updated_at=? WHERE id=?", (self.clock(), effect_id))

    def _settle(self, effect_id, status, remote_id=None):
        with self.store.write() as db:
            db.execute('UPDATE effects SET status=?,remote_id=?,updated_at=? WHERE id=?',
                       (status, None if remote_id is None else str(remote_id), self.clock(), effect_id))

    def _public(self, item):
        """Read right before sending. Whatever is not clearly private is public."""
        try:
            value = self.github.call('controller', item, 'GET', '')
        except (GitHubUnavailable, RequestBudgetExhausted):
            return True
        return value.get('id') != item['repo_id'] or value.get('private') is not True

    def _comment(self, work, item, render):
        """One comment per Work: found by its marker, written by Forge itself, and edited from then on."""
        path, asked_at = f'/issues/{work.issues[0].number}/comments', self.clock()
        (mine, marker), now_text = self.find_comment(work, item), render(self._public(item))
        with self.store.write() as db:
            writable(db)
            works.show_status(db, work.id, body=now_text, now=self.clock())
            admit(db, begun=True, repository_id=work.repository_id)
            # Any earlier text counts: its request may still be on its way.
            sent_at = db.execute("SELECT max(updated_at) FROM effects WHERE work_id=? AND kind='comment' AND attempts>0",
                                 (work.id,)).fetchone()[0]
            known = db.execute('SELECT remote_id FROM comments WHERE work_id=?', (work.id,)).fetchone()[0]
            if mine is None and known is None and sent_at is not None and asked_at < sent_at + COMMENT_SECONDS:
                return
            claimed = self._claim_text(db, work, mine and mine['id'])
            if claimed is None:
                return
        everyone = render(True)
        # Saving that took time. What anyone can read now gets the text for everyone. Nothing comes between this read and the request.
        if claimed[1] != everyone and self._public(item):
            try:
                with self.store.write() as db:
                    writable(db)
                    admit(db, begun=True, repository_id=work.repository_id)
                    works.show_status(db, work.id, body=everyone, now=self.clock())
                    claimed = self._claim_text(db, work, claimed[2])
            except Paused:
                self._settle(claimed[3], 'uncertain')  # Nothing left, and nobody is sending it now.
                raise
        revision, text, known, effect_id = claimed
        body = text + '\n\n' + marker
        with self._unclear(effect_id):
            if known is None:
                self.github.call('controller', item, 'POST', path, {'body': body})
            elif mine is None or mine['body'] != body:
                self.github.call('controller', item, 'PATCH', f'/issues/comments/{known}', {'body': body})
            mine, _ = self.find_comment(work, item)
            if mine is None or mine['body'] != body:
                raise GitHubUnavailable('The comment is not there yet')
        with self.store.write() as db:
            works.status_shown(db, work.id, revision=revision, remote_id=mine['id'], now=self.clock())

    def _claim_text(self, db, work, found):
        """(revision, text, comment id, effect id), or None when GitHub already shows it."""
        claimed = works.claim_status(db, work.id, found=found, now=self.clock())
        return claimed and (*claimed, db.execute('SELECT id FROM effects WHERE key=?', (f'status:{work.id}:{claimed[0]}',)).fetchone()[0])

    def find_comment(self, work, item):
        """(Forge's comment about this Work or None, its marker)."""
        marker, logins = f'<!-- forge-status {work.id} -->', set(self.github.publishers('controller'))
        return next((c for c in self.github.pages('controller', item, f'/issues/{work.issues[0].number}/comments')
                     if marker in (c.get('body') or '') and (c.get('user') or {}).get('login') in logins), None), marker

    def check(self, item, payload, **how):
        return self.github.check(item, payload['role'], {'head': payload['head'], 'pr': payload['pull']},
                                 payload['marker'], payload['conclusion'], payload['summary'], **how)

    def pulls(self, item, branch):
        owner = item['repo'].split('/')[0]
        return self.github.call('controller', item, 'GET', f"/pulls?state=open&head={quote(f'{owner}:{branch}', safe='')}&per_page=100")

    # What nobody follows any more.

    def left(self):
        return unattended.left(self)

    def settle_left(self, work_id):
        unattended.settle(self, work_id)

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
                and pr['head'].get('ref') == work.branch
                and ((pr.get('head') or {}).get('repo') or {}).get('id') == work.repository_id
                and ((pr.get('base') or {}).get('repo') or {}).get('id') == work.repository_id
                and (pr.get('base') or {}).get('ref') == work.base_branch)

    def observe_merged(self, work, pr):
        """Finish the Work when this fresh read shows its pull request merged, by Forge or by a person."""
        if (pr.get('merged') is not True or not pr.get('merge_commit_sha')
                or not self._pull_is(work, pr, (pr.get('head') or {}).get('sha'))):
            return False
        by = pr.get('merged_by') or {}
        actor = observe.actor(self.github, dict(repo=work.repository, repo_id=work.repository_id), by.get('login'), by.get('type'))
        with self.store.write() as db:
            return works.merged(db, work.id, pull_number=pr['number'], head_oid=pr['head']['sha'],
                                merge_oid=pr['merge_commit_sha'], actor=actor, now=self.clock())

    def settle_merge(self, work, pr, read_at):
        """Only observe a merge that may have been sent -> 'merged', 'gone', 'waiting' or 'stuck'.

        `read_at` is when the read of `pr` began.
        """
        if self.observe_merged(work, pr):
            return 'merged'
        effect = self.unsettled_merge(work.id)
        if effect is None:
            return 'gone'
        if (pr.get('merged') is False and pr.get('number') == work.pull_number
                and read_at - effect['updated_at'] >= RETIRE_SECONDS):
            with self.store.write() as db:
                if works.retire_merge(db, effect['id'], pull_number=pr['number'], head_oid=(pr.get('head') or {}).get('sha'),
                                      state=pr.get('state'), merged=False, read_at=read_at, now=self.clock()):
                    return 'gone'
        if effect['status'] == 'sent':
            self._settle_unclear(effect['id'])
        return 'stuck' if self.clock() - effect['updated_at'] >= UNCERTAIN_SECONDS else 'waiting'

    def _settle_unclear(self, effect_id):
        """Keep the time it was sent, so the wait for an answer has an end."""
        with self.store.write() as db:
            db.execute("UPDATE effects SET status='uncertain' WHERE id=? AND status='sent'", (effect_id,))

    def merge(self, work_id, refresh):
        """One try -> 'merged', 'waiting', 'changed', 'refused', 'gone', 'lost' or 'stuck'.

        `refresh()` reads issues and checks from GitHub into the store again, and says
        whether GitHub still shows every check as passed. The last read of the pull
        request follows right before the request.
        """
        with self.lock():
            work, checks = self._read(work_id)
            item = dict(repo=work.repository, repo_id=work.repository_id)
            read_at = self.clock()
            pr = self.github.pr(item, work.pull_number)
            if self.unsettled_merge(work_id):
                return self.settle_merge(work, pr, read_at)
            if self.observe_merged(work, pr):
                return 'merged'
            if not self._owned(work):
                return 'changed'
            state = self._mergeable(work, pr, observe.base_tip(self.github, item, work.base_branch))
            if state != 'ready':
                return state
            key = f'merge:{work.id}:{work.head_oid}:{work.base_oid}:{work.scope_hash[:12]}'
            with self.store.write() as db:
                admit(db)
                if not works.may_merge(work, checks):
                    return 'changed'
                lost = db.execute("SELECT count(*) FROM effects WHERE work_id=? AND kind='merge' AND proof_json IS NOT NULL "
                                  "AND payload_json ->> '$.head_oid' = ?", (work.id, work.head_oid)).fetchone()[0]
                if lost >= MAX_LOST:
                    return 'lost'
                effect_id = works.intend(db, work.id, key=f'{key}:{lost}' if lost else key, kind='merge', now=self.clock(), payload=dict(
                    head_oid=work.head_oid, base_oid=work.base_oid, pull_number=work.pull_number))
                effect = dict(db.execute('SELECT * FROM effects WHERE id=?', (effect_id,)).fetchone())
            if effect['status'] == 'refused':
                if effect['uncertain_at'] is not None or effect['proof_json'] or effect['attempts'] >= MAX_REFUSALS:
                    return 'refused'
                if self.clock() < effect['updated_at'] + RETRY_SECONDS * 2 ** effect['attempts']:
                    return 'waiting'
            seen_at = self.clock()
            if not refresh() or not self._still(work):
                return 'changed'
            self._summary(work, item, key)
            fresh = self.github.pr(item, work.pull_number)
            if self.observe_merged(work, fresh):
                return 'merged'
            tip = observe.base_tip(self.github, item, work.base_branch)
            state = self._mergeable(work, fresh, tip)
            if state != 'ready':
                return state
            permit = dict(head=fresh['head']['sha'], base=tip, base_ref=fresh['base']['ref'], at=seen_at)
            target = self.claim_merge(effect['id'], permit)
            return self._send_merge(work, item, effect['id'], target, permit) if target else 'changed'

    def summarize(self, work_id, refresh):
        """Everything passed, but in this repository a person merges: say so with the summary check -> whether it did."""
        with self.lock():
            work, _ = self._read(work_id)
            if not self._owned(work) or not refresh() or not self._still(work):
                return False
            self._summary(work, dict(repo=work.repository, repo_id=work.repository_id),
                          f'merge:{work.id}:{work.head_oid}:{work.base_oid}:{work.scope_hash[:12]}')
            return True

    def _owned(self, work):
        with self.store.read_snapshot() as db:
            return owned(db, work)

    def _still(self, work):
        """Whether exactly this version may still be merged, by what was just read."""
        fresh, checks = self._read(work.id)
        same = all(getattr(fresh, name) == getattr(work, name) for name in ('head_oid', 'base_oid', 'scope_hash'))
        return same and works.may_merge(fresh, checks)

    def _summary(self, work, item, key):
        with self.store.read_snapshot() as db:
            admit(db, repository_id=work.repository_id)  # Whoever pauses waits for the lock before it counts as drained.
        note = works.tests_note(*self._read(work.id))
        self.github.check(item, 'controller', {'head': work.head_oid, 'pr': work.pull_number}, key, 'success',
                          ' '.join(filter(None, ('Every required check passed for this exact version.', note and note + '.'))))

    def _mergeable(self, work, pr, tip):
        # The pull request's own base commit can be old, so the branch itself is read.
        if (not self._pull_is(work, pr, work.head_oid) or tip != work.base_oid
                or pr.get('state') != 'open' or pr.get('merged') or pr.get('draft') is not False):
            return 'changed'
        return 'ready' if pr.get('mergeable') is True else 'waiting'

    def claim_merge(self, effect_id, permit):
        """The last check and the count of the attempt, in one transaction
        -> exactly what the request may name now, or None."""
        with self.store.write() as db:
            writable(db)
            admit(db)
            now = self.clock()  # Waiting for this transaction may have taken long.
            row = db.execute('SELECT e.*,w.repository_id FROM effects e JOIN works w ON w.id=e.work_id WHERE e.id=?', (effect_id,)).fetchone()
            payload = json.loads(row['payload_json'])
            other = db.execute("SELECT 1 FROM effects e JOIN works w ON w.id=e.work_id WHERE w.repository_id=? "
                               "AND e.kind='merge' AND e.status IN ('sent','uncertain')", (row['repository_id'],)).fetchone()
            # Nobody can save other settings while this transaction is open.
            if (not enabled(db, row['repository_id']) or not self.automatic(row['repository_id']) or other or not now - PERMIT_SECONDS < permit['at'] <= now
                    or (permit['head'], permit['base']) != (payload['head_oid'], payload['base_oid'])):
                return None
            try:
                return works.claim_merge(db, effect_id, base_ref=permit['base_ref'], now=now)
            except StoreError:
                return None

    def _send_merge(self, work, item, effect_id, target, permit):
        if self.clock() - permit['at'] >= PERMIT_SECONDS:
            self._settle(effect_id, 'refused')  # It never left.
            return 'changed'
        try:
            self.github.merge({**item, 'candidate': {'pr': target['pull_number'], 'head': target['head_oid']}})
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
