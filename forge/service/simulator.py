"""Brings an iPhone inspector and the simulator with its commit together. The bridge itself is `forge/mac/phones.py`."""
import hashlib
import json
import logging
import re
import threading
import time

from forge.box.runner import NotYet, write
from forge.engine import Engine
from forge.engine.needed import unneeded
from forge.engine.reports import awaits_simulator
from forge.github.wire import Away, Wire
from forge.mac import check
from forge.mac.phones import Phones
from forge.mac.proof import Proofs, Wrong

LOG = logging.getLogger('forge')
BUILDS = 4                     # of one commit. After these the inspector starts without a phone and says so
NO_STEP = f'The Mac build of this project has no step "{check.LOOK}", or it ended before Forge could use it.'


def named(forge, paper):
    """The project and the number of the pull request in GitHub's paper."""
    project = next((p for p in forge.settings.projects.values() if p.repo.lower() == str(paper['repository']).lower()), None)
    pull = project and re.fullmatch(re.escape(f'{project.repo}/{check.WORKFLOW}@refs/pull/') + r'(\d+)/merge', str(paper.get('workflow_ref', '')), re.I | re.A)
    if not pull or not project.mac or paper.get('event_name') != 'pull_request':
        raise Wrong('not a Mac build of a project here')
    return project, int(pull[1])


def running(forge, project, paper, name=check.JOB):
    """GitHub itself says which commit that is and on which Mac its job `name` runs now -> (the run, its place among all)."""
    number, attempt = int(paper['run_id']), int(paper['run_attempt'])
    wire = Wire(forge.logins.github(project.repo), forge.hub_more.get('address', 'https://api.github.com'))
    run = wire.ask('GET', f'/repos/{project.repo}/actions/runs/{number}')
    job = check.only(run, wire.ask('GET', f'/repos/{project.repo}/actions/runs/{number}/attempts/{attempt}/jobs?per_page=100')['jobs'], name)
    if run['run_attempt'] != attempt or run['path'] != check.WORKFLOW or run['event'] != 'pull_request' or run['head_repository']['full_name'].lower() != project.repo.lower() \
            or not job or job['status'] != 'in_progress' or job['runner_id'] != project.mac:
        raise Wrong('not a build that runs on its Mac now')
    return run, (run['run_number'], attempt)


def not_needed(forge, store, paper):
    """A build that is about to begin asks whether it should -> why not, or None."""
    project, pull = named(forge, paper)
    if pull == project.workshop:
        return None
    head = running(forge, project, paper)[0]['head_sha']
    db = store(forge.path)
    try:
        db.db.execute('PRAGMA busy_timeout = 3000')            # the build does not wait longer for an answer
        why = unneeded(Engine(db), project.repo, head)
    finally:
        db.db.close()
    if why:
        LOG.info('%s: %s is not built: %s', project.repo, head[:9], why)
    return why


class Bridge:
    """What both sides want to know. Every thread that asks opens the store for itself."""

    def __init__(self, forge, store):
        self.forge, self.store, self.asked, self.never, self.guard = forge, store, {}, {}, threading.Lock()
        self.phones = Phones(forge.root / 'phones', Proofs(), self.wanted, saw=self.saw)
        self.screens = forge.root / 'screens'                  # what each session was shown. On disk, because a session outlives a restart of Forge
        self.screens.mkdir(mode=0o700, exist_ok=True)

    def waits(self, repo, head):
        """The simulator check of exactly this commit is still to be done."""
        db = self.store(self.forge.path)
        try:
            db.db.execute('PRAGMA busy_timeout = 10000')
            return awaits_simulator(db, repo, head)
        finally:
            db.db.close()

    def wanted(self, paper):
        project, pull = named(self.forge, paper)
        if pull == project.workshop:
            return None
        run, place = running(self.forge, project, paper)
        return (project.repo, run['head_sha'], place) if self.waits(project.repo, run['head_sha']) else None

    # ---- what an inspector was shown

    def record(self, fence):
        return self.screens / (hashlib.sha256(fence.encode()).hexdigest() + '.json')

    def saw(self, fence, repo, head, build, action):
        path, about = self.record(fence), {'session': fence, 'project': repo, 'commit': head}
        kept = json.loads(path.read_text()) if path.exists() else about | {'builds': {}}
        done = kept['builds'].setdefault('.'.join(map(str, build)), {})
        done[action] = done.get(action, 0) + 1
        write(path, kept)

    def seen(self, c):
        """The screens of exactly this session and commit: {build: {action: how often}}, or None."""
        try:
            kept = json.loads(self.record(c['fence']).read_text())
        except (OSError, ValueError):
            return None
        return kept['builds'] if (kept['session'], kept['project'], kept['commit']) == (c['fence'], c['project'], c['head']) else None

    def leave(self, fences):
        """Only these sessions are still there. The engine has the records of the others."""
        self.phones.leave(fences)
        for path in set(self.screens.glob('*.json')) - {self.record(f) for f in fences}:
            path.unlink(missing_ok=True)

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
            elif hub.github.want(now, {'do': 'again', 'key': f'phone:{c["head"]}:{seen["runs"]}', 'work': c['work'], 'head': c['head']}):
                LOG.info('%s: %s is built once more for its inspector', *at)
