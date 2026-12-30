"""Gives a builder its place on the Mac while it works. The bridge itself is `forge/mac/workshops.py`, and the engine says when it may be there."""
import json
import logging
import time

from forge.engine import Engine
from forge.mac.files import Wrong as NotTheseFiles
from forge.mac.proof import Proofs
from forge.mac.workshops import Workshops

from .simulator import named, running

LOG = logging.getLogger('forge')
JOB, BRANCH = 'workshop', 'forge/workshop'
AGAIN = 10 * 60                # seconds without a job, then it is started once more
BROKEN = 60 * 60               # so long nobody tries to open what GitHub refused


class Shop:
    """Every thread that asks opens the store for itself."""

    def __init__(self, forge, store):
        self.forge, self.store, self.asked, self.broken = forge, store, {}, {}
        self.shops = Workshops(forge.root / 'workshops', forge.root / 'tried', Proofs(), self.wanted, self.may, lambda repo: forge.hubs[repo].poke())

    def may(self, repo, what):
        why, until = self.broken.get(repo, ('', 0))
        if time.monotonic() < until:
            return why
        db = self.store(self.forge.path)
        try:
            db.db.execute('PRAGMA busy_timeout = 10000')
            return Engine(db).workshop(repo, what)
        finally:
            db.db.close()

    def wanted(self, paper):
        """Only the one pull request that is there for it, and only its job on the right Mac."""
        project, pull = named(self.forge, paper)
        if pull != project.workshop:
            return None
        run, place = running(self.forge, project, paper, JOB)
        return (project.repo, run['head_sha'], place) if run['head_branch'] == BRANCH else None

    # ---- for the runner's thread

    def take(self, c):
        return self.shops.take(c['fence'], c['project'], c['work'])

    def stay(self, sessions):
        """These are there, some from before Forge started again."""
        for s in sessions:
            if s.settings.get('mac'):
                self.take(s.command)
        self.shops.leave({s.fence for s in sessions})

    def proven(self, c, files):
        """None, or why this commit cannot be handed in: the Mac has to have built and tested exactly these files."""
        try:
            there = self.shops.green(c['work'], files)
        except NotTheseFiles as why:
            return str(why)
        lacks = [name for name in ('build', 'test') if not there[name]]
        return f'It handed in without a green {" and a green ".join(lacks)} on the Mac of exactly the files in its commit, and did not say why.' if lacks else None

    # ---- for the thread of one project

    def seek(self, hub, now):
        """A builder waits and nothing is there or coming: have the job started, by the one writer of this project."""
        repo = hub.project.repo
        if repo not in self.shops.openings():
            self.asked.pop(repo, None)
        elif now >= self.asked.get(repo, 0) + AGAIN:
            self.asked[repo] = now
            hub.github.want(now, {'do': 'workshop', 'key': f'workshop:{now}', 'pull': hub.project.workshop})
            LOG.info('%s: a workshop on the Mac is asked for', repo)

    def opened(self, repo, fact):
        if not fact['ok']:
            LOG.warning('%s: the workshop cannot be opened: %s', repo, fact['why'])
            self.broken[repo] = f'Forge cannot open it: {fact["why"]}', time.monotonic() + BROKEN

    # ---- now and then

    def tidy(self, db):
        """Ends what has to end. The screens get the numbers, and the code of finished work goes."""
        self.shops.tidy()
        record = self.shops.record
        for work in record.works():
            counts = json.dumps(record.counts(work))
            if db.setting(f'tried:{work}') != counts:
                db.set(f'tried:{work}', counts)
        record.keep(r[0] for r in db.all('SELECT id FROM work WHERE merged IS NULL AND dropped IS NULL'))
