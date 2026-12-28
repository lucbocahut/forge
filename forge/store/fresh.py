"""Make and select the store of a fresh host before its services start."""
from pathlib import Path

from ..core.store import DIRECTORY, MARKER, create_locked, maintenance, set_aside
from .db import StoreError, _private
from .runtime import selected, selection


def initialize(root):
    root = Path(root).absolute()
    _private(root, directory=True)
    if selection(root):
        return selected(root)
    with maintenance(root):
        # An installation from before the first store is never replaced.
        allowed = {'runtimes', 'state', DIRECTORY, '.migration-host.lock', '.sqlite-runtime.lock', 'state-supervisor.lock'}
        state = root / 'state'
        if (any(path.name not in allowed and not path.name.startswith(('.core-sqlite-', DIRECTORY + '-')) for path in root.iterdir())
                or state.exists() and any(path.name != MARKER + '.pending' for path in state.iterdir())):
            raise StoreError('existing_runtime', 'This directory already holds another installation')
        set_aside(root)
        return create_locked(root)
