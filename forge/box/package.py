"""The package that comes out of a session, checked before anyone uses it. Whatever does not fit is no result, and never a pass."""
import json
import re

CODES = {'ok': 0, 'failed': 1, 'red': 3, 'conflict': 4, 'refused': 5, 'late': 6, 'stopped': 7}      # as in inside/job.py
TALK = re.compile(r'[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}')


def leaves(value, least=12):
    """Every text in a login that is long enough to be a key."""
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return [x for v in value for x in leaves(v, least)]
    return [value] if isinstance(value, str) and len(value) >= least else []


def forms(secret):
    return {secret, json.dumps(secret)[1:-1], json.dumps(secret, ensure_ascii=False)[1:-1]}


def scrub(text, secrets):
    for s in sorted({f for s in secrets for f in forms(s)}, key=len, reverse=True):
        text = text.replace(s, '[removed]')
    text = re.sub(r'\b(?:gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+|sk-[A-Za-z0-9_-]{16,})\b', '[removed]', text)
    text = re.sub(r'\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b', '[removed]', text)
    return re.sub(r'''(refresh[_-]?token\\?["']?\s*[:=]\s*\\?["']?)[^\s"'\\,;&}]+''', r'\1[removed]', text, flags=re.IGNORECASE)


def holds(content, secrets):
    return any(f.encode() in content for s in secrets for f in forms(s))


def read(fence, got, secrets):
    """-> the report, scrubbed, as a dict that always has a status. The conversation in `got` is dropped when it may not be kept."""
    if got['memory']:
        return {'status': 'failed', 'why': 'It needed more memory than it has.', 'machine': True}
    raw = got['report'] or b''
    try:
        out = json.loads(scrub(raw.decode(), secrets))
        if out['fence'] != fence or CODES[out['status']] != got['code']:       # another session's, or not how it really ended
            raise ValueError()
    except (ValueError, KeyError, TypeError):
        return {'status': 'failed', 'why': 'It ended without a usable report.'}
    if not isinstance(out.get('conversation'), str) or not TALK.fullmatch(out['conversation']) or not got['conversation'] or holds(got['conversation'], secrets):
        out['conversation'] = None
    use = out.get('tokens')
    if not isinstance(use, dict) or any(type(use.get(k)) is not int or not 0 <= use[k] < 10**12 for k in ('in', 'cached', 'out')):
        out['tokens'] = None                                   # not counted, rather than counted wrong
    if out['status'] == 'ok' and holds(raw, secrets):
        out.update(status='failed', why='There is a login in its report.')
    return out
