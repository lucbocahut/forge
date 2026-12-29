"""GitHub signs for each build a paper that says which build it is. Here it is read: who signed it, for whom, and until when.

A build asks GitHub for its paper itself, so no key has to be kept in a repository or its settings.
"""
import base64
import hashlib
import json
import threading
import time
from urllib.request import Request, urlopen

ISSUER, AUDIENCE = 'https://token.actions.githubusercontent.com', 'forge-phone'
SHA256 = bytes.fromhex('3031300d060960864801650304020105000420')           # says "this is a SHA-256 number" inside a signature
OLD = 3600                                                                # seconds GitHub's public keys are remembered
SLACK = 60


class Wrong(ValueError):
    pass


def part(text):
    return base64.b64decode(text + '=' * (-len(text) % 4), altchars=b'-_', validate=True)


def signed(message, signature, n, e):
    """RSA with SHA-256, as in RFC 8017: the whole block is built anew and compared, nothing in it is searched."""
    size = (n.bit_length() + 7) // 8
    if n.bit_length() < 2048 or len(signature) != size or int.from_bytes(signature, 'big') >= n:
        return False
    number = SHA256 + hashlib.sha256(message).digest()
    return pow(int.from_bytes(signature, 'big'), e, n).to_bytes(size, 'big') == b'\0\1' + b'\xff' * (size - len(number) - 3) + b'\0' + number


def published():
    with urlopen(Request(ISSUER + '/.well-known/jwks', headers={'User-Agent': 'forge'}), timeout=10) as answer:
        return json.loads(answer.read(256 * 1024))


class Proofs:
    """Each paper counts once."""

    def __init__(self, keys=published, clock=time.time):
        self.ask, self.clock, self.keys, self.asked, self.seen, self.guard = keys, clock, {}, 0, {}, threading.Lock()

    def key(self, name):
        now = self.clock()
        if name not in self.keys and now - self.asked > SLACK or now - self.asked > OLD:       # a stranger cannot make Forge ask GitHub all the time
            self.asked = now
            self.keys = {k['kid']: (int.from_bytes(part(k['n']), 'big'), int.from_bytes(part(k['e']), 'big')) for k in self.ask()['keys'] if k.get('kty') == 'RSA'}
        if name not in self.keys:
            raise Wrong('unknown key')
        return self.keys[name]

    def read(self, paper):
        """What it says, or Wrong."""
        try:
            first, second, third = paper.split('.')
            head, says, signature = json.loads(part(first)), json.loads(part(second)), part(third)
            if head['alg'] != 'RS256':
                raise Wrong('another kind of signature')
            now = self.clock()
            with self.guard:
                if not signed(f'{first}.{second}'.encode(), signature, *self.key(head['kid'])):
                    raise Wrong('not signed by GitHub')
                if says['iss'] != ISSUER or says['aud'] != AUDIENCE or not says['nbf'] - SLACK <= now <= says['exp'] + SLACK:
                    raise Wrong('not for us, or not now')
                self.seen = {k: t for k, t in self.seen.items() if t > now}
                if says['jti'] in self.seen:
                    raise Wrong('used before')
                self.seen[says['jti']] = says['exp'] + 2 * SLACK
            return says
        except Wrong:
            raise
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise Wrong(f'not a paper of GitHub ({type(error).__name__})') from None
