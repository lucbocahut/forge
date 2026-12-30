"""The log of a failed build, turned into what is wrong: with the code, or only with the machine that built it."""
from dataclasses import dataclass
import re

LINE, LOG, PROBLEM, FINDINGS = 2000, 4 * 1024 * 1024, 600, 20
TAIL_LINES, TAIL = 40, 3000

STAMP = re.compile(r'^\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z ')
CONTROL = re.compile(r'\x1b\[[0-9;?]*[A-Za-z]|[\x00-\x08\x0b-\x1f\x7f]')
CHECKOUT = re.compile(r'(?<!\S)(["\'(]?)\S*/_work/[^\s/]+/[^\s/]+/')
HOME = re.compile(r'/Users/[^\s/:]+')

ERROR = re.compile(r'^(?P<file>[^:\s][^:]*\.[A-Za-z]+):(?P<line>\d+):(?:\d+:)? (?:[Ff]atal )?[Ee]rror: (?P<problem>.+)$')
SWIFT_TEST = re.compile(r'Test (?P<test>"[^"]+"|\S+\(.*?\)) recorded an issue(?: with .*?)? at (?P<file>[^:]+):(?P<line>\d+):\d+: (?P<problem>.+)$')
FAILED = re.compile(r"Test [Cc]ase '(?P<test>[^']+)' failed")
XCODE = re.compile(r'^\S.{0,400}?\.xcodeproj: [^:]{1,200}: (?=ld: |clang: )')      # stands before what the linker says
GENERAL = re.compile(r'^(?:ld|clang|xcodebuild|error): (?!warning: )(?:error: )?(?P<problem>.+)$')
COMMAND = re.compile(r'^the following command failed with exit code (\d+)')          # with 0 it did not fail: Xcode says that about warnings too
CRASH = re.compile(r"(?P<problem>.*(?:\bcrashed\b|has since exited|Terminating app due to uncaught exception|^Forge crash report: ).*)")

# A link error: what is missing, and the warning that says why, often once for every file in a library.
MISSING, SYMBOL, LINKED = re.compile(r'^Undefined symbols for architecture (\w{1,20}):$'), re.compile(r'^"(.+)", referenced from:$'), re.compile(r'^symbol\(s\) not found|^linker command failed')
WHY_NOT = re.compile(r"^(?:ld: warning: (?=ignoring |building for )|note: (?=.*missing architecture\(s\)))(?P<why>.+)$")
SYMBOLS, NAME = 5, 80

# Lines that only wait or repeat. The words of a project's own scripts must not drown in them.
BOOT = re.compile(r'^\[\d{4}-\d\d-\d\d [\d:]+ [+-]\d{4}\] Status=\d+, isTerminal=')       # simctl bootstatus: this line, and the indented ones below it
NOISE = re.compile(r'^(?:Monitoring boot status for |Detected file type from extension: |Note: No display specified\. |Wrote screenshot to: |Writing result bundle at path:|\S+\.xcresult$'
                   r'|\d{4}-\d\d-\d\d [\d:.]+ xcodebuild\[[\d:]+\] \[MT\] IDE\w+: |Testing started$|(?:Compiling|Checking|Downloading|Downloaded|Adding|Fresh) \S+ v\d|Updating crates\.io |Downloading crates |Finished `|Running .+ \(target/|Doc-tests \S+$|running \d+ tests?$'
                   r'|test \S+ \.\.\. ok$|test result: ok\. )')

# What was being done. Xcode's own words, and for a script that shows its commands the last of them.
ACTION, TARGET = re.compile(r'^\*\* ([A-Z][A-Z -]{2,30}) FAILED \*\*$'), re.compile(r"\(in target '([\w .+-]{1,60})' from project '")
SCHEME, SETUP = re.compile(r'\bxcodebuild\b.* -scheme (?:"([\w .+-]{1,60})"|([\w.+-]{1,60}))'), re.compile(r'/(\w{1,40})-(?:iphone|watch|appletv|xr)(?:simulator|os)/')
SHOWN = re.compile(r'^\++ ([\w./"$].*)$')
ACTIONS = {'TEST BUILD': 'build-for-testing', 'TEST EXECUTE': 'test-without-building'}
# Tests that ended. Quiet Xcode only says how long they took, not that they passed.
ENDED, GREEN = re.compile(r'IDETestOperationsObserverDebug: ([\d.]+) elapsed -- Testing started completed'), re.compile(r"^\*\* TEST (?:EXECUTE )?SUCCEEDED \*\*$|^Test Suite 'All tests' passed ")
CARGO = re.compile(r'^test result: (ok|FAILED)\. (\d{1,6}) passed')

