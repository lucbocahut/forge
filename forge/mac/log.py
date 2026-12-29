"""The log of a failed build, turned into what is wrong: with the code, or only with the machine that built it."""
from dataclasses import dataclass
import re

LINE, LOG, PROBLEM, FINDINGS = 2000, 4 * 1024 * 1024, 600, 20
TAIL_LINES, TAIL = 40, 3000

STAMP = re.compile(r'^\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z ')
CONTROL = re.compile(r'\x1b\[[0-9;?]*[A-Za-z]|[\x00-\x08\x0b-\x1f\x7f]')
CHECKOUT = re.compile(r'(?<!\S)\S*/_work/[^\s/]+/[^\s/]+/')
HOME = re.compile(r'/Users/[^\s/:]+')

ERROR = re.compile(r'^(?P<file>[^:\s][^:]*\.[A-Za-z]+):(?P<line>\d+):(?:\d+:)? (?:[Ff]atal )?[Ee]rror: (?P<problem>.+)$')
SWIFT_TEST = re.compile(r'Test (?P<test>"[^"]+"|\S+\(.*?\)) recorded an issue(?: with .*?)? at (?P<file>[^:]+):(?P<line>\d+):\d+: (?P<problem>.+)$')
FAILED = re.compile(r"Test [Cc]ase '(?P<test>[^']+)' failed")
GENERAL = re.compile(r'^(?:ld|clang|xcodebuild|error): (?:error: )?(?P<problem>.+)$')
CRASH = re.compile(r"(?P<problem>.*(?:\bcrashed\b|has since exited|Terminating app due to uncaught exception|^Forge crash report: ).*)")

# A test that failed: `-[Suite test] : words`, or one that only gave its name.
TEST = re.compile(r'^-\[|^Failing test: |recorded an issue')
LOAD = re.compile(r'^Forge load: (\d{1,6}(?:\.\d+)?) of (\d{1,4})$')

# The app was asked to start, or to answer, and nothing came. A busy Mac does this. So can an app that hangs.
SILENT = re.compile(r'does not have a process ID|Failed to launch|[Tt]imed out (?:while|waiting)|failed to initialize for UI testing'
                    r'|test runner (?:hung|timed out)|exceeded execution time allowance|has timed out after', re.I)
# The app ran and then was gone. Usually it crashed.
GONE = re.compile(r'Lost connection to|is not running|unexpected exit')
ASSERTED = re.compile(r'XCT(?:Assert|Unwrap|Fail)|: failed - |Expectation failed|Asynchronous wait failed')   # a test's own words
# The machine itself.
BROKEN = re.compile(r'No space left on device|(?:Unable|Failed) to boot|CoreSimulatorService'
                    r'|Unable to find a (?:device|destination) matching|Invalid (?:device type|runtime)', re.I)

# Obvious secrets only. The build account has none of its own; a project may print one.
SECRETS = tuple(re.compile(pattern, flags) for pattern, flags in (
    (r'-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)', re.S),
    (r'\b(?:gh[a-z]_|github_pat_|sk-|xox[a-z]-|AKIA|AIza|glpat-|npm_)[A-Za-z0-9_\-]{12,}', 0),
    (r'\beyJ[\w\-]{8,}\.[\w\-]{8,}\.[\w\-]*', 0),
    (r'(?<=://)[^\s/@:]+:[^\s/@]+(?=@)', 0),
    (r'(?<=bearer )[\w.~+/\-]{8,}=*', re.I),
    (r'''(password|passwd|secret|token|api[_-]?key)(["']?\s*[=:]\s*)(?:"[^"\n]*"|'[^'\n]*'|[^\s"',;]{6,})''', re.I)))


@dataclass(frozen=True)
class Finding:
    file: str
    line: int | None
    problem: str

    def __str__(self):
        return (f'{self.file}:{self.line}: ' if self.line else f'{self.file}: ' if self.file else '') + self.problem


@dataclass(frozen=True)
class Read:
    code: tuple = ()      # wrong in the code: it does not build, or it crashed
    tests: tuple = ()     # a test that says no
    gone: tuple = ()      # the app ran and disappeared
    silent: tuple = ()    # the app or the tests did not start or answer
    broken: bool = False  # the machine says itself that it could not
    tail: str = ''
    load: tuple | None = None   # the most programs that wanted a processor, and how many processors there are


def clean(log):
    """A log without times, colors, secrets or the build account's paths."""
    text = '\n'.join(CONTROL.sub('', STAMP.sub('', line[:2 * LINE])) for line in (log or '')[-LOG:].splitlines())
    for pattern in SECRETS:
        text = pattern.sub(lambda m: (m[1] + m[2] if m.re.groups else '') + '[removed]', text)
    return '\n'.join(HOME.sub('~', CHECKOUT.sub('', line[:LINE])) for line in text.split('\n'))


def read(log):
    text = clean(log)
    lines = [line.strip() for line in text.split('\n')]
    # After the first of GitHub's own marks the build is over. There the workflow says what the Mac saw meanwhile.
    end = next((i for i, line in enumerate(lines) if line.startswith('##[error]')), len(lines))
    found, general, failed, load = {}, {}, {}, None

    def add(to, file, line, problem):
        one = Finding(file[:300], int(line[:9]) if line else None, problem.strip()[:PROBLEM])
        to.setdefault(one, one)

    for i, line in enumerate(lines):
        if i > end:
            if line.startswith('Forge crash report: '):
                add(found, '', None, line)
            elif match := LOAD.match(line):
                load = max(load or (0, 0), (float(match[1]), int(match[2])))
        elif match := SWIFT_TEST.search(line):
            add(found, match['file'], match['line'], match['test'] + ' recorded an issue: ' + match['problem'])
        elif match := ERROR.match(line):
            add(found, match['file'], match['line'], match['problem'])
        elif match := FAILED.search(line):
            failed.setdefault(match['test'])
        elif match := CRASH.match(line):
            add(found, '', None, match['problem'])
        elif SILENT.search(line) and not line.startswith('t ='):
            add(found, '', None, line.removeprefix('##[error]'))
        elif match := GENERAL.match(line):
            add(general, '', None, match['problem'])
    said = ' '.join(one.problem for one in found.values())        # XCTest names the test in its error line too
    for test in failed:
        if test not in said:
            add(found, '', None, 'Failing test: ' + test)
    code, tests, gone, silent = [], [], [], []
    for one in found.values():
        says = one.problem
        kind = code if CRASH.match(says) else tests if ASSERTED.search(says) else gone if GONE.search(says) else silent if SILENT.search(says) else tests if TEST.search(says) else code
        kind.append(one)
    broken = bool(BROKEN.search(text))
    if not (code or tests or gone or silent or broken):
        code = list(general.values())
    tail = '\n'.join([line for line in text.split('\n')[:end] if line.strip()][-TAIL_LINES:])[-TAIL:]
    return Read(tuple(code), tuple(tests), tuple(gone), tuple(silent), broken, tail, load)
