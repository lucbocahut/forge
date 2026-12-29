"""What a container really used, read from the kernel's own counters (cgroup v2)."""
from dataclasses import dataclass
from pathlib import Path

MB = 1024 * 1024


@dataclass(frozen=True)
class Use:
    needed_mb: int           # programs, files in memory, kernel: cannot be given back
    cache_mb: int            # copies of files on disk: given back when memory runs short
    peak_mb: int             # highest total, cache included: says little about the need
    killed: int              # programs stopped because the memory was full
    processor_seconds: float
    processes: int


def table(path):
    return {k: int(v) for k, v in (line.split() for line in path.read_text().splitlines())}


def number(path):
    try:
        return int(path.read_text())
    except (OSError, ValueError):          # the root group and old kernels lack some files
        return 0


def read(group):
    """One sample of a running container, or None when it is gone."""
    group = Path(group)
    try:
        stat, total = table(group / 'memory.stat'), int((group / 'memory.current').read_text())
        cache = stat['file'] - stat.get('shmem', 0) + stat.get('slab_reclaimable', 0)
        return Use(max(0, total - cache) // MB, cache // MB, max(total, number(group / 'memory.peak')) // MB, table(group / 'memory.events').get('oom_kill', 0),
                   table(group / 'cpu.stat')['usage_usec'] / 1e6, number(group / 'pids.current'))
    except (OSError, KeyError, ValueError):
        return None


STARVED = .35            # of the processors it wants: with less, an app can take a minute to start, and its test fails for nothing


def starved(load, processors):
    """Did a test get too little of the processors for a failure to count? `load` is the system's one minute average, the highest during the test,
    measured on the machine itself: a Linux VM does not see what else runs on its Mac."""
    return load * STARVED > processors