# What the workflow measured: how many processors other accounts used, on average over their busiest minute.
BESIDE = 'Forge beside: a simulator'          # another account had one open during the build
OTHERS = re.compile(r'^Forge others: (\d{1,4}(?:\.\d+)?) of ([1-9]\d{0,3})$')

# Somebody waited, and nothing came. A busy Mac does this. So does an app that hangs, crashed or lacks a button.
WAITED = re.compile(r'does not have a process ID|Failed to launch|timed out (?:while|waiting)|failed to initialize for UI testing'
                    r'|test runner (?:hung|timed out)|exceeded execution time allowance|has timed out after'
                    r'|Asynchronous wait failed|No matches found for|Lost connection to|is not running|unexpected exit', re.I)
COMPARED = re.compile(r'XCT(?:Assert|Unwrap)|Expectation failed')     # a test that looked and saw something else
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

    def same(self):
        """What stays equal when the same thing happens again: no times, sizes or process numbers."""
        return self.file, self.line, re.sub(r'\d+(?:\.\d+)?', '#', self.problem)

    def __str__(self):
        return (f'{self.file}:{self.line}: ' if self.line else f'{self.file}: ' if self.file else '') + self.problem


@dataclass(frozen=True)
class Read:
    code: tuple = ()      # it does not build, it crashed, or a test saw something wrong
    waited: tuple = ()    # something did not start, answer or appear in time
    broken: bool = False  # the machine says itself that it could not
    tail: str = ''
    others: tuple | None = None   # processors used by other accounts, and how many there are
    where: str = ''       # what was being done when it failed, and which tests had ended before, as far as the log shows it

    beside: bool = False  # another account had a simulator open meanwhile

    def busy(self):
        """Others took more than half of the Mac for a minute."""
        return bool(self.others and self.others[0] > self.others[1] / 2)


def clean(log):
    """A log without times, colors, secrets or the build account's paths."""
    text = '\n'.join(CONTROL.sub('', STAMP.sub('', line[:2 * LINE])) for line in (log or '')[-LOG:].splitlines())
    for pattern in SECRETS:
        text = pattern.sub(lambda m: (m[1] + m[2] if m.re.groups else '') + '[removed]', text)
    return '\n'.join(HOME.sub('~', CHECKOUT.sub(r'\1', line[:LINE])) for line in text.split('\n'))


def words(lines):
    """The lines without those that only wait. One that comes back stands where it was last, with a count."""
    kept, waits = {}, False
    for line in lines:
        bare = line.strip()
        if BOOT.match(bare):
            waits = True
        elif not (waits and line[:1] in ' \t'):
            waits = False
            if bare and not NOISE.match(bare):
                kept[line] = kept.pop(line, 0) + 1
    return [line + (f'   ({n} times)' if n > 1 else '') for line, n in kept.items()]


def unlinked(lines):
    """A link error as one or two problems: why, then what is missing."""
    names, why, missing = {}, {}, None
    for line in lines:
        if match := MISSING.match(line):
            missing = match[1]
        elif missing and (match := SYMBOL.match(line)):
            names.setdefault(match[1])
        elif match := WHY_NOT.match(line):
            same = re.sub(r"(\.a)\([^()']*\)", r'\1', match['why']).split(' (in target ')[0]          # one library, whichever of its files
            why[same] = why.get(same, 0) + 1
    if not missing:
        return []
    most = sorted(why.items(), key=lambda x: -x[1])[:1]
    short = [n if len(n) <= NAME else n[:NAME] + '...' for n in list(names)[:SYMBOLS]]
    more = f' and {len(names) - SYMBOLS} more' if len(names) > SYMBOLS else ''
    return [text + (f'   ({n} times)' if n > 1 else '') for text, n in most] + [f'{len(names)} undefined symbols for architecture {missing}: ' + ', '.join(short) + more]


