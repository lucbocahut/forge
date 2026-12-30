"""Code in, work out. Both are Git bundles, so an agent never sees another project and never speaks to a Git server."""
import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile

OID = re.compile(r'[0-9a-f]{40}|[0-9a-f]{64}')
MAX_BUNDLE, MAX_CONTENT = 16 * 1024**2, 512 * 1024**2


class Unusable(ValueError):
    pass


class Source:
    """`path(project)` is its bare copy, which someone else keeps up to date. It is only read here."""
    def __init__(self, path):
        self.path = path

    @staticmethod
    def git(path, *args, check=True, input=None, timeout=300):
        env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'HOME': '/nonexistent', 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
               'GIT_TERMINAL_PROMPT': '0', 'GIT_NO_REPLACE_OBJECTS': '1', 'LC_ALL': 'C'}
        try:
            done = subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '--git-dir', str(path), *args], env=env, input=input, capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise Unusable('git took too long') from None
        if check and done.returncode:
            raise Unusable('Git could not read it')
        return done.stdout if check else done

    def apart(self, project, folder):
        """An empty copy that can read the project's objects and write none of them."""
        self.git(folder, 'init', '-q', '--bare', folder)
        (Path(folder) / 'objects/info/alternates').write_text(str((self.path(project) / 'objects').resolve()) + '\n')

    def pack(self, project, commits, target):
        """Only what these commits contain, in one file."""
        commits = sorted(set(commits))
        if not commits or any(not OID.fullmatch(c) for c in commits):
            raise Unusable('not a commit')
        with tempfile.TemporaryDirectory(dir=Path(target).parent, prefix='.pack-') as folder:
            self.apart(project, folder)
            for commit in commits:
                self.git(folder, 'update-ref', 'refs/forge/in/' + commit, commit)
            self.git(folder, 'bundle', 'create', '-q', str(target), *('refs/forge/in/' + c for c in commits))

    def number(self, project, commit, name):
        """Of one file at one commit; None when it is not there."""
        if not OID.fullmatch(commit or ''):
            raise Unusable('not a commit')
        done = self.git(self.path(project), 'cat-file', 'blob', f'{commit}:{name}', check=False)
        return None if done.returncode else hashlib.sha256(done.stdout).hexdigest()

    def accept(self, project, bundle, head, base, secrets):
        """Checks the work in a copy apart -> its files. An agent's word is never taken for it. Who publishes it checks again."""
        if head == base:
            raise Unusable('it changed nothing')
        if not OID.fullmatch(head or '') or not Path(bundle).exists() or not 0 < Path(bundle).stat().st_size <= MAX_BUNDLE:
            raise Unusable('its work is missing or too big')
        with tempfile.TemporaryDirectory(dir=Path(bundle).parent, prefix='.look-') as folder:
            self.apart(project, folder)
            self.git(folder, '-c', 'transfer.fsckObjects=true', '-c', 'transfer.unpackLimit=1', '-c', 'protocol.file.allow=always',
                     'fetch', '-q', '--no-tags', str(bundle), 'refs/forge/kept/head:refs/forge/kept/head')
            if self.git(folder, 'rev-parse', 'refs/forge/kept/head').decode().strip() != head:
                raise Unusable('its work is another commit than it said')
            if self.git(folder, 'merge-base', '--is-ancestor', base, head, check=False).returncode:
                raise Unusable('its work does not stand on the commit it started from')
            self.search(folder, head, base, secrets)
            return self.files(folder, head)

    def files(self, folder, head):
        """Every ordinary file of a commit -> {path: [Git's number, can it be run]}, as a builder's tool names them for the Mac."""
        out = {}
        for line in filter(None, self.git(folder, 'ls-tree', '-r', '-z', head).split(b'\0')):
            about, name = line.split(b'\t', 1)
            mode, _, one = about.decode().split()
            path = name.decode(errors='replace')
            if mode in ('100644', '100755') and path.split('/')[0].casefold() != '.github':
                out[path] = [one, mode == '100755']
        return out

    def search(self, folder, head, base, secrets):
        """No login may be in any new commit, file or file name."""
        names = self.git(folder, 'rev-list', '--objects', head, '^' + base)
        ids = b''.join(line.split(b' ')[0] + b'\n' for line in names.splitlines())
        sizes = self.git(folder, 'cat-file', '--batch-check=%(objectsize)', input=ids).split()
        if sum(map(int, sizes)) > MAX_CONTENT:
            raise Unusable('its work is too big')
        content = names + self.git(folder, 'cat-file', '--batch', input=ids)
        if any(s.encode() in content for s in secrets):
            raise Unusable('there is a login in its work')
        parts = iter(self.git(folder, 'diff-tree', '-r', '-z', base, head).split(b'\0'))        # Git itself refuses names such as ".." and ".git"
        for about, name in zip(parts, parts):
            _, mode, _, blob, _ = about.split(b' ')
            if mode == b'160000':
                raise Unusable('it points to another project')
            if mode == b'120000':
                goal = self.git(folder, 'cat-file', 'blob', blob.decode()).decode(errors='replace')
                if not os.path.normpath(os.path.join('/p', os.path.dirname(name.decode(errors='replace')), goal)).startswith('/p/'):
                    raise Unusable('it has a link that leaves the project')
