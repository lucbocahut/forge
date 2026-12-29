"""The `mac` check: what GitHub's Mac build says about one exact commit.

Pure: the engine fetches GitHub's data and passes it in. No network, store or clock.

    run = newest(work, runs, workflow_id=...)  # GET /repos/{repo}/actions/runs?head_sha=...
    reading = read(work, run, ...)  # with the jobs, suite, log and artifacts of that run

The Mac builds the head commit itself, so the head must already contain the base.
A Reading always has a check. Its problem is set when Forge, the Mac or GitHub is
at fault: the check then stays `pending`, and nothing goes back to the builder.
"""
from dataclasses import dataclass
from datetime import datetime
import re

from .types import Check, Finding, ProblemNext

WORKFLOW = '.github/workflows/mac.yml'
LABEL = 'forge-mac'          # The runner asked for. A GitHub-hosted Mac does not have it.
JOB = 'mac'
STEP = 'Build and test'      # The only step whose failure is about the code.
ARTIFACT = 'mac-result'      # Followed by the attempt: mac-result-1.
GITHUB_ACTIONS_APP = 15368

ANSWER_SECONDS = 60 * 60     # How long a build may wait before a Mac takes it.
BUILD_SECONDS = 100 * 60     # Longer than the job's own limit in the workflow.

MAX_FINDINGS = 20
MAX_PROBLEM = 600
MAX_LINE = 2000
MAX_LOG = 4 * 1024 * 1024
TAIL_LINES = 40
MAX_TAIL = 3000


@dataclass(frozen=True)
class Reading:
    check: Check
    problem: ProblemNext | None = None


PROBLEMS = {
    'mac-workflow-missing': 'This project has no Mac build set up yet.',
    'mac-not-started': 'GitHub did not start the Mac build.',
    'mac-no-answer': 'No Mac has picked up the build.',
    'mac-stuck': 'The Mac build started but never finished.',
    'mac-wrong-runner': 'The build did not run on the Mac meant for it.',
    'mac-not-run': 'GitHub finished without running the Mac build.',
    'mac-cancelled': 'The Mac build was stopped before it finished.',
    'mac-setup': 'The Mac could not prepare or run the build.',
}


# Which run counts

def source(run):
    """GitHub's order for runs of one workflow. A rerun raises only the attempt."""
    value = (run.get('id'), run.get('run_number'), run.get('run_attempt'))
    if not all(type(part) is int and part > 0 for part in value):
        return None
    return value


def belongs(work, run, *, workflow_id, workflow=WORKFLOW):
    """Whether a run is this repository's Mac workflow, for this Work's exact head."""
    return bool(
        work.head_oid and source(run)
        and run.get('head_sha') == work.head_oid
        and run.get('path') == workflow
        and type(workflow_id) is int and run.get('workflow_id') == workflow_id
        and run.get('event') == 'pull_request'
        and (run.get('repository') or {}).get('id') == work.repository_id
        and (run.get('head_repository') or {}).get('id') == work.repository_id)


def same_pull(work, run):
    """Whether GitHub names this Work's pull request, and no other, for this run. Two can share a head commit.

    The base it names can be older than the branch is now, so it is not compared: the Mac builds the
    head itself, and the engine asks for a build only when the head holds the base.
    """
    pulls = run.get('pull_requests')
    if not work.pull_number or not isinstance(pulls, list) or len(pulls) != 1:
        return False
    head = pulls[0].get('head') or {}
    return (pulls[0].get('number'), head.get('sha'), (head.get('repo') or {}).get('id')) == (work.pull_number, work.head_oid, work.repository_id)


def newest(work, runs, *, workflow_id, workflow=WORKFLOW):
    return max((run for run in runs
                if belongs(work, run, workflow_id=workflow_id, workflow=workflow)),
               key=source, default=None)


# The verdict