def doing(lines, failing):
    """Only what the log shows. `failing`: whether it names a failed test."""
    begun, action, tests, shown, cargo = 0, '', '', '', [0, True]
    for i, line in enumerate(lines):
        if match := ENDED.search(line) or GREEN.match(line):
            begun = i + 1
            tests = 'the tests in Xcode had passed' if GREEN.match(line) else f'the tests in Xcode had run for {float(match[1][:9].rstrip(".") or 0):.0f} s, and the log names no failed one'
        elif match := ACTION.match(line):
            action = ACTIONS.get(match[1], match[1].lower())
        elif match := SHOWN.match(line):
            shown = match[1][:160]
        elif match := CARGO.match(line):
            cargo = [cargo[0] + int(match[2]), cargo[1] and match[1] == 'ok']
    last = '\n'.join(lines[begun:])
    what = []
    if action:
        find = lambda pattern: next((next(filter(None, m.groups())) for m in reversed(list(pattern.finditer(last)))), None)
        what = [f'xcodebuild {action}', *(f'{name} {x}' for name, x in (('scheme', find(SCHEME)), ('target', find(TARGET)), ('configuration', find(SETUP))) if x)]
    before = [tests] if tests and not failing and action != 'test' else []
    if cargo[0] and cargo[1]:
        before.append(f'{cargo[0]} tests in Rust had passed')
    return ' '.join(x for x in ('What failed: ' + ', '.join(what) + '.' if what else f'The last command the log seems to show: {shown}' if shown else '', 'Before that ' + '; '.join(before) + '.' if before else '') if x)


def read(log):
    text = clean(log)
    whole = text.split('\n')
    lines = [XCODE.sub('', line.strip()) for line in whole]
    # After the first of GitHub's own marks the build is over. There the workflow says what the Mac saw meanwhile.
    end = next((i for i, line in enumerate(lines) if line.startswith('##[error]')), len(lines))
    # Before it, only the failed step itself: what came earlier, such as the title of a commit, is no result.
    # Without a mark nobody knows which step failed, so then everything counts.
    start = max((i for i, line in enumerate(lines[:end]) if line.startswith('##[group]Run ')), default=-1) + 1 if end < len(lines) else 0
    found, general, failed, others, beside = {}, {}, {}, None, False

    def add(to, file, line, problem):
        one = Finding(file[:300], int(line[:9]) if line else None, problem.strip()[:PROBLEM])
        to.setdefault(one, one)

    links = unlinked(lines[start:end])
    for problem in links:
        add(found, '', None, problem)
    for i, line in enumerate(lines[start:], start):
        if i > end:
            if line.startswith('Forge crash report: '):
                add(found, '', None, line)
            elif line == BESIDE:
                beside = True
            elif match := OTHERS.match(line):
                others = max(others or (0, 0), (float(match[1]), int(match[2])))
        elif match := SWIFT_TEST.search(line):
            add(found, match['file'], match['line'], match['test'] + ' recorded an issue: ' + match['problem'])
        elif match := ERROR.match(line):
            add(found, match['file'], match['line'], match['problem'])
        elif match := FAILED.search(line):
            failed.setdefault(match['test'])
        elif match := CRASH.match(line):
            add(found, '', None, match['problem'])
        elif WAITED.search(line) and not line.startswith('t ='):
            add(found, '', None, line.removeprefix('##[error]'))
        elif match := GENERAL.match(line):
            problem, command = match['problem'], COMMAND.match(match['problem'])
            if command and int(command[1][:9]):
                problem = f'the command failed with exit code {command[1][:9]}: {lines[i + 1] if i + 1 < end else ""}'
            if not (command and not int(command[1][:9]) or LINKED.match(problem) and links):
                add(general, '', None, problem)
    said = ' '.join(one.problem for one in found.values())        # XCTest names the test in its error line too
    for test in failed:
        if test not in said:
            add(found, '', None, 'Failing test: ' + test)
    code, waited = [], []
    for one in found.values():
        code_says = CRASH.match(one.problem) or COMPARED.search(one.problem) or not WAITED.search(one.problem)
        (code if code_says else waited).append(one)
    broken = bool(BROKEN.search('\n'.join(lines[start:end])))
    if not (code or waited or broken):
        code = list(general.values())
    # The mark that closes GitHub's own opening lines, which show the script and its settings.
    opened = next((i + 1 for i in range(start, end) if start and lines[i] == '##[endgroup]'), start)
    tail = '\n'.join((words(whole[opened:end]) or [line for line in whole[opened:end] if line.strip()])[-TAIL_LINES:])[-TAIL:]
    return Read(tuple(code), tuple(waited), broken, tail, others, doing(lines[start:end], bool(failed) or any(COMPARED.search(one.problem) for one in code)), beside)
