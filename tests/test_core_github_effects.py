"""Writing to GitHub: behaviors 5 and 16 to 27 of the safety list."""
from contextlib import contextmanager
from dataclasses import replace
import json
import unittest
from unittest import mock

from forge.core import work as works
from forge.core.github_effects import STATUS_SECONDS, Paused, announce, owned
from forge.core.types import RunNext, WaitNext
from forge.factory.github import GitHubUnavailable
from forge.publication_artifacts import PublicationClaim
from tests.core_fixture import BOT, CoreCase


class PublishTests(CoreCase):
    def test_a_build_becomes_one_branch_and_one_pull_request(self):
        run = self.built()
        self.assertEqual(self.push(run.id), 'published')
        work = self.work()
        self.assertEqual((work.state, work.pull_number, work.head_oid), ('checking', 7, self.hub.refs[work.branch]))
        self.assertNotEqual(work.head_oid, self.last().output_oid)
        self.assertEqual((self.last().published_oid, self.hub.count('/pulls', 'POST')), (work.head_oid, 1))
        self.assertEqual(self.hub.show('%T', work.head_oid), self.hub.show('%T', self.last().output_oid))
        self.assertIn('Closes #1', self.hub.pull['body'])

    def test_16_another_bundle_is_never_published(self):
        run = self.built()
        path = next((self.root / 'state/runs').rglob('*.bundle'))
        path.write_bytes(path.read_bytes() + b'x')
        with self.assertRaises((ValueError, PublicationClaim)):
            self.push(run.id)
        self.assertEqual(self.hub.writes, [])

    def test_14_a_capture_that_was_not_compared_with_the_keys_is_never_published(self):
        run = self.built()
        real = self.effects.runtime.jobs.captures.capture
        self.effects.runtime.jobs.captures.capture = lambda ref: {k: v for k, v in real(ref).items() if k != 'keys'}
        self.assertEqual(self.push(run.id), {'code': 'keys_unchecked', 'paths': []})
        self.assertFalse(self.hub.writes)

    def test_17_each_step_is_pinned_before_it_is_sent(self):
        run, seen = self.built(), []

        def look(method, path):
            if method == 'POST':
                seen.append(self.sql("SELECT count(*) FROM publication_steps WHERE status='sending' AND length(request_digest)=64")[0][0])
        self.hub.on_call = look
        self.push(run.id)
        self.assertTrue(seen and all(count == 1 for count in seen))

    def test_18_a_commit_that_may_exist_is_not_sent_again(self):
        run = self.built()
        self.hub.lose.add('commit')
        result = self.push(run.id, visits=60)
        self.assertEqual((result['code'], result['step']), ('publication_uncertain', 'commit'))
        self.restart()
        self.push(run.id)  # Asking again does not open it.
        self.assertEqual(self.hub.count('/git/commits', 'POST'), 1)
        self.assertEqual(list(self.hub.refs), ['main'])

    def test_19_the_branch_moves_only_from_the_commit_that_is_expected(self):
        run = self.built()
        self.hub.refs['forge/work-' + self.work().id] = self.commit(self.base, 'someone else')
        before = dict(self.hub.refs)
        self.assertIsInstance(self.push(run.id), dict)
        self.assertEqual(self.hub.refs, before)

    def test_19_a_lost_answer_about_the_branch_is_settled_by_reading_it(self):
        run = self.built()
        self.hub.lose.add('ref')
        self.assertEqual(self.push(run.id), 'published')
        self.assertEqual(self.hub.count('refs/heads/'), 1)

    def test_20_a_pull_request_is_adopted_only_after_this_work_tried_to_open_it(self):
        run = self.built()
        self.hub.lose.add('pull')
        self.assertEqual(self.push(run.id), 'published')
        self.assertEqual(self.hub.count('/pulls', 'POST'), 1)

    def test_20_a_pull_request_someone_else_opened_is_not_adopted(self):
        run = self.built()
        branch = 'forge/work-' + self.work().id

        def open_it(method, path):
            if path.startswith('/pulls?') and branch in self.hub.refs and not self.hub.pull:
                self.hub.call('controller', None, 'POST', '/pulls', dict(body='Mine', head=branch))
                self.hub.pull['user'] = {'id': 9, 'login': 'octo', 'type': 'User'}
        self.hub.on_call = open_it
        self.assertIsInstance(self.push(run.id), dict)
        self.assertEqual(self.work().state, 'building')

    def test_21_the_whole_change_is_read_again_before_it_counts(self):
        run = self.built()

        def move(method, path):
            if self.hub.pull and method == 'GET' and path == '/pulls/7':
                self.hub.refs[self.hub.pull['head']['ref']] = self.base
        self.hub.on_call = move
        self.assertNotEqual(self.push(run.id), 'published')
        self.assertEqual((self.work().state, self.last().published_oid), ('building', None))

    def test_18_opening_a_refused_publication_again_never_undoes_a_newer_step(self):
        run = self.built()
        self.hub.refuse['/git/commits'] = 403
        self.assertEqual(self.push(run.id)['code'], 'publication_refused')
        publications = self.effects.publications
        intent = self.sql('SELECT id FROM publication_intents')[0][0]
        stale = publications.get(intent)
        publications.reopen(intent)
        publications.claim_step(intent, 'commit')
        with mock.patch.object(publications, 'get', lambda identifier: stale):
            publications.reopen(intent)
        self.assertEqual(self.sql("SELECT status FROM publication_steps WHERE key='commit'"), [('sending',)])

    def test_a_pull_request_shows_nothing_a_worker_wrote(self):
        """See also the loop: it hands over fixed sentences only."""
        self.next = lambda work, runs, *_: RunNext('builder') if not runs else WaitNext('')
        self.hub.issue_row(1)
        self.engine.tick()
        self.finish_build(self.last())
        for _ in range(6):
            self.now += 31
            self.engine.tick()
        self.assertNotIn('It is done.', self.hub.pull['body'])
        self.assertIn('Add alerts', self.hub.pull['body'])
        self.assertIn('Closes #1', self.hub.pull['body'])

    def test_a_changed_request_is_not_published(self):
        run = self.built()
        self.do(works.observe_issue, 1, 1, title='Add alerts', body='Something else.', closed=False, now=self.now)
        with self.assertRaises(Exception):
            self.push(run.id)
        self.assertEqual(self.hub.writes, [])


