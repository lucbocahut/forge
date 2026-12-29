"""A Claude subscription login: Forge renews it, and a worker gets only its access key.

The renewal code works once. While workers held it, several of them used the
same one: the first got a new login, the others an empty one (live incident,
29 Dec). codex_auth has the steps that both providers share.
"""
from copy import deepcopy

NAME, LOGIN_FILE, HOME, HOME_ENV, MEMORY, SECONDS = 'claude', '.credentials.json', '.claude', 'CLAUDE_CONFIG_DIR', '1g', 100
LOGIN_CONFIG = {}


def _login(auth):
    login = auth.get('claudeAiOauth') if isinstance(auth, dict) else None
    return login if isinstance(login, dict) else {}


def renewable(auth):
    """None when Forge can keep renewing this login, else why not. Claude Code empties both keys when a renewal is refused."""
    login = _login(auth)
    if not login:
        return 'unreadable'
    if login.get('refreshToken'):
        return None
    return 'access_only' if login.get('accessToken') else 'signed_out'


def account(auth):
    """The file does not name its account, so only a login that can be renewed is asked for."""
    if renewable(auth):
        raise ValueError('Claude needs a login that Forge can renew; reconnect it')


def expires_at(auth):
    at = _login(auth).get('expiresAt')
    return at / 1000 if type(at) in (int, float) else 0


def stale(auth):
    """Claude Code renews only a login that is about to end, so the copy that is renewed says that it has ended."""
    return {**auth, 'claudeAiOauth': {**auth['claudeAiOauth'], 'expiresAt': 1}}


def isolation(runner):
    """Claude Code starts only where its sandbox works, also when it runs no command. This is what its workers have."""
    from .runner import process_isolation
    return [*process_isolation(runner.config), '--security-opt', 'seccomp=' + str(runner.seccomp_policy(runner.config)),
            '--env', 'PATH=/opt/forge/claude-tools:/usr/local/bin:/usr/bin:/bin']


def access_only(auth, clock):
    result = deepcopy(auth)
    result['claudeAiOauth']['refreshToken'] = ''
    return result


# Executed by the pinned image, with a private login directory and no repository. Claude Code has no
# command that only renews: the smallest request does it, and proves that the new key works. Nothing it prints is kept.
REFRESH_SCRIPT = r'''
import json, os, subprocess, sys
env = {k: v for k, v in os.environ.items() if k != 'CLAUDE_CODE_PROXY_RESOLVES_HOSTS'}
env.update(DISABLE_AUTOUPDATER='1', CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1')
try:
    done = subprocess.run(['claude', '-p', '--model', 'haiku', '--tools', '', '--setting-sources', '', '--strict-mcp-config',
                           '--mcp-config', '{"mcpServers":{}}', '--no-session-persistence', 'Reply with OK.'],
                          env=env, cwd='/tmp', stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=80)
    login = json.load(open(env['CLAUDE_CONFIG_DIR'] + '/.credentials.json'))['claudeAiOauth']
except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
    sys.exit(1)
sys.exit(0 if login.get('refreshToken') and login.get('expiresAt', 0) > 1 else 1)
'''
