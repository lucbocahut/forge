#!/usr/bin/python3 -I
"""Stands in front of cargo, and in the place of rustup. It installs nothing and never changes the version on its own.

- A project that asks for another version of Rust hears so in plain words. Without this, the version here would be used silently.
- Packages are kept inside the project, in cargo-packages, where Forge can put the ready ones and where Git does not look.
"""
import os
from pathlib import Path
import shutil
import sys
import tomllib

RUST = Path('/usr/local/rust')
HERE = (RUST / 'version').read_text().strip()
MISSING = 78


def stop(asked, where):
    print(f'Rust {asked} is missing. {where} asks for it, and this agent has Rust {HERE}. Nothing is installed while an agent works.\n'
          f'An agent answers `blocked` and names the missing tool: Rust {asked}. A person first has to add that version to Forge.', file=sys.stderr)
    raise SystemExit(MISSING)


def upwards(start, names):
    for folder in (start, *start.parents):
        for name in names:
            if (folder / name).is_file():
                return folder / name


def begin(arguments):
    """Where the project is: the folder of --manifest-path, or this one."""
    for place, value in enumerate(arguments):
        if value == '--':
            break
        if value == '--manifest-path' and place + 1 < len(arguments):
            return Path(arguments[place + 1]).resolve().parent
        if value.startswith('--manifest-path='):
            return Path(value.partition('=')[2]).resolve().parent
    return Path.cwd()


def wanted(file):
    text = file.read_text()
    try:
        return str(tomllib.loads(text)['toolchain']['channel'])
    except (tomllib.TOMLDecodeError, KeyError, TypeError):
        return text.strip() if file.name == 'rust-toolchain' and len(text.split()) == 1 else ''


def main():
    arguments = sys.argv[1:]
    if Path(sys.argv[0]).name == 'rustup':
        print(f'There is no rustup here. This agent has Rust {HERE} with rustfmt and clippy, and nothing is installed while an agent works.\n'
              'The targets for iPhones are only on the Mac, where the app is built.', file=sys.stderr)
        raise SystemExit(MISSING)
    fits = {HERE, HERE.rpartition('.')[0], 'stable'}
    if arguments and arguments[0].startswith('+'):
        if arguments[0][1:] not in fits:
            stop(arguments[0][1:], 'This command')
        arguments = arguments[1:]
    start = begin(arguments)
    if file := upwards(start, ('rust-toolchain', 'rust-toolchain.toml')):
        asked = wanted(file)
        if asked and asked.split('-')[0] not in fits:
            stop(asked, file.name)
    if 'CARGO_HOME' not in os.environ:
        project = upwards(start, ('Cargo.lock',)) or upwards(start, ('Cargo.toml',))
        home = project.parent / 'cargo-packages' if project else Path('/tmp/packages')
        home.mkdir(parents=True, exist_ok=True)
        for name, source in (('config.toml', '/opt/forge/cargo.toml'), ('.gitignore', None)):
            if not (home / name).exists():
                shutil.copyfile(source, home / name) if source else (home / name).write_text('*\n')
        os.environ['CARGO_HOME'] = str(home)
    os.execv(RUST / 'bin/cargo', ['cargo', *arguments])


if __name__ == '__main__':
    main()
