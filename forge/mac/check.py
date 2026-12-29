"""What GitHub's Mac build says about one exact commit: `waiting`, `passed`, `failed` with findings, or `machine`: not the code's fault.

`look` asks GitHub, `judge` decides and touches nothing.
"""
from datetime import datetime
import http.client
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request

from ..github.wire import Away, No
from ..machines.usage import starved
from . import log as logs

WORKFLOW = '.github/workflows/mac.yml'
LABEL, JOB, STEP = 'forge-mac', 'mac', 'Build and test'   # only a failure of this step can be about the code
ARTIFACT = 'mac-result'                                   # followed by the attempt: mac-result-1
ANSWER = 60 * 60                                          # seconds a build may wait before a Mac takes it
BUILD = 100 * 60                                          # longer than the limit in the workflow
BUILDS = 2                                                # a machine's fault is tried once more, then it is the manager's
WORDS = 4000

WHY = {
    'no workflow': 'This project has no Mac build yet.',
    'not started': 'GitHub did not start the Mac build.',
    'no answer': 'No Mac has picked up the build.',
    'stuck': 'The Mac build started but never finished.',
    'wrong runner': 'The build did not run on the Mac meant for it.',
    'not run': 'GitHub finished without running the Mac build.',
    'stopped': 'The Mac build was stopped before it finished.',
    'setup': 'The Mac could not prepare or run the build.',
    'busy': 'The Mac was too busy while the tests ran, so a failed test says nothing.',
    'silent': 'The app or its tests did not start or answer in time. The Mac may be too busy.',
}
REPEAT = {'not run', 'stopped', 'setup', 'silent', 'busy'}        # the others do not get better by building again


def look(project, now, head, base, since, runner):
    """`project` is a forge.github Project. `base`: the commit the work began at. `since`: when `head` was published.
    `runner`: GitHub's number of the Mac meant for this project. Raises Away when GitHub does not answer."""
    trusted, used = file(project, base), file(project, head)
    runs = [r for r in listed(project, f'/actions/runs?head_sha={head}&event=pull_request', 'workflow_runs') if ours(project, r, head)]
    run = max(runs, key=lambda r: (r['run_number'], r['run_attempt']), default=None)
    jobs, log, artifacts = [], None, []
    if run:
        jobs = listed(project, f'/actions/runs/{run["id"]}/attempts/{run["run_attempt"]}/jobs', 'jobs')
        job = only(run, jobs)
        if job and job['status'] == 'completed' and step(job).get('conclusion') not in (None, 'success', 'skipped'):
            log = text(project, f'/actions/jobs/{job["id"]}/logs')
            artifacts = listed(project, f'/actions/runs/{run["id"]}/artifacts', 'artifacts')
    return judge(now, head, run, jobs, since=since, runner=runner, trusted=trusted, used=used, builds=sum(r['run_attempt'] for r in runs), log=log, artifacts=artifacts)


def ours(project, run, head):
    return (run['head_sha'] == head and run['path'] == WORKFLOW and run['event'] == 'pull_request'
            and all((run.get(k) or {}).get('full_name') == project.name for k in ('repository', 'head_repository')))


