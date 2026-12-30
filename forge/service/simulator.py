"""Brings an iPhone inspector and the simulator with its commit together. The bridge itself is `forge/mac/phones.py`."""
import json
import logging
import threading
import time

from forge.box.runner import NotYet
from forge.github.wire import Away, Wire
from forge.mac import check
from forge.mac.phones import Mac, Phones
from forge.mac.proof import Proofs, Wrong

LOG = logging.getLogger('forge')
BUILDS = 4                     # of one commit. After these the inspector starts without a phone and says so
NO_STEP = f'The Mac build of this project has no step "{check.LOOK}", or it ended before Forge could use it.'


class Bridge:
    """What both sides want to know. Every thread that asks opens the store for itself."""

    def __init__(self, forge, store):
        self.forge, self.store, self.asked, self.never, self.guard = forge, store, {}, {}, threading.Lock()
        self.phones = Phones(forge.root / 'phones', Proofs(), self.wanted)
        self.server = None

    def open(self):
        self.server = Mac([self.phones], self.forge.settings.phones)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        if self.server:
            self.server.shutdown(), self.server.server_close()
        self.phones.shut()

    def waits(self, repo, head):
        """The simulator check of exactly this commit is still to be done."""
        db = self.store(self.forge.path)
        try:
            db.db.execute('PRAGMA busy_timeout = 10000')
            return bool(db.value('''SELECT 1 FROM work w JOIN project p ON p.id = w.project WHERE p.name = ? AND p.state = 'on' AND w.head = ? AND w.merged IS NULL AND w.dropped IS NULL
                AND EXISTS (SELECT 1 FROM json_each(w.checks) WHERE value = 'simulator') AND NOT EXISTS (SELECT 1 FROM verdict v WHERE v.work = w.id AND v.head = w.head AND (v.name = 'simulator' OR NOT v.passed))''', repo, head))
        finally:
            db.db.close()

    def wanted(self, paper):
        """GitHub's paper names a build. GitHub itself then says which commit that is and on which Mac it runs."""
        project = next((p for p in self.forge.settings.projects.values() if p.repo.lower() == str(paper['repository']).lower()), None)
        number, attempt = int(paper['run_id']), int(paper['run_attempt'])
        if not project or not project.mac or paper.get('event_name') != 'pull_request' or not str(paper.get('workflow_ref', '')).lower().startswith(f'{project.repo}/{check.WORKFLOW}@refs/pull/'.lower()):
            raise Wrong('not a Mac build of a project here')
        wire = Wire(self.forge.logins.github(project.repo), self.forge.hub_more.get('address', 'https://api.github.com'))
        run = wire.ask('GET', f'/repos/{project.repo}/actions/runs/{number}')
        job = check.only(run, wire.ask('GET', f'/repos/{project.repo}/actions/runs/{number}/attempts/{attempt}/jobs?per_page=100')['jobs'])
        if run['run_attempt'] != attempt or run['path'] != check.WORKFLOW or run['event'] != 'pull_request' or run['head_repository']['full_name'].lower() != project.repo.lower() \
                or not job or job['status'] != 'in_progress' or job['runner_id'] != project.mac:
            raise Wrong('not a build that runs on its Mac now')
        return (project.repo, run['head_sha'], (run['run_number'], attempt)) if self.waits(project.repo, run['head_sha']) else None

    # ---- for the runner's thread

    def folder(self, c):
        """The door to the phone with this commit. NotYet while it may still come."""
        at = c['project'], c['head']
        found = self.phones.take(c['fence'], *at)
        if found:
            return found
        with self.guard:
            why = self.never.pop(at, None)
            if why is None:
                self.asked[at] = c, time.monotonic()
        if why:
            return self.phones.take(c['fence'], *at, why)
        self.forge.hubs[c['project']].poke()
        raise NotYet('the simulator with its commit is not there yet')

    # ---- for the thread of one project

    def missing(self, repo):
        with self.guard:
            self.asked = {at: x for at, x in self.asked.items() if time.monotonic() - x[1] < 120}
            return [c for (name, _), (c, _) in self.asked.items() if name == repo]

    def seek(self, hub, now):
        """An inspector waits for a phone and none is coming: have its commit built once more, a few times at most."""
        for c in self.missing(hub.project.repo):
            at = c['project'], c['head']
            if self.phones.coming(*at):
                continue
            base = hub.db.value('SELECT built_on FROM work WHERE id = ?', c['work'])
            try:
                seen = check.look(hub.github, now, c['head'], base, now, hub.project.mac)
            except Away:
                continue
            if seen['state'] == 'waiting' or seen.get('looking'):
                continue
            if not seen.get('stepped') and seen['state'] == 'passed' or seen['builds'] >= BUILDS or seen['state'] == 'machine' and not seen['again']:
                with self.guard:
                    self.never[at] = NO_STEP if seen['state'] == 'passed' else seen.get('why') or 'The Mac could not build this commit again.'
                    self.asked.pop(at, None)
                self.forge.hands.poke()
            elif hub.github.want(now, {'do': 'again', 'key': f'phone:{c["head"]}:{seen["builds"]}', 'work': c['work'], 'head': c['head']}):
                LOG.info('%s: %s is built once more for its inspector', *at)
