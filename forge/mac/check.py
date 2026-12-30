"""What GitHub's Mac build says about one exact commit: `waiting`, `passed`, `failed` with findings, or `machine`: not the code's fault.

`look` asks GitHub, `judge` decides and touches nothing.
"""
from datetime import datetime
import http.client
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request

from ..github.wire import Away, No
from ..github.writing import MAC as WORKFLOW, place
from . import log as logs

LABEL, JOB, STEP = 'forge-mac', 'mac', 'Build and test'   # only a failure of this step can be about the code
ASK = 'Ask Forge'                                         # the step that can end a build before it begins, see driver/ask.py
LOOK = 'Let Forge look'                                   # the step in which the iPhone tester uses the app, see phones.py
LOCK, OTHERS = 'Set up runner', 'Wait for others'         # before the work begins: GitHub's name for the Mac's own first script, and the step that waits for other accounts
ARTIFACT = 'mac-result'                                   # followed by the attempt: mac-result-1
ANSWER = 60 * 60                                          # seconds a build may wait before a Mac takes it
BUILD = 100 * 60                                          # longer than the limit in the workflow
BUILDS = 2                                                # a machine's fault is tried once more, then it is the manager's
RUNS = 12                                                 # with those that ended before they began: more is not usual, so somebody has to look
WORDS, PLACE = 4000, 700

WHY = {
    'no workflow': 'This project has no Mac build yet.',
    'not started': 'GitHub did not start the Mac build.',
    'no answer': 'No Mac has picked up the build.',
    'stuck': 'The Mac build started but never finished.',
    'wrong runner': 'The build did not run on the Mac meant for it.',
    'not needed': 'Forge did not need this commit when the Mac had time for it, so it was not built.',
    'not run': 'GitHub finished without running the Mac build.',
    'stopped': 'The Mac build was stopped before it finished.',
    'setup': 'The Mac could not prepare or run the build.',
    'waited': 'Something did not start, answer or appear in time. The Mac may be too busy, or the app hangs.',
}
REPEAT = {'not run', 'stopped', 'setup', 'waited'}        # the others do not get better by building again


def look(project, now, head, base, since, runner):
    """`project` is a forge.github Project. `base`: the commit the work began at. `since`: when `head` was published.
    `runner`: GitHub's number of the Mac meant for this project. Raises Away when GitHub does not answer.
    After it was asked to be built again, only a newer build is an answer: GitHub shows the old one a while longer."""
    trusted, used = file(project, base), file(project, head)
    runs, again = project.builds(head), project.asked_again(head)
    if again:
        since = again[1]
    run = max((r for r in runs if not again or place(r) > again[0]), key=place, default=None)
    jobs, log, before, artifacts = [], None, None, []
    if run:
        jobs = asked(project, run, run['run_attempt'])
        job = only(run, jobs)
        if job and job['status'] == 'completed' and step(job).get('conclusion') not in (None, 'success', 'skipped'):
            log = text(project, f'/actions/jobs/{job["id"]}/logs')
            artifacts = listed(project, f'/actions/runs/{run["id"]}/artifacts', 'artifacts')
            before = earlier(project, runs, run)
    tries = sum(r['run_attempt'] for r in runs)
    left_out = sum(not_needed(only(r, jobs if r is run else past(project, r, r['run_attempt'])))
                   for r in runs if r['conclusion'] == 'success')
    answer = judge(now, head, run, jobs, since=since, runner=runner, trusted=trusted, used=used, builds=tries - left_out, runs=tries, log=log, before=before, artifacts=artifacts)
    if run and answer['state'] != 'waiting':
        project.saw_build(head, place(run))
    return answer


