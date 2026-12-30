# A second account on the Mac for the projects' code

**For review. Nothing uses it yet, and it has never been run with rights.** It needs one command by the owner of the Mac, with their password.

## Why

A build runs code: scripts of the project, macros, the tests and the app. On 30 December 2026 it was tried what such code can reach in the account of GitHub's runner. A program and a test in the simulator could both open the runner's key and connect to every local port tried. Shutting the build in a sandbox did not help, because macOS itself starts the simulator, outside of it.

So the runner keeps its account and its keys, and the code gets an account that has nothing.

## The command

```
forge/mac/account/account.sh setup --runner ACCOUNT            # shows every change and makes none
forge/mac/account/account.sh setup --runner ACCOUNT --apply    # makes them, then checks
forge/mac/account/account.sh check --runner ACCOUNT            # checks again, at any time
forge/mac/account/account.sh undo  --runner ACCOUNT --apply    # removes what setup made
```

`ACCOUNT` is the account of GitHub's runner. If the check fails, setup takes the permission back, so nothing can use the account.

## What it makes

| What | Why |
|---|---|
| A hidden account `forgecode`: no password, no sign-in, no administrator, a group of its own | Keys, other runners' folders, homes and keychains are closed to it by plain ownership |
| Firewall rules for this account alone | No port of this Mac and no device near it. The internet stays open, for packages |
| `/Library/ForgeCode/run`, a program of root's | It starts a command as `forgecode`, ends everything there, or empties its home. Before each command it tries a local port. If that works, the rule is missing and nothing runs |
| One permission (`sudoers.d`) | The runner's account may start exactly that program as `forgecode`, and gets no other right |
| A small service, each minute | It ends what a killed job left |

`/etc/pf.conf` and the runner's own files stay as they are.

## What the check proves

It starts the way a job does: from a system service in the runner's account, through the permission. From a plain program and again from inside a simulator it tries:

- the keys of every runner on this Mac, and their folders;
- the homes and keychains of the runner's account and of the owner;
- every port of this Mac that the owner can reach at that moment, on every address, and one that the check opens itself. A refusal counts only for a port that is really open. If ssh is off, the check says that it could not be tried.

## What is known only after the owner ran it

1. That a simulator starts from an account that is reached this way. This is the biggest doubt. If it doesn't, setup ends with "check failed" and the undo removes everything.
2. That the firewall tells accounts apart on this version of macOS.
3. Every denial, and the undo. The tests use stand-ins for all commands that need rights; only the syntax of the firewall rules, the permission and the service files was checked with the real programs.
4. A whole build with tests. That comes with the first job that uses it.

## What stays open

- The internet. Code could still send out what it can read, and that is the project's own code.
- Files that every account of this Mac may read.
- Processor and memory are shared.

## Still to do before a job uses it

- The job hands the files over through `run`, because the code account cannot read the runner's checkout. In the [workshop](workshop.md) all code starts in one place, so only that place changes. The normal Mac check needs the same in its workflow.
- The [iPhone tester](phone.md) connects to Forge from inside the simulator. Its port is closed for this account, so the job has to pass its messages on.
