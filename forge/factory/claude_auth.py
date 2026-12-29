"""What Forge must know about a renewable Claude sign-in: whether it still holds one, and until when its access key works."""


def _login(value):
    login = value.get('claudeAiOauth') if isinstance(value, dict) else None
    return login if isinstance(login, dict) else None


def problem(value):
    """Why no worker can use this sign-in, or None. Claude Code empties both keys when a renewal is refused."""
    login = _login(value)
    if login is None:
        return 'unreadable'
    return None if login.get('accessToken') or login.get('refreshToken') else 'signed_out'


def expires_at(value):
    """When its access key ends. Unknown counts as over: a worker may then have to renew it."""
    at = (_login(value) or {}).get('expiresAt')
    return at / 1000 if type(at) in (int, float) else 0