def read(work, run, *, now, published_at, workflow_id, runner_id, workflow_blob,
         trusted_blob, suite=None, jobs=(), log=None, artifacts=(), workflow=WORKFLOW, label=LABEL,
         answer_seconds=ANSWER_SECONDS, build_seconds=BUILD_SECONDS):
    """Decide the check from the newest run of the Work's head commit.

    published_at    when Forge published the head, in Unix seconds
    workflow_id     GitHub's id for the workflow, kept since the repository was connected
    runner_id       GitHub's id for the runner that setup made for this repository, from the
                    settings. Without it nothing passes
    workflow_blob   git's id for the workflow file at the head commit, or None
    trusted_blob    the same file at the base commit, or None
    suite           GET /check-suites/{run.check_suite_id}: which app made the run.
                    Needed whenever there is a run
    jobs            GET /actions/runs/{id}/attempts/{attempt}/jobs
    log             text of the failed job's log, needed only after a failure
    artifacts       GET /actions/runs/{id}/artifacts
    """
    if run is not None and not belongs(
            work, run, workflow_id=workflow_id, workflow=workflow):
        run = None

    def reading(verdict, findings=(), problem=None):
        check = Check(
            work_id=work.id, name='mac', commit_oid=work.head_oid, base_oid=work.base_oid,
            scope_hash=work.scope_hash, verdict=verdict, at=now, findings=tuple(findings),
            url=run.get('html_url') if run else None, source=source(run) if run else ())
        return Reading(check, ProblemNext(problem, PROBLEMS[problem]) if problem else None)

    # A pull request runs its own copy of the workflow. A changed copy proves nothing.
    if not trusted_blob:
        return reading('pending', problem='mac-workflow-missing')
    if workflow_blob != trusted_blob:
        return reading('changes', [Finding(workflow, None, (
            'This change edits or removes the Mac build itself, so its result cannot count. '
            'Restore the file to the version on the base branch.'))])

    if run is None:
        late = now - published_at > answer_seconds
        return reading('pending', problem='mac-not-started' if late else None)

    if not _from_actions(run, suite or {}):
        return reading('pending', problem='mac-not-run')

    job = _job(run, jobs)
    done = run.get('status') == 'completed'
    if job is None:
        # Jobs appear a moment after the run does.
        late = now - _seconds(run.get('run_started_at'), published_at) > answer_seconds
        return reading('pending', problem='mac-not-run' if done or late else None)
    # The label can be given to any runner. Only the one that setup made counts.
    taken = job.get('runner_id') or None
    if label not in (job.get('labels') or ()) or (
            taken is not None and (type(runner_id) is not int or taken != runner_id)):
        return reading('pending', problem='mac-wrong-runner')

    if job.get('status') != 'completed':
        if taken:
            started, limit, late = job.get('started_at'), build_seconds, 'mac-stuck'
        else:
            started, limit, late = job.get('created_at'), answer_seconds, 'mac-no-answer'
        waited = now - _seconds(started, _seconds(run.get('run_started_at'), published_at))
        return reading('pending', problem=late if waited > limit else None)

    result = job.get('conclusion')
    if result == 'skipped':
        return reading('pending', problem='mac-not-run')
    if not taken:
        # GitHub gives up on a job nobody took, and calls that a failure or a cancellation.
        return reading('pending', problem='mac-no-answer')
    step = next((item for item in job.get('steps') or () if item.get('name') == STEP), {})
    if result == 'success' and step.get('conclusion') == 'success':
        if not done:
            return reading('pending')
        if run.get('conclusion') != 'success':
            return reading('pending', problem='mac-not-run')
        return reading('pass')
    if result == 'success':
        return reading('pending', problem='mac-not-run')
    if step.get('conclusion') in ('failure', 'timed_out'):
        text = clean(log)
        found = findings(text)
        if not found and MACHINE.search(text):
            return reading('pending', problem='mac-setup')
        return reading('changes', found + _evidence(work, run, text, artifacts))
    return reading('pending', problem='mac-cancelled' if result == 'cancelled' else 'mac-setup')


def _from_actions(run, suite):
    return ((suite.get('app') or {}).get('id') == GITHUB_ACTIONS_APP
            and suite.get('id') == run.get('check_suite_id')
            and suite.get('head_sha') == run.get('head_sha'))


def _job(run, jobs):
    """The one Mac job of this attempt. Two of them is as good as none."""
    found = [job for job in jobs
             if job.get('name') == JOB and job.get('run_id') == run['id']
             and job.get('run_attempt') == run['run_attempt']
             and job.get('head_sha') == run['head_sha']]
    return found[0] if len(found) == 1 else None


def _seconds(value, default):
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
    except (AttributeError, ValueError):
        return default


# What the builder gets back

STAMP = re.compile(r'^\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z ')
CONTROL = re.compile(r'\x1b\[[0-9;?]*[A-Za-z]|[\x00-\x08\x0b-\x1f\x7f]')
CHECKOUT = re.compile(r'(?<!\S)\S*/_work/[^\s/]+/[^\s/]+/')
HOME = re.compile(r'/Users/[^\s/:]+')

COMPILE = re.compile(r'^(?P<file>[^:\s][^:]*\.[A-Za-z]+):(?P<line>\d+):(?:\d+:)? '
                     r'(?:fatal )?error: (?P<problem>.+)$')
