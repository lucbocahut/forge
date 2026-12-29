"""The objects every core module passes around. Plain data, no behavior beyond lookups.

A Work is one goal from one or more issues. A Run is one worker on one Work.
A Check is a verdict on an exact commit. A Question is what a person is asked.
"""
from dataclasses import dataclass, field

STATES = ('planned', 'building', 'checking', 'waiting', 'finished')
OUTCOMES = ('merged', 'dropped')
RISKS = ('low', 'normal', 'high')
OTHER_RISK = 'other'  # The area of a concern that names none.
RUN_STATES = ('starting', 'running', 'ended')
ENDINGS = ('done', 'blocked', 'failed', 'stopped')
FAULTS = ('forge', 'provider')
CHECKS = ('tests', 'review', 'security', 'mac')
VERDICTS = ('pending', 'pass', 'changes', 'ask')
MISSING = ('tool', 'service', 'access', 'answer')
RETURNS = ('change', 'verdict', 'security', 'plan')
QUESTION_KINDS = ('want', 'risk', 'more', 'do')
ANSWER_ACTIONS = ('resume', 'use_new_text', 'keep_text', 'accept_risk', 'more_minutes',
                  'allow_access', 'retry', 'drop')
APPROVAL_SOURCES = ('ready', 'board', 'setup')

MAX_BUILDS = 3
MAX_FAULT_RETRIES = 2
MAX_SWAPS = 1
MAX_MAC_ROUNDS = 8


@dataclass(frozen=True)
class Answer:
    id: str
    label: str
    then: str            # What happens next, in everyday words.
    do: str              # One of ANSWER_ACTIONS. Never shown.
    value: object = None  # Such as the new minutes limit. Never shown.


@dataclass(frozen=True)
class Question:
    kind: str
    about: str
    question: str
    answers: tuple       # Two or three. The first is the recommended one.
    if_silent: str
    details: str = ''
    id: str = ''         # Set by the store, with the two fields below.
    scope_hash: str = ''
    commit_oid: str | None = None
    issue_texts: tuple = ()  # (number, title, body, hash) as shown, when an issue changed.
    subject: str = 'work'    # What it is about, as in Decision. Set by the code that builds it.


@dataclass(frozen=True)
class Decision:
    """A question that a person answered. Only an answer makes one."""
    subject: str         # 'run:<id>', 'check:<name>:<commit>', 'issues:<hash>' or 'work'.
    kind: str            # The question's kind.
    question: str
    answer: str          # The label that was chosen.
    do: str
    actor: str
    at: float


@dataclass(frozen=True)
class Concern:
    """What the security worker wants a person to decide: words only.

    Forge builds the Question and its answers, so a worker can never choose what
    an answer does. A concern never turns `changes` into a pass.
    """
    about: str
    details: str = ''
    areas: tuple = ()    # Set by code: keys of forms.RISK_QUESTIONS. Once saved, all that nobody accepted yet.


@dataclass(frozen=True)
class Approval:
    person: str
    source: str
    scope_hash: str
    at: float


@dataclass(frozen=True)
class Issue:
    number: int
    title: str
    body: str            # The text that was approved.
    text_hash: str
    latest_hash: str
    seen_hash: str | None = None
    latest_title: str = ''
    latest_body: str = ''   # The newest text on GitHub, approved or not.

    @property
    def changed(self):
        return self.latest_hash not in (self.text_hash, self.seen_hash)


@dataclass(frozen=True)
class Finding:
    file: str
    line: int | None
    problem: str


@dataclass(frozen=True)
class Missing:
    kind: str
    name: str
    why: str


@dataclass(frozen=True)
class Result:
    """What a worker returned, after the form accepted it."""
    outcome: str         # done, blocked or failed
    summary: str
    missing: tuple = ()
    why: str = ''
    commit: str | None = None
    verdict: str | None = None
    findings: tuple = ()
    concern: Concern | None = None
    works: tuple = ()
    difference: str = ''    # One plain sentence: what changed in an approved request.
    own_tests: tuple = ()   # (passed, failed or none, what ran and how it went), from a reviewer where GitHub runs no tests.


