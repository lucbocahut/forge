"""Which images have passed, kept over a restart of Forge.

A proof counts for some hours, and only on the ground it was made on: the code that proves, the protection profile, the list of system
calls, Docker, the kernel's settings and this very start of the machine. Whatever differs or cannot be read: prove again.
What is kept can only spare a proof that this program would still trust if it had not been restarted.

The profile is judged by its file: Forge's account may not ask the kernel what is loaded. Without that profile no container starts at all.
"""
import hashlib
import json
import logging
import os
from pathlib import Path
import stat
import time

from forge.agents import prove
from forge.box import boundary, docker
from forge.box.runner import write

from . import sandbox

LOG = logging.getLogger('forge')
CODE = [Path(m.__file__) for m in (prove, boundary, docker, sandbox)] + [Path(__file__)]
BOOT = Path('/proc/sys/kernel/random/boot_id')
KERNEL = [Path('/proc/sys') / p for p in ('kernel/osrelease', 'kernel/apparmor_restrict_unprivileged_userns', 'kernel/apparmor_restrict_unprivileged_unconfined',
                                          'kernel/unprivileged_userns_clone', 'user/max_user_namespaces')]
PROFILES = Path('/etc/apparmor.d')


def since_boot():
    """Seconds since the machine started. Nobody can set this clock back."""
    return time.clock_gettime(getattr(time, 'CLOCK_BOOTTIME', time.CLOCK_MONOTONIC))


def ground(place):
    """One number for everything a proof depends on besides the image, or None when a part of it cannot be read."""
    def setting(path):
        try:
            return path.read_text()
        except FileNotFoundError:
            return None                                        # this kernel does not know it, which is an answer too
    try:
        if not place.apparmor or not place.seccomp:
            return None
        parts = [BOOT.read_text(), *map(setting, KERNEL), (PROFILES / place.apparmor).read_text(), Path(place.seccomp).read_text(), place.name, place.user,
                 *(p.read_text() for p in CODE), *(place.docker([what, '--format', form]).decode() for what, form in (('version', '{{json .Server}}'), ('info', '{{json .SecurityOptions}}')))]
    except (OSError, ValueError, RuntimeError, AttributeError):
        return None
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


class Proofs:
    """{image: when it passed and what}. `ground` is asked anew by whoever uses this; a new one empties it."""

    def __init__(self, path, hours, clock=since_boot):
        self.path, self.seconds, self.clock, self.on, self.passed = Path(path), hours * 3600, clock, None, {}

    def stand(self, on):
        """Now this is the ground. At the start, what an earlier program kept on the same one comes back.
        One that cannot be read just now changes nothing in a running program, but nothing is taken from the file or put there either."""
        if on is None or on == self.on:
            return
        self.passed = {**self.read(on), **self.passed} if self.on is None else {}
        self.on = on
        self.keep()

    def read(self, on):
        try:
            place = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(place) as stream:
                about = os.fstat(place)
                if not stat.S_ISREG(about.st_mode) or about.st_uid != os.geteuid() or about.st_mode & 0o077:
                    raise ValueError('others could have written it')
                kept = json.load(stream)
            if kept['on'] != on:
                return {}
            return {image: {'at': float(p['at']), 'what': [str(w) for w in p['what']], 'on': on} for image, p in kept['passed'].items()}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as why:
            LOG.info('kept proofs are not used: %s', why)
            return {}

    def keep(self):
        write(self.path, {'on': self.on, 'passed': {image: {'at': p['at'], 'what': p['what']} for image, p in self.passed.items() if self.on and p['on'] == self.on}})

    def age(self, image, what):
        """Seconds since all of this was proven in this image, or None when it does not count (any more)."""
        proof = self.passed.get(image)
        if not proof or not set(what) <= set(proof['what']):
            return None
        age = self.clock() - proof['at']
        return age if 0 <= age < self.seconds else None

    def begin(self, image):
        """Before it is tried again. If the program dies meanwhile, or it fails, nobody finds an old proof."""
        if self.passed.pop(image, None):
            self.keep()

    def pass_(self, image, what, at, on):
        """`at`: when the proof began. `on`: the ground once it had ended; only one that did not change meanwhile is kept for a later program."""
        self.passed[image] = {'at': at, 'what': list(what), 'on': on}
        self.keep()
