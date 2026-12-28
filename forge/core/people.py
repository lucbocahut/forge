"""Who counts as a person. This is the only place that decides it."""
from dataclasses import dataclass

WRITERS = ('admin', 'maintain', 'write')


@dataclass(frozen=True)
class Actor:
    login: str
    source: str           # github, or operator: signed in to Forge.
    type: str = ''        # GitHub's own: User, Bot or Organization.
    permission: str = ''  # GitHub's, on the repository of the Work.


def is_person(actor, db=None):
    """A GitHub user with write access, never a bot; or an operator this store
    knows and has not disabled. That they are signed in is the web layer's check."""
    if not isinstance(actor, Actor) or not isinstance(actor.login, str) or not actor.login:
        return False
    if actor.source == 'operator':
        return db is not None and db.execute(
            'SELECT 1 FROM operator_identities WHERE enabled=1 AND login=? COLLATE NOCASE', (actor.login,)).fetchone() is not None
    return actor.source == 'github' and actor.type == 'User' and actor.permission in WRITERS