def judge(now, head, run, jobs, *, since, runner, trusted, used, builds=1, log=None, artifacts=()):
    """`trusted` and `used`: git's number of the workflow file at the base and at the head."""
    def answer(state, **more):
        return dict(kind='mac', head=head, state=state, url=run and run['html_url'], builds=builds, **more)

    def failed(findings, sure):
        if len(findings) > logs.FINDINGS:
            findings = [*findings[:logs.FINDINGS - 1], logs.Finding('', None, f'And {len(findings) - logs.FINDINGS + 1} more errors.')]
        shot = next((a['id'] for a in artifacts if run and a['name'] == f'{ARTIFACT}-{run["run_attempt"]}' and not a['expired']), None)
        words = '\n'.join(map(str, findings))[:WORDS - 200] + (f'\nScreenshot and test summary: {run["html_url"]}/artifacts/{shot}' if shot else '')
        return answer('failed', finding=words, findings=[dict(file=f.file, line=f.line, problem=f.problem) for f in findings], sure=sure)

    def machine(what, sure='certain', seen=()):
        again = what in REPEAT and builds < BUILDS
        why = WHY[what]
        if what == 'silent' and not again:
            why = f'The app or its tests did not start or answer, in {builds} builds. The Mac is too busy, or the app hangs or stops while it starts.'
        if what == 'busy' and not again:
            why = f'The Mac is too busy. Up to {seen_load[0]:.0f} programs wanted one of its {seen_load[1]} processors, and tests failed. This was build {builds} of the same commit.'
        return answer('machine', what=what, why=why, again=again, sure=sure, seen=[str(f) for f in seen])

    # A pull request runs its own copy of the workflow. A changed copy proves nothing.
    if not trusted:
        return machine('no workflow')
    if used != trusted:
        return failed([logs.Finding(WORKFLOW, None, 'This change edits or removes the Mac build itself, so its result cannot count. '
                                    'Restore the file as it was where this work began.')], 'certain')
    if run is None:
        return machine('not started') if now - since > ANSWER else answer('waiting')
    job, done = only(run, jobs), run['status'] == 'completed'
    if job is None:                                       # jobs appear a moment after the run does
        return machine('not run') if done or now - when(run.get('run_started_at'), since) > ANSWER else answer('waiting')
    taken = job.get('runner_id') or None
    if LABEL not in job['labels'] or taken is not None and (type(runner) is not int or taken != runner):
        return machine('wrong runner')                    # any runner can be given the label, only one was set up for this
    if job['status'] != 'completed':
        begun = when(job.get('started_at') if taken else job.get('created_at'), when(run.get('run_started_at'), since))
        return machine('stuck' if taken else 'no answer') if now - begun > (BUILD if taken else ANSWER) else answer('waiting')
    if job['conclusion'] == 'skipped':
        return machine('not run')
    if taken is None:                                     # GitHub gave up, and calls that a failure
        return machine('no answer')
    built = step(job).get('conclusion')
    if job['conclusion'] == 'success':
        if built != 'success' or done and run['conclusion'] != 'success':
            return machine('not run')
        return answer('passed') if done else answer('waiting')
    if built not in ('failure', 'timed_out', 'cancelled'):
        return machine('stopped' if job['conclusion'] == 'cancelled' else 'setup')

    seen = logs.read(log)
    seen_load = seen.load
    busy = bool(seen_load and starved(*seen_load))
    real = seen.code if busy else seen.code + seen.tests
    if real:                                              # next to a real failure, what the machine did is only noise
        return failed(real, 'certain')
    if seen.broken:
        return machine('setup')
    if busy and (seen.tests or seen.gone or seen.silent or built == 'timed_out'):
        return machine('busy', 'likely', seen.tests + seen.gone + seen.silent)
    if seen.gone:
        return failed(seen.gone, 'likely') if builds >= BUILDS else machine('silent', 'unclear', seen.gone)
    if seen.silent or built == 'timed_out':
        return machine('silent', 'likely' if builds < BUILDS else 'unclear', seen.silent)
    if built == 'cancelled' or job['conclusion'] == 'cancelled':
        return machine('stopped')
    if not seen.tail:
        return machine('setup', 'unclear')                # nobody can repair a failure without a reason
    return failed([logs.Finding('', None, 'The Mac build failed. The end of its log:\n' + seen.tail)], 'likely')


def only(run, jobs):
    """The one Mac job of this attempt. Two of them is as good as none."""
    found = [j for j in jobs if j['name'] == JOB and j['run_id'] == run['id'] and j['run_attempt'] == run['run_attempt'] and j['head_sha'] == run['head_sha']]
    return found[0] if len(found) == 1 else None


def step(job):
    return next((s for s in job.get('steps') or () if s['name'] == STEP), {})


def when(value, default):
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
    except (AttributeError, ValueError):
        return default


# ---- asking GitHub

def listed(project, path, name):
    return project.api('GET', path + ('&' if '?' in path else '?') + 'per_page=100')[name]


def file(project, commit):
    try:
        return project.api('GET', f'/contents/{WORKFLOW}?ref={commit}')['sha']
    except No as no:
        if no.status != 404:
            raise
        return None


def text(project, path):
    """A log. GitHub sends us to another address for it, and the login stays behind."""
    wire = project.wire
    try:
        try:
            answer = wire.opener.open(Request(f'{wire.address}/repos/{project.name}{path}', headers={
                'Authorization': 'Bearer ' + wire.token(), 'User-Agent': 'forge'}), timeout=wire.timeout)
        except HTTPError as error:
            there = error.headers.get('Location') if error.code == 302 else None
            error.close()
            if error.code in (404, 410):
                return None                               # GitHub threw it away
            if not there or urlsplit(there).scheme != 'https' and urlsplit(there).hostname != '127.0.0.1':
                raise Away('GitHub does not give the log.') from None
            answer = wire.opener.open(Request(there, headers={'User-Agent': 'forge'}), timeout=wire.timeout)
        with answer:
            return answer.read(32 * 1024 * 1024).decode('utf-8', 'replace')
    except (URLError, OSError, ValueError, http.client.HTTPException):
        raise Away('GitHub does not give the log.') from None
