"""Every change to a Work, its Runs and its Checks.

`db` is the connection of `with store.write() as db:`. The caller owns that
transaction, so one state change and the GitHub effects it needs (`intend`)
commit together or not at all. `now` is Unix seconds, always passed in.
A refused operation raises StoreError with a stable `code` and changes nothing;
`stale` means the Work changed since it was read: take a new snapshot.
Every accepted change raises `Work.version`.
"""


def scope_hash(repository_id, issues, goal, done_when, risk, needs, base_branch):
    """What an approval covers. `issues` holds (number, title, body)."""
    raise NotImplementedError


def text_hash(title, body):
    raise NotImplementedError


def may_merge(work, checks):
    """The merge rule. Pure: the caller reads head and base from GitHub first."""
    raise NotImplementedError


def question_current(work):
    """False when an answer would be refused: ask anew with `ask`. Pure."""
    raise NotImplementedError


def get(db, work_id):
    """-> types.Work"""
    raise NotImplementedError


def snapshot(db):
    """-> types.Snapshot. Also takes a connection from `store.read_snapshot()`."""
    raise NotImplementedError


def propose(db, *, repository_id, issues, goal, done_when, risk, needs, base_branch, now):
    """Make a planned Work from (number, title, body) issues -> work id.

    Replaces planned Works that nobody approved and that hold one of the issues.
    Refuses `issue_taken` when an issue is in any other unfinished Work.
    """
    raise NotImplementedError


def approve(db, work_id, *, scope_hash, person, person_type, permission, labeled_at, edited_at, now):
    """The `ready` label. GitHub's user type and permission; for a group,
    `edited_at` is the latest edit of the parent, its list and every issue
    (None: never edited).
    """
    raise NotImplementedError


def approve_setup(db, work_id, *, now):
    """The installer's own test issue, by the operator who approved the plan."""
    raise NotImplementedError


def start_run(db, work_id, *, version, template, provider, model, input_oid, base_oid,
              container, slot, now, counts=None):
    """Save a starting Run, its fence and its container lease -> types.Run.

    `template` is a types.Template, `counts` comes from RunNext. A template with
    code = "write" moves the Work to building; others need it to be checking.
    Nothing starts while an earlier container of this Work is not proven gone.
    """
    raise NotImplementedError


def mark_running(db, run_id, *, fence, container_id, now):
    raise NotImplementedError


def end_run(db, run_id, *, fence, ending, minutes, now, result=None, fault=None,
            output_oid=None, tokens=None, log_ref=None):
    """Save how a Run ended -> True. An old fence or an ended Run: False, and
    nothing changes. The lease stays until `release`.
    """
    raise NotImplementedError


def release(db, run_id, *, now):
    """The Run's container is proven gone; its slot is free."""
    raise NotImplementedError


def published(db, work_id, *, version, branch, pull_number, head_oid, base_oid, now):
    """The builder's exact commit is on GitHub: building -> checking.

    While checking, the same head with a new base only records the new base.
    """
    raise NotImplementedError


def record_check(db, work_id, name, *, commit_oid, base_oid, scope_hash, verdict, source, now,
                 findings=(), run_id=None, url=None):
    """Save a verdict -> True, or False when a newer source already spoke.

    `source` is (run ordinal,) for review and security, and GitHub's
    (workflow run id, run number, attempt) for tests and mac.
    """
    raise NotImplementedError


def ask(db, work_id, question, *, version, now):
    """Set or replace the one open question -> its id. No Run may be live.

    Fills id, scope_hash, commit_oid and issue_texts. While an issue is changed,
    only a question offering use_new_text or keep_text is accepted.
    """
    raise NotImplementedError


def answer(db, work_id, *, ask_id, answer_id, person, now):
    """A signed-in person answers the exact open question -> types.Answer.

    Refuses `question_stale` when the question, scope, commit or issue texts are
    no longer the ones shown.
    """
    raise NotImplementedError


def set_problem(db, work_id, *, version, key, text, now):
    """Forge is fixing this. Not a move."""
    raise NotImplementedError


def clear_problem(db, key, *, now):
    """The fault is fixed: every Work it held goes on -> their ids."""
    raise NotImplementedError


def observe_issue(db, repository_id, number, *, title, body, closed, now):
    """What GitHub shows now -> the unfinished Work's id, or None.

    Drops the Work once all its issues are closed. A merge closes issues too:
    look at the pull request first.
    """
    raise NotImplementedError


def merged(db, work_id, *, head_oid, now):
    """A fresh read of GitHub shows this exact head merged."""
    raise NotImplementedError


def drop(db, work_id, *, version, why, now):
    """Finish without merging. Ends a live Run as stopped; its lease stays."""
    raise NotImplementedError


def intend(db, work_id, *, key, kind, payload, now):
    """Save the intent of one GitHub effect, once per key -> effect id.

    The same key with another payload is refused. A merge needs `may_merge`.
    kind: commit, push, pull, comment, check, merge, issue or label.
    """
    raise NotImplementedError
