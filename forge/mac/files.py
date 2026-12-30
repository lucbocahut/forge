"""The files of a builder who works with the Mac: which ones may cross, and the private record of all that did.

The code of a workshop is not on GitHub until it is handed in. So Forge keeps what it sent, until the work is merged or dropped.
A file is named by Git's own number for its content: the same number is in the commit that is handed in.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import threading
import unicodedata

NUMBER = re.compile('[0-9a-f]{40}')
MANY, LONGEST, BIGGEST, ALL = 20_000, 400, 20 * 1024 * 1024, 1024 * 1024 * 1024


class Wrong(ValueError):
    """One plain sentence for the builder."""


def number(raw):
    return hashlib.sha1(b'blob %d\0' % len(raw) + raw, usedforsecurity=False).hexdigest()


def same(name):
    """What a Mac takes for the same name: it does not see case, accents written in two ways, or hidden characters."""
    return ''.join(c for c in unicodedata.normalize('NFD', name) if unicodedata.category(c) != 'Cf').casefold()


def checked(value):
    """All files of a checkout -> {path: [number, can it be run]}, or Wrong. Links do not cross, and nothing for Git or GitHub does."""
    if not isinstance(value, dict) or not 0 < len(value) <= MANY:
        raise Wrong(f'Send 1 to {MANY} files.')
    seen, folders = {}, set()
    for path, about in value.items():
        parts = path.split('/')
        if not 0 < len(path) <= LONGEST or '\\' in path or any(unicodedata.category(c) in ('Cc', 'Cs') for c in path) or any(p in ('', '.', '..') or len(p.encode()) > 255 for p in parts):
            raise Wrong(f'This is no place for a file: {path[:LONGEST]!r}.')
        if any(same(p) == '.git' for p in parts) or same(parts[0]) == '.github':
            raise Wrong(f'Files of Git and GitHub stay here: {path!r}.')
        if not isinstance(about, list) or len(about) != 2 or not isinstance(about[0], str) or not NUMBER.fullmatch(about[0]) or type(about[1]) is not bool:
            raise Wrong(f'{path!r} needs its number and whether it can be run.')
        name = same(path)
        if name in seen:
            raise Wrong(f'On a Mac {path!r} and {seen[name]!r} are the same file.')
        seen[name] = path
        folders.update(name[:i] for i, c in enumerate(name) if c == '/')
    for name in folders & set(seen):
        raise Wrong(f'{seen[name]!r} is a file and a folder.')
    return {path: list(about) for path, about in value.items()}


def write(file, raw):
    """All of it or nothing, and only for this account."""
    new = file.with_name(f'.{file.name}.{threading.get_ident()}')
    with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600), 'wb') as stream:
        stream.write(raw)
    os.replace(new, file)


class Record:
    """One folder for each piece of work: `files` by their number, `sets` (which files made one state), and `did`, one line for each build or test."""

    def __init__(self, folder):
        self.folder, self.guard = Path(folder), threading.Lock()
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)

    @staticmethod
    def text(files):
        return json.dumps(files, sort_keys=True, ensure_ascii=False).encode()

    def of(self, work):
        return self.folder / str(int(work))

    @staticmethod
    def private(folder):
        for f in (folder.parent, folder):
            f.mkdir(mode=0o700, exist_ok=True)

    def has(self, work, one):
        return bool(NUMBER.fullmatch(one)) and (self.of(work) / 'files' / one).is_file()

    def put(self, work, one, raw):
        if len(raw) > BIGGEST:
            raise Wrong(f'A file may have {BIGGEST // 1024 // 1024} MB at most.')
        if number(raw) != one:
            raise Wrong('A file changed while it was sent. Try again.')
        folder = self.of(work) / 'files'
        with self.guard:
            self.private(folder)
            if self.has(work, one):
                return
            if sum(f.stat().st_size for f in folder.iterdir()) + len(raw) > ALL:
                raise Wrong('This work has sent too much to the Mac already. Are build products among the files?')
            write(folder / one, raw)

    def get(self, work, one):
        if not self.has(work, one):
            raise KeyError(one)
        return (self.of(work) / 'files' / one).read_bytes()

    def did(self, work, what, files):
        """`files` is the state it was done with. -> the name of that state."""
        raw = self.text(files)
        name, folder = hashlib.sha256(raw).hexdigest(), self.of(work) / 'sets'
        with self.guard:
            self.private(folder)
            if not (folder / name).exists():
                write(folder / name, raw)
            with os.fdopen(os.open(self.of(work) / 'did', os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600), 'a') as stream:
                stream.write(json.dumps({**what, 'files': name}) + '\n')
        return name

    def done(self, work):
        try:
            text = (self.of(work) / 'did').read_text()
        except FileNotFoundError:
            return []
        out = []
        for line in text.splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                pass                                           # cut off when Forge was killed
        return out

    def counts(self, work):
        """For the screens."""
        did = [d['act'] for d in self.done(work)]
        return {'builds': did.count('build'), 'tests': did.count('test')}

    def works(self):
        return sorted(int(f.name) for f in self.folder.iterdir() if f.name.isdecimal())

    def keep(self, works):
        """Only these are still open. Everything else was merged or dropped."""
        works = {str(int(w)) for w in works}
        for folder in self.folder.iterdir():
            if folder.name not in works:
                shutil.rmtree(folder)