XCTEST = re.compile(r"Test [Cc]ase '(?P<test>[^']+)' failed")
SWIFT_TEST = re.compile(r'Test (?P<test>"[^"]+"|\S+\(.*?\)) recorded an issue(?: with .*?)? at '
                        r'(?P<file>[^:]+):(?P<line>\d+):\d+: (?P<problem>.+)$')
GENERAL = re.compile(r'^(?:ld|clang|xcodebuild|error): (?:error: )?(?P<problem>.+)$')

# The Mac's own trouble. Used only when the log has no error in the code or a test.
MACHINE = re.compile(
    r'No space left on device|Unable to boot|Failed to boot|CoreSimulatorService'
    r'|Unable to find a (?:device|destination) matching|Invalid (?:device type|runtime)'
    r'|Timed out waiting for the simulator', re.I)

# Obvious secrets only. The Mac account has none of its own; a project may print one.
SECRETS = tuple(re.compile(pattern, flags) for pattern, flags in (
    (r'-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)', re.S),
    (r'\b(?:gh[a-z]_|github_pat_|sk-|xox[a-z]-|AKIA|AIza|glpat-|npm_)[A-Za-z0-9_\-]{12,}', 0),
    (r'\beyJ[\w\-]{8,}\.[\w\-]{8,}\.[\w\-]*', 0),
    (r'(?<=://)[^\s/@:]+:[^\s/@]+(?=@)', 0),
    (r'(?<=bearer )[\w.~+/\-]{8,}=*', re.I),
    (r'''(password|passwd|secret|token|api[_-]?key)'''
     r'''(["']?\s*[=:]\s*)(?:"[^"\n]*"|'[^'\n]*'|[^\s"',;]{6,})''', re.I),
))


def clean(log):
    """A log without timestamps, colors, secrets or the Mac account's paths."""
    lines = (log or '')[-MAX_LOG:].splitlines()
    text = '\n'.join(CONTROL.sub('', STAMP.sub('', line[:2 * MAX_LINE])) for line in lines)
    for pattern in SECRETS:
        text = pattern.sub(lambda m: (m[1] + m[2] if m.re.groups else '') + '[removed]', text)
    return '\n'.join(HOME.sub('~', CHECKOUT.sub('', line[:MAX_LINE]))
                     for line in text.split('\n'))


def findings(text):
    """Compile errors and failing tests, each once, in the order the log gives them."""
    found, tests, general = {}, {}, {}
    for line in text.split('\n'):
        line = line.strip()
        if match := SWIFT_TEST.search(line):
            _add(found, match['file'], match['line'], match['test'] + ': ' + match['problem'])
        elif match := COMPILE.match(line):
            _add(found, match['file'], match['line'], match['problem'])
        elif match := XCTEST.search(line):
            tests.setdefault(match['test'], None)
        elif match := GENERAL.match(line):
            _add(general, '', None, match['problem'])
    # XCTest names the test in its error line too: `-[Suite test] : reason`.
    said = ' '.join(finding.problem for finding in found.values())
    for test in tests:
        if test not in said:
            _add(found, '', None, 'Failing test: ' + test)
    if not found and not MACHINE.search(text):
        found = general
    kept = list(found.values())
    if len(kept) > MAX_FINDINGS:
        more = len(kept) - MAX_FINDINGS + 1
        kept = kept[:MAX_FINDINGS - 1] + [Finding('', None, f'And {more} more errors.')]
    return kept


def _add(found, file, line, problem):
    finding = Finding(file[:300], int(line[:9]) if line else None, problem[:MAX_PROBLEM])
    found.setdefault(finding, finding)


def _evidence(work, run, text, artifacts):
    """The end of the log, and where the screenshot is."""
    lines = text.split('\n')
    # What follows the first error marker is GitHub cleaning up.
    end = next((i for i, line in enumerate(lines) if line.startswith('##[error]')), len(lines))
    tail = '\n'.join(line for line in lines[:end] if line.strip()).split('\n')[-TAIL_LINES:]
    tail = '\n'.join(tail)[-MAX_TAIL:]
    result = [Finding('', None, 'The Mac build failed. ' + (
        'The end of its log:\n' + tail if tail else 'Its log could not be read.'))]
    name = f"{ARTIFACT}-{run['run_attempt']}"
    for item in artifacts:
        if (item.get('name') == name and not item.get('expired') and type(item.get('id')) is int
                and (item.get('workflow_run') or {}).get('id') == run['id']):
            result.append(Finding('', None, (
                'Screenshot and test summary: '
                f"https://github.com/{work.repository}/actions/runs/{run['id']}"
                f"/artifacts/{item['id']}")))
            break
    return result
