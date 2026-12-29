"""The project's commits on this machine: fetched from GitHub, given to agents as one file, and an agent's result read back.

An agent's result is data from a stranger. It is opened apart from the project's own commits, never checked out, and nothing in it runs.
"""
import base64
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
from urllib.parse import quote
import zlib

from .wire import Away

SHA = re.compile('[0-9a-f]{40}')
PACKED, ONE, ALL = 16 * 1024**2, 16 * 1024**2, 128 * 1024**2     # bytes: the file, one object, everything unpacked
FILE, SENT, FILES, OBJECTS = 4 * 1024**2, 64 * 1024**2, 1000, 100_000
ASK = '#!/bin/sh\ncase "$1" in Username*) echo x-access-token;; *) printf "%s\\n" "$FORGE_GITHUB_TOKEN";; esac\n'


class Bad(Exception):
    """The result cannot be used, and trying again will not help."""


@dataclass(frozen=True)
class Change:
    path: str
    mode: str | None                         # None: removed
    oid: str | None
    content: bytes | None


@dataclass(frozen=True)
class Result:
    tree: str
    parents: tuple
    changes: tuple
    holds: tuple = ()                        # which of `others` are in it


class Source:
    def __init__(self, folder, address, wire):
        self.folder, self.address, self.wire = Path(folder), address, wire

    def git(self, *args, at=None, data=None, env=None, bad=None, seconds=60):
        """-> what git printed. With `bad`, a failure is the result's fault."""
        clean = {k: os.environ[k] for k in ('PATH', 'LANG', 'TMPDIR') if k in os.environ}
        clean.update(HOME='/nonexistent', GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1', GIT_TERMINAL_PROMPT='0', GIT_NO_REPLACE_OBJECTS='1')
        try:
            done = subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'gc.auto=0', '-C', str(at or self.folder), *args],
                                  input=data, env={**clean, **(env or {})}, capture_output=True, timeout=seconds)
        except subprocess.TimeoutExpired:
            raise (Bad(bad) if bad else Away('Git took too long.')) from None
        if done.returncode:
            raise Bad(bad) if bad else Away(f'Git could not {args[0]}.')          # its own words may hold an address
        return done.stdout

    def has(self, *commits):
        try:
            return all(self.git('cat-file', '-t', c, bad='no').strip() == b'commit' for c in commits)
        except (Bad, OSError):
            return False

    def fetch(self, main):
        """Take in the main branch and Forge's own branches."""
        if not (self.folder / 'HEAD').exists():
            shutil.rmtree(self.folder, ignore_errors=True)
            fresh = self.folder.with_name(self.folder.name + '.new')
            shutil.rmtree(fresh, ignore_errors=True)
            fresh.mkdir(parents=True)
            self.git('init', '-q', '--bare', at=fresh)
            fresh.rename(self.folder)
        for fresh in (False, True):
            with tempfile.TemporaryDirectory(prefix='forge-login-') as place:
                ask = Path(place) / 'ask'
                ask.write_text(ASK)
                ask.chmod(0o700)
                try:
                    self.git('-c', 'credential.helper=', '-c', 'http.followRedirects=false', 'fetch', '-q', '--prune', '--no-tags', '--no-write-fetch-head', self.address,
                             f'+refs/heads/{main}:refs/heads/{main}', '+refs/heads/forge/*:refs/heads/forge/*',
                             env={'GIT_ASKPASS': str(ask), 'FORGE_GITHUB_TOKEN': self.wire.token(fresh)}, seconds=600)
                    return
                except Away:
                    if fresh:
                        raise

    def need(self, main, *commits):
        if not self.has(*commits):
            self.fetch(main)
            if not self.has(*commits):
                raise Bad('A commit it builds on is not on GitHub.')

    def give(self, path, main, **commits):
        """Write one file with these commits, for an agent that has no way to GitHub. Each is found there as refs/forge/in/<name>."""
        self.need(main, *commits.values())
        refs = [f'refs/forge/in/{name}' for name in commits]
        with tempfile.TemporaryDirectory(prefix='forge-give-') as place:
            self.git('init', '-q', '--bare', at=place)
            env = {'GIT_ALTERNATE_OBJECT_DIRECTORIES': str((self.folder / 'objects').resolve())}
            for ref, commit in zip(refs, commits.values()):
                self.git('update-ref', ref, commit, at=place, env=env)
            self.git('bundle', 'create', '-q', str(Path(path).resolve()), *refs, at=place, env=env, seconds=600)

    def take(self, path, head, base, parent, others=(), secrets=()):
        """Read an agent's result: what `head` changes compared with `parent`, the last commit of this work on GitHub.

        It began at `base`. That is older than `parent` when a result came too late to count: the branch then goes on from
        there with the new files. `others` are commits of the main branch it was given; those it merged become parents too.
        """
        try:
            with open(path, 'rb') as file:
                raw = file.read(PACKED + 1)
        except OSError:
            raise Bad('The result is not there.') from None
        if len(raw) > PACKED:
            raise Bad('The result is too large.')
        head_lines, found, pack = raw.partition(b'\n\n')
        lines = head_lines.split(b'\n')
        if not found or lines[0] not in (b'# v2 git bundle', b'# v3 git bundle') or not SHA.fullmatch(str(head)):
            raise Bad('The result is not a Git bundle.')
        if head.encode() not in (line.split(b' ')[0] for line in lines[1:] if line[:1] not in (b'-', b'@')):
            raise Bad('The result does not hold the commit it names.')
        measure(pack)
        with tempfile.TemporaryDirectory(prefix='forge-result-') as place:
            env = {'GIT_ALTERNATE_OBJECT_DIRECTORIES': str((self.folder / 'objects').resolve())}

            def git(*args, bad='The result is damaged.', **more):
                return self.git(*args, at=place, env=env, bad=bad, **more)

            def holds(old, new):
                return not git('rev-list', '--max-count=1', old, '^' + new).strip()

            git('init', '-q', '--bare')
            git('index-pack', '--stdin', '--fix-thin', '--strict', f'--max-input-size={PACKED}', data=pack)
            git('rev-list', '--quiet', '--objects', head, '^' + base)
            if not holds(base, head):
                raise Bad('The result does not build on the commit it was given.')
            parents = [parent]
            for other in (base, *others):
                if holds(other, head) and not any(holds(other, p) for p in parents):
                    parents.append(other)
            tree = git('rev-parse', head + '^{tree}').decode().strip()
            fields = git('diff-tree', '-r', '-z', '--raw', '--no-renames', '--no-abbrev', parent, head).split(b'\0')[:-1]
            if len(fields) // 2 > FILES:
                raise Bad(f'The result changes more than {FILES} files.')
            if not fields and len(parents) == 1:
                raise Bad('The result changes nothing.')
            return Result(tree, tuple(parents), self.changes(git, fields, secrets), tuple(o for o in others if holds(o, head)))

    def join(self, head, tip, secrets=()):
        """This work together with a newer main version, as Git merges them. The changes are those of the work, compared with `tip`."""
        out = self.git('merge-tree', '--write-tree', '--no-messages', head, tip, bad='It does not fit with the main version any more.')
        tree = out.decode().split('\n')[0].strip()
        fields = self.git('diff-tree', '-r', '-z', '--raw', '--no-renames', '--no-abbrev', tip, tree).split(b'\0')[:-1]
        return Result(tree, (head, tip), self.changes(self.git, fields, secrets), (tip,))

    def changes(self, git, fields, secrets):
        changes, size = [], 0
        for about, name in zip(fields[::2], fields[1::2]):
            _, mode, _, oid, _ = about.decode().split(' ')
            try:
                name = name.decode()
            except UnicodeDecodeError:
                raise Bad('A file name is not readable text.') from None
            if any(part in ('', '.', '..') or part.lower() == '.git' for part in name.split('/')) or re.search(r'[\x00-\x1f\x7f\\]', name):
                raise Bad('A file has a name that is not allowed.')
            if mode == '000000':
                changes.append(Change(name, None, None, None))
                continue
            if mode not in ('100644', '100755', '120000', '160000'):
                raise Bad(f'This kind of file is not allowed: {name}')
            content = None
            if mode != '160000':
                length = int(git('cat-file', '-s', oid))
                size += length
                if length > FILE or size > SENT:
                    raise Bad(f'This file is too large: {name}')
                content = git('cat-file', 'blob', oid)
                if content.startswith(b'version https://git-lfs.github.com/'):
                    raise Bad(f'Large file storage is not supported: {name}')
            if carries(name.encode() + b'\n' + (content or b''), secrets):
                raise Bad('The result holds a login or a key.')
            changes.append(Change(name, mode, oid, content))
        return tuple(changes)