@dataclass(frozen=True)
class Run:
    id: str
    work_id: str | None  # None for a planner that runs before any Work.
    ordinal: int
    template: str
    template_hash: str
    provider: str
    model: str | None
    input_oid: str
    base_oid: str
    scope_hash: str
    fence: str
    state: str
    started_at: float
    minutes_reserved: int
    output_oid: str | None = None      # The worker's own commit.
    published_oid: str | None = None   # GitHub's signed commit of the same tree, from the receipt.
    ending: str | None = None
    fault: str | None = None
    result: Result | None = None
    minutes: float = 0
    ended_at: float | None = None
    access: tuple = ()   # What it really got: code, network, services.
    repository_id: int = 0
    saw: tuple = ()      # (number, latest_hash) of the changed issues when it started.
    returns: str = ''    # What its template returned: change, verdict, security or plan.


@dataclass(frozen=True)
class Check:
    work_id: str
    name: str
    commit_oid: str
    base_oid: str
    scope_hash: str
    verdict: str
    at: float
    findings: tuple = ()
    run_id: str | None = None
    url: str | None = None
    own_tests: str | None = None  # What its reviewer said about the project's own tests.
    source: tuple = ()   # Run ordinal, or GitHub's (workflow run id, run number, attempt).


@dataclass(frozen=True)
class Work:
    id: str
    repository_id: int
    repository: str
    goal: str
    done_when: tuple
    risk: str
    needs: tuple
    state: str
    issues: tuple
    scope_hash: str
    base_branch: str
    required: tuple = ('tests', 'review', 'security')
    approval: Approval | None = None
    problem: str | None = None
    problem_key: str | None = None
    ask: Question | None = None
    back_to: str | None = None
    outcome: str | None = None
    branch: str | None = None
    pull_number: int | None = None
    head_oid: str | None = None
    base_oid: str | None = None
    minutes_used: float = 0
    minutes_limit: int = 240
    builds_used: int = 0
    faults_used: int = 0
    swaps_used: int = 0
    mac_rounds: int = 0
    position: int = 0
    version: int = 1
    created_at: float = 0
    moved_at: float = 0
    decisions: tuple = ()  # Oldest first.
    parent_number: int | None = None  # The parent issue of an approved group.
    why: str | None = None  # What a planned Work waits for, when a person must do something else first.
    members: tuple = ()    # Every issue below it when a person approved, open or closed.
    github_tests: int | None = None  # 0: GitHub runs no tests for this project, so the reviewer does. None: not known.

    @property
    def approved(self):
        return self.approval is not None and self.approval.scope_hash == self.scope_hash

    @property
    def lapsed(self):
        """Its group changed after a person approved it: only a new `ready` lets it go on."""
        return self.state == 'planned' and self.approval is None and self.parent_number is not None


@dataclass(frozen=True)
class Template:
    name: str
    job: str
    gets: tuple
    code: str            # read or write
    network: str         # none or packages
    tools: tuple
    services: tuple
    model: str           # any or other
    minutes: int
    returns: str
    hash: str


@dataclass(frozen=True)
class Available:
    """What can run right now. Recovery chooses from this and nothing else."""
    templates: tuple     # Every loaded Template, already under its access ceiling.
    providers: tuple     # Names of providers that are signed in and not resting.


# What recovery.after decides. Exactly one of these comes next for a Work.
@dataclass(frozen=True)
class RunNext:
    template: str
    avoid_provider: str | None = None
    findings: tuple = ()
    counts: str | None = None  # builds, faults, swaps, mac or None: the counter to raise.


@dataclass(frozen=True)
class AskNext:
    question: Question


@dataclass(frozen=True)
class ProblemNext:
    key: str
    text: str


@dataclass(frozen=True)
class MergeNext:
    pass


@dataclass(frozen=True)
class WaitNext:
    why: str


@dataclass(frozen=True)
class Snapshot:
    """One consistent read of the store: what the board and recovery see."""
    version: int
    works: tuple
    runs: tuple = field(default=())    # Newest first.
    checks: tuple = field(default=())
