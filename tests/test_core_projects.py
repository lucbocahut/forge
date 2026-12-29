"""The settings of one project, and a project that a Mac builds, from `ready` to the merge."""
from dataclasses import replace
from datetime import datetime, timezone
import unittest

from forge.core import board, forms, mac, projects, templates, types as t
from tests.core_fixture import REPO
from tests.test_core_engine import EngineCase
from tests.test_core_mac import job, run as mac_run, work as mac_work


class SettingsTests(EngineCase):
    def setUp(self):
        super().setUp()
        self.runner = {'id': 2, 'labels': [{'name': 'forge-mac'}]}
        real = self.hub.call
        self.hub.call = lambda role, item, method, path, *args, **values: (
            self.runner if path.startswith('/actions/runners/') else real(role, item, method, path, *args, **values))

    def switch(self, on):
        self.sql('UPDATE repositories SET enabled=?', int(on))

    def view(self):
        with self.store.read_snapshot() as db:
            return projects.view(db, REPO)

    def test_a_runner_is_saved_replaced_and_removed(self):
        self.switch(False)
        self.assertEqual(self.view(), dict(repository_id=REPO, mac_runner=None, plan=False))
        for number in (2, 3, None, 2):
            self.runner['id'] = number
            projects.set_mac_runner(self.store, self.hub, REPO, number)
            self.assertEqual((self.view()['mac_runner'], self.engine.mac_runner(REPO)), (number, number))

    def test_what_is_refused(self):
        def refused(text, repository=REPO):
            with self.assertRaisesRegex(projects.ProjectError, text):
                projects.set_mac_runner(self.store, self.hub, repository, 2)
        refused('Switch the project off')
        self.switch(False)
        refused('does not know', 99)
        self.hub.private = False
        refused('only private')
        self.hub.private = True
        self.runner['labels'] = [{'name': 'macos-latest'}]
        refused('not a Forge Mac')
        self.runner.update(id=7, labels=[{'name': 'forge-mac'}])
        refused('not a Forge Mac')
        self.runner['id'] = 2
        self.assertIsNone(self.view()['mac_runner'])

    def test_work_that_was_approved_without_it_comes_first(self):
        self.approve()
        self.switch(False)
        with self.assertRaisesRegex(projects.ProjectError, 'unfinished work'):
            projects.set_mac_runner(self.store, self.hub, REPO, 2)


class MacProjectTests(EngineCase):
    """The only workflow is the Mac build, and Forge knows the runner."""

    def setUp(self):
        super().setUp()
        self.sql('INSERT INTO configuration VALUES(\'mac_runner\',?,1,1,\'{"id":2}\',NULL,1)', str(REPO))
        self.files, self.jobs, real = [{'path': mac.WORKFLOW}], [], self.hub.call

        def call(role, item, method, path, *args, **values):
            if path.startswith('/contents/.github/workflows?'):
                return self.files
            if path.startswith('/actions/runs/') and self.jobs:
                return {'jobs': self.jobs, 'artifacts': []}
            return real(role, item, method, path, *args, **values)
        self.hub.call = call

    def built_on_the_mac(self, runner=2, number=7):
        head = self.work().head_oid
        stamp = datetime.fromtimestamp(self.now, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        pull = {'number': number, 'head': {'sha': head, 'repo': {'id': REPO}}, 'base': {'sha': 'f' * 40, 'repo': {'id': REPO}}}
        self.hub.actions = [mac_run(id=300, head_sha=head, repository={'id': REPO}, head_repository={'id': REPO}, workflow_id=77,
                                    check_suite_id=5, run_started_at=stamp, pull_requests=[pull])]
        self.jobs = [job(run_id=300, head_sha=head, runner_id=runner)]

    def verdicts(self):
        return {c.name: c.verdict for c in self.snapshot().checks}

    def test_the_mac_build_is_required_and_nothing_waits_for_other_tests(self):
        self.upto_published()
        self.assertEqual((self.work().needs, self.work().required), (('mac',), ('review', 'security', 'mac')))
        self.built_on_the_mac()
        self.tick()
        self.assertEqual((self.verdicts(), self.work().problem), ({'mac': 'pass'}, None))

    def test_only_its_own_runner_and_pull_request_count(self):
        self.upto_published()
        self.built_on_the_mac(runner=9)
        self.tick()
        self.assertEqual((self.verdicts(), self.work().problem_key), ({'mac': 'pending'}, 'mac-wrong-runner'))
        self.built_on_the_mac(number=8)
        self.tick()
        self.assertEqual((self.verdicts()['mac'], self.work().problem_key), ('pending', None))
        self.built_on_the_mac()
        self.tick()
        self.assertEqual(self.verdicts(), {'mac': 'pass'})

    def test_other_workflows_still_count_as_tests(self):
        self.files.append({'path': '.github/workflows/ci.yml'})
        self.upto_published()
        self.assertEqual(self.work().required, ('tests', 'review', 'security', 'mac'))


class ReviewerTests(unittest.TestCase):
    def test_a_reviewer_is_not_asked_for_tests_that_only_a_mac_can_run(self):
        reviewer = next(t for t in templates.load() if t.returns == 'verdict')
        without = replace(mac_work(), github_tests=0, needs=(), required=('review', 'security'))
        with_mac = replace(without, needs=('mac',), required=('review', 'security', 'mac'))
        self.assertIn('own_tests', str(forms.schema(reviewer, without)))
        self.assertNotIn('own_tests', str(forms.schema(reviewer, with_mac)))
        shown = board.board(t.Snapshot(1, (with_mac,)))['works'][0]
        self.assertEqual((shown['tests_note'], shown['checks']['mac']), ('The Mac build runs the tests', 'pending'))