def carries(data, secrets):
    """Whether these bytes hold one of these values: plain, in base64 (also wrapped over lines), or URL-encoded."""
    dense = re.sub(rb'\s+', b'', data)
    for secret in filter(None, secrets):
        raw, encoded = secret.encode(), quote(secret, safe='')
        forms = {raw, json.dumps(secret)[1:-1].encode(), encoded.encode(), re.sub('%..', lambda m: m[0].lower(), encoded).encode()}
        for before in range(3):              # base64 looks different at each of three offsets; only what the neighbours cannot change counts
            text = base64.b64encode(b'\0' * before + raw)[(before * 8 + 5) // 6:(before + len(raw)) * 8 // 6]
            forms |= {text, text.translate(bytes.maketrans(b'+/', b'-_'))}
        if any(form in data or form in dense for form in forms):
            return True
    return False


def measure(pack):
    """Add up what a pack unpacks to, before Git is allowed to do it."""
    try:
        if pack[:4] != b'PACK' or len(pack) < 32:
            raise ValueError
        version, count = struct.unpack('!II', pack[4:12])
        if version not in (2, 3) or count > OBJECTS:
            raise ValueError
        at, total = 12, 0
        for _ in range(count):
            byte = pack[at]; at += 1
            kind, size, shift = byte >> 4 & 7, byte & 15, 4
            while byte & 128:
                byte = pack[at]; at += 1
                size |= (byte & 127) << shift; shift += 7
            if kind == 6:
                while pack[at] & 128:
                    at += 1
                at += 1
            elif kind == 7:
                at += 20
            elif kind not in (1, 2, 3, 4):
                raise ValueError
            opened, real, start = zlib.decompressobj(), 0, b''
            while not opened.eof:
                block = pack[at:at + 65536]
                out = opened.decompress(block, min(65536, max(1, size - real + 1)))
                # At the end, Python may name the same rest in both.
                used = len(block) - len(opened.unused_data if opened.eof else opened.unconsumed_tail)
                if not used and not out:
                    raise ValueError
                at += used; real += len(out); start = (start + out)[:32]
                if real > size:
                    raise ValueError
            if real != size:
                raise ValueError
            if kind in (6, 7):               # a difference says how large the whole becomes
                offset = 0
                for _ in range(2):
                    whole = shift = 0
                    while True:
                        byte = start[offset]; offset += 1
                        whole |= (byte & 127) << shift; shift += 7
                        if not byte & 128:
                            break
                    size = max(size, whole)
            total += size
            if size > ONE or total > ALL:
                raise Bad('The result is too large.')
        if at != len(pack) - 20 or hashlib.sha1(pack[:-20]).digest() != pack[-20:]:
            raise ValueError
    except (ValueError, IndexError, struct.error, zlib.error):
        raise Bad('The result is damaged.') from None
