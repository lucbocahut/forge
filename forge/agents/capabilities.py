"""What a machine offers, and whether that is enough for an agent.

A capability comes from an image layer or from something connected to the machine. It counts
only with a passed proof of exactly the version that is there now.
"""
from dataclasses import dataclass, asdict
import json

# Not in an image: these come with a machine or an account that somebody connected.
CONNECTED = {
    'iphone': 'Xcode and the iPhone simulator, on a Mac',
    'xcode': 'a place on the Mac where a builder builds, tests and looks at an iPhone app while it works',
    'claude': 'a Claude subscription',
    'codex': 'a Codex subscription',
    'local': 'a model that runs on the machine itself',
}


@dataclass(frozen=True)
class Offer:
    capability: str
    provider: str    # 'image' or 'connected'
    version: str     # the image layer, or the version of what is connected
    proved: str      # the version that passed the proof, empty when none did
    proved_at: str   # date and time of that proof


def load(text):
    offers = [Offer(**item) for item in json.loads(text)]
    if len({o.capability for o in offers}) != len(offers):
        raise ValueError('A machine offers each capability once.')
    return {o.capability: o for o in offers}


def dump(offers):
    return json.dumps([asdict(offers[name]) for name in sorted(offers)], indent=1) + '\n'


def missing(agent, offers, layers=None):
    """Plain sentences; an empty list means the agent can work here.

    `layers` are today's versions of the image layers, so a proof of an older image does not count."""
    found = []
    for name in (*agent.needs, agent.program):
        offer = offers.get(name)
        if offer is None:
            found.append(f'{name}: not on this machine' + (f' (needs {CONNECTED[name]}).' if name in CONNECTED else '.'))
            continue
        now = (layers or {}).get(name, offer.version) if offer.provider == 'image' else offer.version
        if not offer.proved:
            found.append(f'{name}: here, but never proven to work.')
        elif offer.proved != now:
            found.append(f'{name}: changed since the last proof on {offer.proved_at[:10]}.')
    return found