class AnnounceTests(CoreCase):
    status = None

    def announce(self, status=None):
        self.status = status or self.status
        with self.store.write() as db:
            announce(db, self.work(), self.snapshot().checks, self.now, status=status)

    def flush(self):
        self.effects.flush(self.work().id, lambda public: self.status)

    def settle(self, visits=6):
        for _ in range(visits):
            try:
                self.flush()
            except GitHubUnavailable:
                pass
            self.now += 1000

    def test_22_a_check_is_found_again_by_its_marker_on_the_exact_head(self):
        self.published()
        self.judge('reviewer')
        self.hub.lose.add('check')
        self.announce()
        self.settle()
        self.announce()
        self.settle()
        self.assertEqual(len(self.hub.checks), 1)
        check = self.hub.checks[0]
        self.assertEqual((check['name'], check['conclusion'], check['head_sha']), ('forge/review', 'success', self.work().head_oid))
        self.assertIn(self.work().head_oid, check['external_id'])

    def test_a_check_on_an_old_base_is_not_posted(self):
        work = self.published()
        self.judge('reviewer')
        self.do(works.published, work.id, version=self.work().version, branch=work.branch, pull_number=7, head_oid=work.head_oid,
                base_oid='f' * 40, base_ref='main', now=self.now)
        self.announce()
        self.settle()
        self.assertEqual(self.hub.checks, [])

    def test_22_the_comment_is_found_again_by_its_marker_and_edited(self):
        self.approve()
        self.hub.lose.add('comment')
        self.announce('First')
        self.settle()
        self.restart()
        self.announce('First')  # The same text is not sent again.
        self.settle()
        self.assertEqual((len(self.hub.comments), self.hub.count('comments')), (1, 1))
        self.announce('Second')
        self.announce('Third')
        self.settle()
        self.assertEqual((len(self.hub.comments), self.hub.count('comments', 'PATCH')), (1, 1))
        self.assertTrue(self.hub.comments[0]['body'].startswith('Third'))

    def test_22_a_second_comment_is_made_only_after_five_minutes(self):
        self.approve()
        self.hub.lose.add('comment')
        call, hidden = self.hub.pages, [True]
        self.hub.pages = lambda role, item, path, *a, **k: [] if hidden[0] and path.endswith('/comments') else call(role, item, path, *a, **k)
        self.announce('First')
        with self.assertRaises(GitHubUnavailable):
            self.flush()
        self.announce('Second')  # A new text is no reason to hurry either.
        for _ in range(4):
            self.now += 60
            self.flush()
        self.assertEqual(self.hub.count('comments'), 1)
        hidden[0] = False
        self.now += 60
        self.flush()
        self.assertEqual((len(self.hub.comments), self.hub.count('comments', 'PATCH')), (1, 1))
        self.assertTrue(self.hub.comments[0]['body'].startswith('Second'))

    def test_the_text_is_made_for_who_can_read_it_right_now(self):
        self.approve()
        texts = {True: 'For everyone', False: 'SECRET'}
        self.announce(texts[False])
        for private in (False, None):
            self.hub.private = private
            self.effects.flush(self.work().id, texts.get)
            self.assertTrue(self.hub.comments[0]['body'].startswith('For everyone'))
        self.assertNotIn('SECRET', str(self.hub.writes))

    def test_a_repository_that_becomes_public_during_the_claim_gets_the_public_text(self):
        self.approve()
        texts = {True: 'For everyone', False: 'SECRET'}
        self.announce(texts[False])
        real = works.claim_status

        def claim(*args, **values):
            self.hub.private = False
            return real(*args, **values)
        with mock.patch.object(works, 'claim_status', claim):
            self.effects.flush(self.work().id, texts.get)
        self.assertTrue(self.hub.comments[0]['body'].startswith('For everyone'))
        self.assertNotIn('SECRET', str(self.hub.writes))
        self.assertEqual(self.sql("SELECT status FROM effects WHERE kind='comment' ORDER BY rowid"), [('refused',), ('confirmed',)])

    def test_a_switch_off_while_the_visibility_is_read_again_stops_the_public_text_too(self):
        for stop in (lambda: self.sql('UPDATE repositories SET enabled=0'), lambda: self.engine.set_mode('paused')):
            with self.subTest(stop):
                self.setUp()
                self.approve()
                texts = {True: 'For everyone', False: 'SECRET'}
                self.announce(texts[False])
                reads = []

                def public(item):
                    reads.append(1)
                    if len(reads) == 2:
                        stop()
                    return len(reads) == 2
                with mock.patch.object(self.effects, '_public', public), self.assertRaises(Paused):
                    self.effects.flush(self.work().id, texts.get)
                self.assertEqual((len(reads), self.hub.writes), (2, []))
                self.assertEqual(self.sql("SELECT status FROM effects WHERE kind='comment'"), [('uncertain',)])  # It holds up no drain.

    def test_the_visibility_is_the_last_thing_read_before_a_private_text_leaves(self):
        self.approve()
        self.announce('SECRET')
        seen = []
        self.hub.on_call = lambda method, path: seen.append((method, path))
        for name in ('read_snapshot', 'write'):
            real = getattr(self.store, name)
            self.enterContext(mock.patch.object(self.store, name, lambda real=real: seen.append('store') or real()))
        self.effects.flush(self.work().id, {True: 'For everyone', False: 'SECRET'}.get)
        sent = next(i for i, call in enumerate(seen) if call[0] == 'POST')
        self.assertEqual(seen[sent - 1], ('GET', ''))

    def test_nothing_is_sent_about_a_work_that_ended_a_day_ago(self):
        """The time is read under the lock, so nothing leaves after drained() did not count it any more."""
        self.approve()
        self.announce('First')
        self.do(works.drop, self.work().id, version=self.work().version, why='No', now=self.now)
        self.now += STATUS_SECONDS + 1
        self.engine.set_mode('draining')
        self.assertTrue(self.engine.drained())
        self.flush()
        self.assertEqual(self.hub.writes, [])

    def test_nothing_is_written_about_a_pull_request_forge_did_not_open(self):
        self.published()
        self.judge('reviewer')
        self.announce('First')
        with mock.patch('forge.core.github_effects.owned', lambda db, work: False):
            self.hub.writes.clear()
            self.flush()
            self.assertEqual(self.hub.writes, [])

    def test_only_a_receipt_of_forge_makes_a_pull_request_its_own(self):
        work = self.published()
        with self.store.read_snapshot() as db:
            self.assertTrue(owned(db, work))
            for wrong in (dict(pull_number=8), dict(branch='other'), dict(repository_id=2), dict(id='other')):
                self.assertFalse(owned(db, replace(work, **wrong)), wrong)

    def test_22_a_marker_someone_else_wrote_is_not_ours(self):
        self.approve()
        self.hub.comments.append(dict(id=1, body=f'<!-- forge-status {self.work().id} -->', user={'login': 'octo'}))
        self.announce('First')
        self.settle()
        self.assertEqual(len(self.hub.comments), 2)

    def test_23_the_attempt_is_counted_before_it_is_sent(self):
        self.approve()
        seen = []
        self.hub.on_call = lambda method, path: method == 'POST' and seen.append(self.sql('SELECT status,attempts FROM effects')[0])
        self.announce('First')
        self.settle()
        self.assertEqual(seen, [('sent', 1)])
        self.assertEqual(self.sql('SELECT status FROM effects'), [('confirmed',)])


