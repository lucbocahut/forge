"""Takes the numbers that `reader.py` sends from the Mac. They come in, and nothing goes back: no orders, no facts, not even a reason.

A build on that Mac can reach this door too, so it opens only with the key, which the builds' account cannot read.
"""
import hmac
import math

from .phones import Answers

PORT = 8793
MOST = 1024                      # bytes
RANGES = {'battery': (0, 1), 'charger_w': (0, 1000), 'used_w': (0, 1000), 'speed': (0, 10), 'theirs': (0, 10000), 'free_gb': (0, 10000)}


def check(said):
    """-> the same numbers, or ValueError. Nothing else may be in it. An older reader does not say how much memory is free."""
    said = {'free_gb': None, **said}
    if set(said) != set(RANGES):
        raise ValueError('other fields')
    for name, (least, most) in RANGES.items():
        x = said[name]
        if x is None and name != 'theirs':
            continue
        if type(x) not in (int, float) or not math.isfinite(x) or not least <= x <= most:
            raise ValueError(name)
    if type(said['theirs']) is not int:
        raise ValueError('theirs')
    return said


class FromReader(Answers):
    """`self.server.books` is what `Mac` was given: here (key, what takes the numbers)."""

    def do_POST(self):
        key, take = self.server.books
        try:
            kind, _, given = self.headers.get('Authorization', '').partition(' ')
            if self.headers.get('Host', '').partition(':')[0] != '127.0.0.1' or self.headers.get('Origin') or kind != 'Bearer' or not hmac.compare_digest(given.encode(), key.encode()):
                return self.reply(403)
            if self.path != '/power':
                return self.reply(404)
            take(check(self.body(MOST)))
            self.reply(204)
        except (ValueError, RecursionError):
            self.reply(400)
        except OSError:
            pass