def judge(now, head, run, jobs, *, since, runner, trusted, used, builds=1, runs=None, log=None, before=None, artifacts=()):
    """`trusted` and `used`: git's number of the workflow file at the base and at the head. `before`: the log of the build of this commit before this one.
    `builds`: how often it was built. `runs`: with those that Forge did not need."""
    def answer(state, **more):
        return dict(kind='mac', head=head, state=state, url=run and run['html_url'], builds=builds, runs=runs or builds, **more)

    def failed(findings, sure):
        if len(findings) > logs.FINDINGS:
            findings = [*findings[:logs.FINDINGS - 1], logs.Finding('', None, f'And {len(findings) - logs.FINDINGS + 1} more errors.')]
        shot = next((a['id'] for a in artifacts if run and a['name'] == f'{ARTIFACT}-{run["run_attempt"]}' and not a['expired']), None)
        first, *more = map(str, findings)                         # a reader may see only the beginning
        words = '\n'.join([first, *([seen.where] if seen and seen.where else []), *more])[:WORDS - 200] + (f'\nScreenshot and test summary: {run["html_url"]}/artifacts/{shot}' if shot else '')
        return answer('failed', finding=words, findings=[dict(file=f.file, line=f.line, problem=f.problem) for f in findings], sure=sure)

    def machine(what, sure='certain', found=()):
        again = what in REPEAT and builds < BUILDS
        why = WHY[what]
        if what == 'waited' and not again:
            why = (f'The Mac is too busy: others used {seen.others[0]:.0f} of its {seen.others[1]} processors, and something did not start, answer or appear in time.'
                   if seen.busy() else 'Somebody else had a simulator open on the Mac, and something did not start, answer or appear in time.' if seen.beside else 'Each build of this commit stopped at something else that did not start, answer or appear in time.') + f' This was build {builds}.' + (f' Last seen: {str(found[0])[:PLACE]}' if found else '')
        return answer('machine', what=what, why=why, again=again, sure=sure, seen=[str(f) for f in found])

    seen = None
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
    looking = step(job, LOOK).get('status') in ('in_progress', 'completed') and step(job, LOOK).get('conclusion') != 'skipped'
    if looking and step(job).get('conclusion') == 'success':          # what is built and tested stays so, however the look ends
        return answer('passed', looking=job['status'] != 'completed', stepped=True)
    if job['status'] != 'completed':
        begun = when(job.get('started_at') if taken else job.get('created_at'), when(run.get('run_started_at'), since))
        return machine('stuck' if taken else 'no answer') if now - begun > (BUILD if taken else ANSWER) else answer('waiting')
    if job['conclusion'] == 'skipped':
        return machine('not run')
    if taken is None:                                     # GitHub gave up, and calls that a failure
        return machine('no answer')
    built = step(job).get('conclusion')
    if not_needed(job):                                   # no answer about the code. Whoever needs one now has it built
        return answer('machine', what='not needed', why=WHY['not needed'], again=(runs or builds) < RUNS, sure='certain', seen=[]) if done else answer('waiting')
    if job['conclusion'] == 'success':
        if built != 'success' or done and run['conclusion'] != 'success':
            return machine('not run')
        return answer('passed') if done else answer('waiting')
    if built not in ('failure', 'timed_out', 'cancelled'):
        return machine('stopped' if job['conclusion'] == 'cancelled' else 'setup')

    seen = logs.read(log)
    if seen.code:                                         # whatever the Mac did, this is wrong. What only waited is left out
        return failed(seen.code, 'certain')
    if seen.broken:
        return machine('setup')
    waited = seen.waited or ((logs.Finding('', None, 'The build took too long and was stopped.'),) if built == 'timed_out' else ())
    if waited:
        known = {f.same() for f in logs.read(before).waited} if before else set()
        again = [f for f in waited if f.same() in known]
        if builds >= BUILDS and again and not seen.busy() and not seen.beside:     # twice the same, and nobody else was in the way
            return failed(again, 'likely')
        return machine('waited', 'likely' if builds < BUILDS else 'unclear', waited)
    if built == 'cancelled' or job['conclusion'] == 'cancelled':
        return machine('stopped')
    if not seen.tail:
        return machine('setup', 'unclear')                # nobody can repair a failure without a reason
    *before, last = seen.tail.split('\n')
    return failed([logs.Finding('', None, 'The Mac build failed. The last line before it stopped: ' + last.strip()),
                   *([logs.Finding('', None, 'The lines before that:\n' + '\n'.join(before))] if before else [])], 'likely')


def not_needed(job):
    """Forge said so before anything was built. The workflow is the trusted one, so nothing else leaves the build out and ends well."""
    return bool(job) and job['conclusion'] == 'success' and step(job).get('conclusion') == 'skipped' and step(job, ASK).get('conclusion') == 'success'


def earlier(project, runs, run):
    """The log of the build of this commit before this one that got as far as failing, or None. One that was stopped or never began says nothing."""
    before = [(r, n) for r in runs for n in range(1, r['run_attempt'] + 1) if (r['run_number'], n) < place(run)]
    for r, n in sorted(before, key=lambda x: (x[0]['run_number'], x[1]), reverse=True)[:5]:
        job = only({**r, 'run_attempt': n}, past(project, r, n))
        if job and step(job).get('conclusion') in ('failure', 'timed_out'):
            return text(project, f'/actions/jobs/{job["id"]}/logs')
    return None


def only(run, jobs, name=JOB):
    """The one Mac job of this attempt. Two of them is as good as none."""
    found = [j for j in jobs if j['name'] == name and j['run_id'] == run['id'] and j['run_attempt'] == run['run_attempt'] and j['head_sha'] == run['head_sha']]
    return found[0] if len(found) == 1 else None


def step(job, name=STEP):
    return next((s for s in job.get('steps') or () if s['name'] == name), {})


def when(value, default):
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
    except (AttributeError, ValueError):
        return default


# ---- asking GitHub

def listed(project, path, name):
    return project.api('GET', path + ('&' if '?' in path else '?') + 'per_page=100')[name]


def asked(project, run, attempt):
    """The jobs of one attempt as they are now. What they say is written down, see built.py."""
    jobs, built = listed(project, f'/actions/runs/{run["id"]}/attempts/{attempt}/jobs', 'jobs'), getattr(project, 'built', None)
    if built:
        built.saw(run, attempt, jobs)
    return jobs


def past(project, run, attempt):
    """Those of an attempt that is over are not asked for twice."""
    built = getattr(project, 'built', None)
    return built and built.jobs(run['id'], attempt) or asked(project, run, attempt)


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
