"""What one machine has. Any machine: a Linux server, a Linux VM on a Mac, or the Mac itself."""
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

MB = 1024 * 1024


@dataclass(frozen=True)
class Offer:
    """One capability, given by something connected to the machine. It counts only while its last proof passed."""
    capability: str
    source: str                  # what gives it: "Xcode 27.2"
    proved_at: float | None = None
    proof: str = ''              # what the test did: "built an empty app"
    passed: bool = False
    at_once: int | None = None   # how many agents at a time; None: any number


@dataclass(frozen=True)
class Machine:
    name: str
    kind: str                    # 'server' or 'mac'
    memory_mb: int
    processors: int
    disk_mb: int
    disk_used: float             # 0..1
    boot: str
    offers: tuple = field(default=())

    def can(self):
        return {o.capability for o in self.offers if o.passed}

    def missing(self, needs):
        """In plain words, why this machine cannot do it. Empty when it can."""
        known = {o.capability: o for o in self.offers}
        return [f'{self.name} has no {n}' if n not in known else f'the test of {n} on {self.name} failed' if known[n].proved_at else f'{n} on {self.name} was never tested'
                for n in sorted(set(needs) - self.can())]

    def facts(self, fixed_mb, inside=None, up=True):
        """This machine as the rules in allocate.py want it."""
        return {'name': self.name, 'size_mb': self.memory_mb, 'fixed_mb': fixed_mb, 'inside': inside, 'up': up, 'processors': self.processors, 'disk': self.disk_used,
                'offers': {o.capability: o.at_once for o in self.offers if o.passed}}


def disk(path):
    """Size in MB and the part in use, counted like df: what only the system may still use is not free."""
    d = shutil.disk_usage(path)
    return d.total // MB, round(d.used / (d.used + d.free), 4)


def sysctl(name):
    return subprocess.run(['/usr/sbin/sysctl', '-n', name], capture_output=True, text=True, check=True, timeout=5).stdout.strip()


def read(name, disk_path='/', offers=(), proc=Path('/proc')):
    """Measure this machine. On Linux the memory is what the kernel has, a little less than the VM was given."""
    size, used = disk(disk_path)
    if sys.platform == 'darwin':
        memory, boot, kind = int(sysctl('hw.memsize')) // MB, sysctl('kern.bootsessionuuid'), 'mac'
    else:
        lines = dict(line.split(':', 1) for line in (proc / 'meminfo').read_text().splitlines())
        memory, boot, kind = int(lines['MemTotal'].split()[0]) // 1024, (proc / 'sys/kernel/random/boot_id').read_text().strip(), 'server'
    return Machine(name, kind, memory, os.cpu_count() or 1, size, used, boot, tuple(offers))


def linux_vms(limactl='/opt/homebrew/bin/limactl'):
    """The Linux VMs that run on this Mac, as {name: memory_mb}. Each may take all of its memory, and keeps it until it is stopped."""
    if not Path(limactl).exists():
        return {}
    out = subprocess.run([limactl, 'list', '--format', 'json'], capture_output=True, text=True, check=True, timeout=30).stdout
    return {vm['name']: vm['memory'] // MB for vm in map(json.loads, out.splitlines()) if vm['status'] != 'Stopped'}
