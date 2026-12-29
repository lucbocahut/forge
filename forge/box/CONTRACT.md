# What goes in, what comes out

One session of one agent. Only these two packages cross; there is no shared folder, no way to GitHub and no way to Forge's store.

**In**
- the code at one exact commit, as a Git bundle with nothing else in it (none for an agent that reads no code)
- `assignment.json`: session number (`fence`), what to do, instructions, facts (the job and its issues), the form of the answer, the time it ends
- start settings: `image` (by its exact number), `program` (`claude`, `codex` or none), `model`, `network` (`packages` or `none`), `code` (`write`, `read` or `none`)
- limits: `memory_mb` (everything together, also the two helpers and the work folder), `processor`, `processes`, `disk_mb`, `minutes`
- the login for its own model, handed over last

**Out**
- a report: how it ended and its answer, `{"outcome": "done", "result": {...}}` or why not
- from a builder: its changes on that commit, as a Git bundle
- if there is one: its conversation

The image needs Python at `/usr/local/bin/python3`, Git, the files of `forge/box/inside` in `/opt/forge`, readable by everyone, and an empty `/work` of user 1000. For Claude also `/etc/claude-code/managed-settings.json` (from `claude-policy.json`), `/opt/forge/claude-control` and `/opt/forge/claude-tools`; for Codex `/etc/codex/requirements.toml` (from `codex-policy.toml`).

**A package is used only when** its session number is right, it fits how the container really ended, it is complete and within its size, its commit is the one it names and stands on the commit it started from, no link leaves the project, and no login is in it. Anything else is no result, and never a pass. A package that comes after its session was ended is not used.

**Where it runs** is behind eight calls (`look`, `put`, `hand`, `start`, `beat`, `ask`, `take`, `remove` of `boundary.py`). Everything else does not know that it is a container of this machine.

## With the engine

`Runner.step(commands, report)` is one pass. It reads `start`, `stop` and `clean` for its own machine, and leaves the rest alone.

| Reports | When |
|---|---|
| `machine` | each pass: version, boot, disk, `running` (whatever may still hold memory), `moved`, and what each one used |
| `done` | once its package is on disk: `result`, or `away` when the model could not be used; also `used` |
| `model` | when the model refused: `limit` or `signed out` |
| `gone` | when nothing of it is left: proven, not assumed |
| `effect` | when finished work was cleaned |

What the engine does not have yet, and what is done instead:
- **"It failed" has no form.** The result is then `{"failed": "why"}`. It has nothing the engine needs, so the engine counts it as failed. A real form would keep the reason.
- **The engine's time limit is not in the command.** The one in the settings is used, and it should be the shorter one.
- **`used` is not read by the engine.** It is there for dividing the machine.
- **After a restart of the machine** the sessions that ran are left out of the first machine report, so they count as the machine's trouble.

## Going on

A stopped session leaves its commits, its unfinished files and its conversation on disk, and nothing in memory. The next one may start from them. That only saves time: without them, or when they are broken, the work starts again from the commit.

Tried by hand with both real programs: a conversation goes on in another folder when only its one file is moved (Claude `projects/<folder>/<number>.jsonl`, Codex `sessions/<any day>/rollout-…-<number>.jsonl`). **Not proven:** the same in a container with a real login. Unfinished files that Git ignores, such as installed packages, are not kept.