class MergeTests(CoreCase):
    def merge(self, refresh=lambda: None):
        return self.effects.merge(self.work().id, lambda: refresh() is None)

    def effect(self):
        return self.sql("SELECT status,attempts FROM effects WHERE kind='merge'")[0]

    def test_a_merge_names_its_head_and_finishes_the_work(self):
        work = self.judged()
        self.assertEqual(self.merge(), 'merged')
        self.assertEqual((self.work().outcome, self.effect()), ('merged', ('confirmed', 1)))
        payload = next(payload for _, path, payload in self.hub.writes if path.endswith('/merge'))
        self.assertEqual(payload['sha'], work.head_oid)
        self.assertEqual([c['name'] for c in self.hub.checks], ['forge/merge-policy'])

    def test_23_the_attempt_is_counted_before_the_merge_is_sent(self):
        self.judged()
        seen = []
        self.hub.on_call = lambda method, path: path.endswith('/merge') and seen.append(self.effect())
        self.merge()
        self.assertEqual(seen, [('sent', 1)])

    def test_24_permission_is_fresh_and_matches_head_and_base(self):
        work = self.judged()
        with self.store.write() as db:
            effect = works.intend(db, work.id, key='m', kind='merge', now=self.now,
                                  payload=dict(head_oid=work.head_oid, base_oid=work.base_oid))
        good = dict(head=work.head_oid, base=work.base_oid, base_ref='main', at=self.now)
        for wrong in (dict(at=self.now - 61), dict(at=self.now + 1), dict(head='f' * 40), dict(base='f' * 40), dict(base_ref='other')):
            self.assertIsNone(self.effects.claim_merge(effect, {**good, **wrong}), wrong)
        self.assertEqual(self.effects.claim_merge(effect, good)['head_oid'], work.head_oid)
        self.assertIsNone(self.effects.claim_merge(effect, good))

    def test_24_a_slow_look_at_github_is_too_old(self):
        self.judged()

        def slow():
            self.now += 61
        self.assertEqual(self.merge(slow), 'changed')
        self.assertEqual(self.hub.count('/merge'), 0)

    def test_25_everything_is_read_again_right_before_the_merge(self):
        work = self.judged()
        moved = self.commit(self.base, 'other')
        for name, change in (('head', lambda: self.hub.refs.update({work.branch: moved})), ('base', lambda: self.hub.refs.update(main=moved)),
                             ('check', lambda: self.do(works.record_check, work.id, 'tests', commit_oid=work.head_oid, base_oid=work.base_oid,
                                                       scope_hash=work.scope_hash, verdict='changes', source=(902, 2, 1), now=self.now))):
            with self.subTest(name):
                before = dict(self.hub.refs)
                self.assertEqual(self.merge(change), 'changed')
                self.hub.refs.clear()
                self.hub.refs.update(before)
        self.assertEqual(self.hub.count('/merge'), 0)

    def test_25_a_change_to_the_request_at_the_last_moment_stops_the_merge(self):
        self.judged()
        edit = lambda: self.do(works.observe_issue, 1, 1, title='Add alerts', body='No.', closed=False, now=self.now)
        self.assertEqual(self.merge(edit), 'changed')
        self.assertEqual(self.hub.count('/merge'), 0)

    def test_no_summary_is_sent_where_forge_was_switched_off_during_the_refresh(self):
        self.judged()
        off = lambda: self.sql('UPDATE repositories SET enabled=0') or None
        for send in (lambda: self.merge(off), lambda: self.effects.summarize(self.work().id, lambda: off() is None)):
            self.sql('UPDATE repositories SET enabled=1')
            with self.assertRaises(Paused):
                send()
        self.assertEqual(self.hub.checks, [])

    def test_26_a_success_code_is_not_a_merge(self):
        self.judged()
        self.hub.merged = lambda login, kind: None  # GitHub says yes, and shows nothing.
        self.assertEqual(self.merge(), 'waiting')
        self.assertEqual((self.work().state, self.effect()[0]), ('checking', 'uncertain'))

    def test_26_a_lost_answer_is_settled_by_a_fresh_read(self):
        self.judged()
        self.hub.lose.add('merge')
        self.assertEqual(self.merge(), 'merged')
        self.assertEqual(self.hub.count('/merge'), 1)

    def test_27_a_merge_that_may_have_been_sent_is_only_observed(self):
        self.judged()
        self.hub.merged = lambda login, kind: None
        self.merge()
        self.restart()
        for _ in range(5):
            self.assertEqual(self.merge(), 'waiting')
        self.now += 590
        self.assertEqual(self.merge(), 'waiting')
        self.assertEqual(self.hub.count('/merge'), 1)
        with self.assertRaises(Exception):
            self.do(works.drop, self.work().id, version=self.work().version, why='No', now=self.now)
        with self.assertRaises(Exception):
            self.begin()
        del self.hub.merged
        self.hub.merged(BOT, 'Bot')
        self.assertEqual(self.merge(), 'merged')

    def test_27_a_closed_pull_request_proves_the_merge_can_no_longer_happen(self):
        self.judged()
        self.hub.merged = lambda login, kind: None
        self.merge()
        self.hub.pull['state'] = 'closed'
        self.now += 590
        self.assertEqual(self.merge(), 'waiting')  # Too early: the request may still arrive.
        self.now += 10
        self.assertEqual(self.merge(), 'gone')
        self.assertEqual(self.effect()[0], 'refused')
        self.hub.pull['state'] = 'open'
        self.hub.refuse['/merge'] = 405
        self.assertEqual(self.merge(), 'waiting')  # Opened again it goes the whole way again, with a request of its own.
        self.assertEqual(self.sql("SELECT status,attempts FROM effects WHERE kind='merge' ORDER BY rowid"), [('refused', 1), ('refused', 1)])

    def test_27_a_merge_that_never_arrived_is_sent_again_only_after_ten_minutes(self):
        self.judged()
        merged, self.hub.merged = self.hub.merged, lambda login, kind: None
        reads = []
        for sent in (1, 2, 3):
            self.assertEqual(self.merge(), 'waiting')
            self.now += 599
            self.assertEqual(self.merge(lambda: reads.append(1)), 'waiting')
            self.assertEqual((self.hub.count('/merge'), reads), (sent, []))
            self.now += 1
            self.assertEqual(self.merge(), 'gone')
        self.assertEqual(self.merge(), 'lost')  # Three times for one head is Forge's to look at.
        self.assertEqual(self.hub.count('/merge'), 3)
        proof = json.loads(self.sql("SELECT proof_json FROM effects WHERE kind='merge' ORDER BY rowid LIMIT 1")[0][0])
        self.assertEqual((proof['state'], proof['merged'], proof['head_oid']), ('open', False, self.work().head_oid))
        self.assertGreaterEqual(proof['read_at'] - proof['sent_at'], 600)
        merged(BOT, 'Bot')  # Should one arrive after all, it is still known as Forge's own.
        self.assertEqual(self.merge(), 'merged')
        self.assertEqual((self.work().outcome, self.work().problem), ('merged', None))

    def test_24_waiting_for_the_store_uses_up_the_permission(self):
        self.judged()
        write = self.store.write

        @contextmanager
        def slow(*args, **values):
            with write(*args, **values) as db:
                if self.late:
                    self.now, self.late = self.now + 60, False
                yield db

        def arm():
            self.late = True
        self.late, self.store.write = False, slow
        self.assertEqual(self.merge(arm), 'changed')
        self.assertEqual(self.hub.count('/merge'), 0)

    def test_24_a_permission_that_ends_after_the_claim_is_not_used(self):
        self.judged()
        claim = works.claim_merge

        def slow(db, effect_id, **values):
            target = claim(db, effect_id, **values)
            self.now += 60
            return target
        with mock.patch.object(works, 'claim_merge', slow):
            self.assertEqual(self.merge(), 'changed')
        self.assertEqual((self.hub.count('/merge'), self.effect()[0]), (0, 'refused'))

    def test_25_another_branch_with_the_same_commit_is_not_ours(self):
        work = self.judged()
        self.hub.refs['theirs'] = work.head_oid
        self.hub.pull['head']['ref'] = 'theirs'
        self.assertEqual(self.merge(), 'changed')
        self.hub.merged('octo', 'User')
        self.assertFalse(self.effects.observe_merged(work, self.hub.pr(dict(repo_id=1), 7)))
        self.assertEqual(self.hub.count('/merge'), 0)

    def test_a_pull_request_without_a_receipt_is_never_merged(self):
        self.judged()
        with mock.patch('forge.core.github_effects.owned', lambda db, work: False):
            self.assertEqual(self.merge(), 'changed')
            self.assertFalse(self.effects.summarize(self.work().id, lambda: True))
        self.assertEqual((self.hub.count('/merge'), self.hub.checks), (0, []))

    def test_no_success_is_shown_before_the_checks_are_read_again(self):
        self.judged()
        self.assertEqual(self.effects.merge(self.work().id, lambda: False), 'changed')
        self.assertFalse(self.effects.summarize(self.work().id, lambda: False))
        self.assertEqual(self.hub.checks, [])

    def test_a_refused_merge_is_tried_again_a_few_times_only(self):
        self.judged()
        self.hub.refuse['/merge'] = 405
        results = []
        for _ in range(8):
            results.append(self.merge())
            self.now += 1000
        self.assertEqual((results[-1], self.hub.count('/merge')), ('refused', 3))
        self.assertEqual(self.work().state, 'checking')

    def test_a_merge_by_a_person_counts_and_one_by_another_program_does_not(self):
        work = self.judged()
        self.hub.merged('other[bot]', 'Bot')
        self.assertFalse(self.effects.observe_merged(work, self.hub.pr(dict(repo_id=1), 7)))
        self.assertTrue(self.work().problem_key.startswith('foreign-merge:'))
        self.do(works.clear_problem, self.work().problem_key)
        self.hub.merged('octo', 'User')
        self.assertTrue(self.effects.observe_merged(self.work(), self.hub.pr(dict(repo_id=1), 7)))
        self.assertEqual(self.work().outcome, 'merged')

    def test_where_a_person_merges_only_the_summary_is_posted(self):
        self.judged()
        self.assertTrue(self.effects.summarize(self.work().id, lambda: True))
        self.assertEqual((len(self.hub.checks), self.hub.count('/merge')), (1, 0))


if __name__ == '__main__':
    unittest.main()
