"""A copy of what cannot be made again: what the engine knows, what was said to GitHub, results that are not there yet, and the settings.

Not in it: commits (GitHub has them), installed packages, and every sign-in. A code to renew a sign-in works once, so an old copy of it
would be worth nothing, and a second place to steal it from.
"""
import json
from pathlib import Path
import shutil
import sqlite3
import time

KEEP = 14


def copy(source, target):
    """A database as it is at one moment, also while Forge runs."""
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    a, b = sqlite3.connect(f'file:{source}?mode=ro', uri=True, timeout=60), sqlite3.connect(target)
    try:
        a.backup(b)
        b.execute('PRAGMA journal_mode = DELETE')
        if b.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise RuntimeError(f'{source.name} is damaged')
    finally:
        a.close(), b.close()


def make(settings, path, where, note='', clock=time.time):
    """-> the folder of the new copy. It has its name only once it is complete."""
    root, where = settings.root, Path(where)
    where.mkdir(mode=0o700, parents=True, exist_ok=True)
    name = time.strftime('%Y-%m-%d-%H%M%S', time.gmtime(clock()))
    new = where / ('.new-' + name)
    shutil.rmtree(new, ignore_errors=True)
    new.mkdir(mode=0o700)
    for source in [root / 'engine.sqlite', root / 'mac.sqlite', *root.glob('projects/*/github.sqlite')]:
        if source.exists():
            copy(source, new / 'data' / source.relative_to(root))
    runner = root / 'runner'
    if runner.exists():                                        # each file in it is complete or not there; what vanishes meanwhile was finished
        (new / 'data/runner').mkdir()
        for file in ('counts', 'boot'):
            if (runner / file).exists():
                shutil.copy2(runner / file, new / 'data/runner' / file)
        for session in (runner / 'sessions').glob('[0-9a-f]*'):
            try:
                shutil.copytree(session, new / 'data/runner/sessions' / session.name, ignore=lambda folder, names: {n for n in names if n in ('secrets', 'input') or n.endswith('.new')})
            except (OSError, shutil.Error):
                shutil.rmtree(new / 'data/runner/sessions' / session.name, ignore_errors=True)
    shutil.copy2(path, new / 'forge.toml')
    shutil.copytree(settings.agents, new / 'agents')
    (new / 'about.json').write_text(json.dumps({'made': clock(), 'note': note}))
    new.rename(where / name)
    for old in sorted(p for p in where.iterdir() if not p.name.startswith('.'))[:-KEEP]:
        shutil.rmtree(old)
    return where / name


def back(settings, copy_, stop=True):
    """Put a copy in place of what there is now, which is kept beside it. Forge must not be running. It comes back
    stopped, because the world went on since: only a person switches it on. Only right after a failed update that is not needed."""
    root, data = settings.root, Path(copy_) / 'data'
    if not (data / 'engine.sqlite').is_file():
        raise SystemExit(f'{copy_} is not a copy made by Forge.')
    aside = root / time.strftime('before-%Y-%m-%d-%H%M%S', time.gmtime())
    aside.mkdir(mode=0o700)
    for old in [root / 'runner', *root.glob('engine.sqlite*'), *root.glob('mac.sqlite*'), *root.glob('projects/*/github.sqlite*')]:
        if old.exists():
            (aside / old.relative_to(root)).parent.mkdir(parents=True, exist_ok=True)
            old.rename(aside / old.relative_to(root))
    shutil.copytree(data, root, dirs_exist_ok=True)
    if stop:
        db = sqlite3.connect(root / 'engine.sqlite')
        try:
            with db:
                db.execute("UPDATE setting SET value = 'stopped' WHERE name = 'mode'")
        finally:
            db.close()
    return aside
