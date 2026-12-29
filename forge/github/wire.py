"""One request to GitHub at a time. It ends in an answer, in `No` (GitHub refused) or in `Away` (come back later).

After `Away` nobody knows whether a request that changes something arrived. Whoever sent it has to look.
"""
from email.utils import parsedate_to_datetime
import http.client
import json
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

LARGEST = 32 * 1024 * 1024
OUTAGE, LIMITED, LOCKED_OUT = 30, 60, 600    # seconds to wait when GitHub does not say


class Away(Exception):
    def __init__(self, why, seconds=OUTAGE, counted=True):
        super().__init__(why)
        self.why, self.seconds, self.counted = why, seconds, counted     # counted: wait longer each time


class No(Exception):
    def __init__(self, status, words=''):
        super().__init__(f'GitHub refused ({status}). {words}'.strip())
        self.status, self.words = status, words


class Stay(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None                          # a login never follows to another address


class Wire:
    def __init__(self, login, address='https://api.github.com', timeout=20):
        """`login(fresh)` gives a token that works now; with fresh=True, not the one it gave before."""
        here = urlsplit(address)
        if here.scheme != 'https' and here.hostname != '127.0.0.1':
            raise ValueError('GitHub is only reached over https')
        self.login, self.address, self.timeout = login, address, timeout
        self.opener = build_opener(Stay())

    def token(self, fresh=False):
        try:
            token = self.login(fresh)
        except Exception:                    # its words could hold the login
            token = None
        if not isinstance(token, str) or not re.fullmatch(r'[\x21-\x7e]+', token):
            raise Away('There is no login for GitHub right now.', LOCKED_OUT, False)
        return token

    def ask(self, method, path, data=None):
        for fresh in (False, True):
            token = self.token(fresh)
            try:
                return self.once(method, path, data, token)
            except No as no:
                if no.status != 401:
                    raise
        raise Away('GitHub does not accept the login.', LOCKED_OUT, False)

    def once(self, method, path, data, token):
        request = Request(self.address + path, method=method, data=None if data is None else json.dumps(data).encode(), headers={
            'Authorization': 'Bearer ' + token, 'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28',
            'User-Agent': 'forge', 'Content-Type': 'application/json'})
        try:
            with self.opener.open(request, timeout=self.timeout) as answer:
                raw = answer.read(LARGEST + 1)
                if len(raw) > LARGEST:
                    raise No(413, 'The answer is too large.')
                return json.loads(raw) if raw else None
        except HTTPError as error:
            status, headers = error.code, error.headers
            try:
                words = str(json.loads(error.read(65536)).get('message', ''))
            except (OSError, ValueError, AttributeError, http.client.HTTPException):
                words = ''
            finally:
                error.close()
        except (URLError, OSError, ValueError, http.client.HTTPException):
            raise Away('GitHub does not answer.') from None
        words = re.sub(r'\s+', ' ', words.replace(token, '***'))[:300]
        if status >= 500 or status == 408:
            raise Away('GitHub has a problem.')
        if status == 429 or status == 403 and (headers.get('Retry-After') or headers.get('X-RateLimit-Remaining') == '0' or 'rate limit' in words.lower()):
            raise Away('GitHub limits how much may be asked.', *pause(headers))
        raise No(status, words)

    def graph(self, query, **variables):
        answer = self.ask('POST', '/graphql', {'query': query, 'variables': variables})
        if not isinstance(answer, dict):
            raise Away('GitHub gave half an answer.')
        errors = answer.get('errors')
        if errors:
            first = errors[0] if isinstance(errors, list) and isinstance(errors[0], dict) else {}
            kind = first.get('type')
            if kind == 'RATE_LIMITED':
                raise Away('GitHub limits how much may be asked.', LIMITED)
            if kind is None and 'went wrong' in str(first.get('message')):
                raise Away('GitHub has a problem.')
            raise No({'NOT_FOUND': 404, 'FORBIDDEN': 403}.get(kind, 422), re.sub(r'\s+', ' ', str(first.get('message', '')))[:300])
        if not isinstance(answer.get('data'), dict):
            raise Away('GitHub gave half an answer.')
        return answer['data']


def pause(headers):
    """How long GitHub wants to be left alone, by its own clock -> (seconds, whether to wait longer each time)"""
    try:
        if headers.get('Retry-After'):
            return max(1, min(int(headers['Retry-After']), 7200)), False
        if headers.get('X-RateLimit-Remaining') == '0':
            try:
                there = parsedate_to_datetime(headers['Date']).timestamp()
            except (TypeError, ValueError):
                there = time.time()
            return max(1, min(int(headers['X-RateLimit-Reset']) - there + 1, 7200)), False
    except (TypeError, ValueError):
        pass
    return LIMITED, True
