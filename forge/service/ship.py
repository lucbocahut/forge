"""Releases. The programs that do it belong to the owner and lie outside the project, so no change by an agent can alter them."""
import logging
import os
from pathlib import Path
import re
import subprocess
import tempfile

from forge.box.runner import NotYet

from .service import LOOK, Part

LOG = logging.getLogger('forge')
LONGEST = 5400                 # seconds; the engine gives up after two hours


class Programs(Part):
    def __init__(self, forge, project):
        super().__init__(forge, f'{type(self).__name__.lower()} of {project.repo}')
        self.project = project

    def mine(self, *kinds):
        return [c for c in self.commands() if c.get('project') == self.project.repo and c['do'] in kinds]

    def call(self, program, *args, seconds=300, errors=None):
        """What it printed, or None when it failed. `errors`: the file for the end of what it said about that."""
        env = {k: os.environ[k] for k in ('PATH', 'LANG', 'HOME') if k in os.environ}
        try:
            done = subprocess.run([*self.forge.settings.ship_as, program, *args], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors='replace', timeout=seconds, cwd='/')
        except (OSError, subprocess.TimeoutExpired) as error:
            LOG.warning('%s: %s', program, type(error).__name__)
            if errors:
                errors.write_text('It did not end in time.' if isinstance(error, subprocess.TimeoutExpired) else 'It could not be started.')
            return None
        if errors:
            errors.write_text(f'It ended with {done.returncode}. {done.stderr[-4000:]}')
        if done.returncode:
            LOG.warning('%s ended with %s: %s', program, done.returncode, done.stderr[-1000:])
            return None
        return done.stdout


class Gate(Programs):
    """Closes a project at once when there are signs of a break-in, and opens it again. It never waits for a release."""

    def turn(self):
        for c in self.mine('lock', 'unlock'):
            program = self.project.close if c['do'] == 'lock' else self.project.open
            self.tell({'kind': 'effect', 'key': c['key'], 'ok': bool(program) and self.call(program) is not None})
        return LOOK


class Ship(Programs):
    """`release new|back <commit> <folder with its files>` puts a version online. `live` prints the commit that is online now.
    That answer is the proof. After a crash the same release is asked for again: when it is live already, nothing is done."""

    def turn(self):
        p = self.project
        if self.db.value('SELECT live IS NULL FROM project WHERE name = ?', p.repo):
            live = self.live()
            if live:
                with self.db.together():                       # what was online before Forge came is what it goes back to
                    self.db.write('UPDATE project SET live = ? WHERE name = ? AND live IS NULL', live, p.repo)
        for c in self.mine('release'):
            self.tell({'kind': 'release', 'release': c['release'], 'ok': self.live() == c['target'] or self.release(c)})
        return LOOK

    def live(self):
        said = (self.call(self.project.live, seconds=120) or '').strip()
        return said if re.fullmatch('[0-9a-f]{40}', said) else None

    def release(self, c):
        """True once the asked version is the one that is online."""
        target = c['target']
        if not target:
            return False                                       # nothing was ever online before
        if not self.forge.hubs[self.project.repo].has(target):
            raise NotYet('its commit is still being fetched')
        with tempfile.TemporaryDirectory(prefix='forge-release-') as folder:
            os.chmod(folder, 0o755)                            # another account may do the release
            files = Path(folder) / 'files'
            files.mkdir()
            pack = subprocess.Popen(['git', '-C', str(self.forge.folder(self.project.repo) / 'commits.git'), 'archive', '--format=tar', target], stdout=subprocess.PIPE)
            unpacked = subprocess.run(['tar', '-x', '-C', str(files), '--no-same-owner'], stdin=pack.stdout).returncode
            pack.stdout.close()
            if pack.wait() or unpacked:
                raise RuntimeError('its files could not be unpacked')
            self.call(self.project.release, c['kind'], target, str(files), seconds=LONGEST, errors=self.forge.folder(self.project.repo) / 'release.txt' if c['kind'] == 'new' else None)
        return self.live() == target
