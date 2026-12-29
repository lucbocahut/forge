"""Removing the copies of finished work. The engine names the works; anything else stays, whatever its age or size."""
from pathlib import Path
import os
import re
import shutil

MB = 1024 * 1024
NAME = re.compile(r'w[1-9][0-9]*')


def size_mb(folder):
    """Real blocks on disk, each file counted once."""
    total, seen = 0, set()
    for at, folders, files in os.walk(folder):
        for name in folders + files:
            try:
                s = os.lstat(os.path.join(at, name))
            except FileNotFoundError:      # an agent is at work in it
                continue
            if (s.st_dev, s.st_ino) not in seen:
                seen.add((s.st_dev, s.st_ino))
                total += s.st_blocks * 512
    return total // MB


def clean(root, works, in_use=()):
    """Remove the folder `w<id>` of each named work under root. Safe to repeat. Returns {'removed', 'kept', 'freed_mb'}.

    `in_use` are the works that still have a container on this machine, as the machine itself sees it: they are kept even
    if the engine believes that they are finished.
    """
    root, removed, kept, freed = Path(root).resolve(strict=True), [], [], 0
    for work in works:
        folder = root / f'w{work}'
        if not NAME.fullmatch(folder.name) or folder.parent != root:
            raise ValueError('not the name of a work')
        if folder.is_symlink() or work in in_use:
            kept.append(work)
        elif folder.is_dir():
            size = size_mb(folder)
            shutil.rmtree(folder)
            freed += size
            removed.append(work)
    return {'removed': removed, 'kept': kept, 'freed_mb': freed}
