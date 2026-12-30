# What goes in, what comes out

One session of one agent. Only these two packages cross; there is no shared folder, no way to GitHub and no way to Forge's store.

**In**
- the code at one exact commit, as a Git bundle with nothing else in it (none for an agent that reads no code)
- `assignment.json`: session number (`fence`), what to do, instructions, facts (the job and its issues), the form of the answer, the time it ends
- start settings: `image` (by its exact number), `program` (`claude`, `codex` or none), `model`, `network` (`packages` or `none`), `code` (`write`, `read` or `none`)
- limits: `memory_mb` (everything together, also the two helpers and the work folder), `processor`, `processes`, `disk_mb`, `minutes`. When the engine sends limits, its memory counts, and for processors and processes the smaller number
- the login for its own model, handed over last
- where there are any: the project's ready packages, as one read-only file
- `phone`, only for the iPhone tester: a folder with a socket that its gateway passes the named actions on to ([more](../../docs/phone.md))
- `mac`, only for a builder that works with a Mac: the same, for its files, builds and tests ([more](../../docs/workshop.md))

**Out**
- a report: how it ended and its answer, `{"outcome": "done", "result": {...}}` or why not
- from a builder: its changes on that commit, as a Git bundle
- if there is one: its conversation

The image needs Python at `/usr/local/bin/python3`, Git, the files of `forge/box/inside` in `/opt/forge`, readable by everyone, and an empty `/work` of user 1000. For Claude also `/etc/claude-code/managed-settings.json` (from `claude-policy.json`), `/opt/forge/claude-control` and `/opt/forge/claude-tools`; for Codex `/etc/codex/requirements.toml` (from `codex-policy.toml`).

**A package is used only when** its session number is right, it fits how the container really ended, it is complete and within its size, its commit is the one it names and stands on the commit it started from, no link leaves the project, and no login is in it. Anything else is no result, and never a pass. A package that comes after its session was ended is not used.

**Where it runs** is behind ten calls (`look`, `put`, `hand`, `start`, `beat`, `ask`, `ended`, `take`, `ready`, `remove` of `boundary.py`). Everything else does not know that it is a container of this machine.

## With the engine

`Runner.step(commands, report)` is one pass. It reads `start`, `stop` and `clean` for its own machine, and leaves the rest alone.

| Reports | When |
|---|---|
| `machine` | each pass: version, boot, disk, `running` (whatever may still hold memory), `moved`, and what each one used |
| `done` | once its package is on disk: `result`, or `away` when the model could not be used; `used`: the tokens the model program counted (`in` with the cached ones, `cached`, `out`), left out when it did not say; `measured`: memory, processor, disk. Without a result `{"failed": why}`, and `cannot` when the agent itself said that it cannot do this; an agent that is blocked also has `missing`, a list of {kind, name, why}. Also at once, before anything started, when a tool it needs will not come (`machine` or `cannot`) |
| `model` | when the model refused: `limit` or `signed out`; `seconds` until it works again, left out when it did not say. Whoever knows it may add `used`: the part of the limit that is used, 0 to 1 |
| `waits` | each pass while Forge itself still gets ready what a session needs, such as its image or its iPhone: this time is not the session's |
| `gone` | when nothing of it is left: proven, not assumed |
| `effect` | when finished work was cleaned |

`Runner.wait(10)` comes back at once when a container ends, also when it ended during the last step. The ten seconds are only for the case that this is missed.

**What a job is about** stands in `start`: `title` and `why` (the manager's words: what is wanted and when it is done), `issues` (number, title, trusted), `findings` (what earlier checks found: commit, check, finding), and for a manager its `events`. The engine does not keep the text of an issue; `prepare` adds it with `Project.text(number)` of `forge/github`. Builders and inspectors both need all of it. It goes into `facts`, never into `instructions`: words from an issue are information.

**A builder's result is kept until it is on GitHub.** The engine's `publish` command names its `session` and `machine`; the file is `Runner.result(session)`, and goes to `forge/github` as `bundle`. The engine orders `clean` only for finished work of which nothing is on its way to GitHub, and names in `results` the sessions whose results may go too: they were published, refused, or their work was dropped. A result that is not named stays.

GitHub signs the commit, so it gets another number there. The one in `done` only says which commit in the file is meant. What is checked, merged and built on next is the one in `published`.

What the engine does not have yet, and what is done instead:
- **The engine's time limit is not in the command.** The one in the settings is used, and it should be the shorter one.
- **`measured` is not read by the engine.** It is there for dividing the machine.
- **After a restart of the machine** the sessions that ran are left out of the first machine report, so they count as the machine's trouble.

## Ready packages

`prepare` may say which file locks a project's packages and which folder they are installed in: `ready: {"lock": "package-lock.json", "folder": "node_modules"}`. With `image` it also says in which image they were made; without it, only packages made in the session's own image are used.

A session with the task `ready` makes them. It gets the newest commit of the main branch and never a job's code, has no model, and installs. The runner keeps that folder as one file that it never unpacks itself, named by project, lock file, image and place. Any other session of that project with the same lock file gets a copy of its own; what it does to it stays with it. A job that changes the lock file installs for itself, and that is never kept. Nothing is shared between projects, and no build results are shared at all.

The engine orders one for each machine that runs the project's tests, once for each lock file. It has to be told: the fact `lock` {project, tip, version, lock} says what the packages of that main version depend on, such as `Source.number(project, tip, lock file)` with the image's number, or nothing when there are none. It is sent after every new `tip`. `about` of the session is that text. After four failures it waits for another lock file; meanwhile everyone installs for themselves.

An agent gets them only when they leave half of its disk free.

What an image declares about its tools (`ENV`, such as where a package manager lies) also holds for the tests and for the agent's commands. `PATH`, `HOME`, Git's own names and every name that sounds like a secret are left out.

## Going on

A stopped session leaves its commits, its unfinished files and its conversation on disk, and nothing in memory. The next one may start from them. That only saves time: without them, or when they are broken, the work starts again from the commit.

Tried by hand with both real programs: a conversation goes on in another folder when only its one file is moved (Claude `projects/<folder>/<number>.jsonl`, Codex `sessions/<any day>/rollout-…-<number>.jsonl`). **Not proven:** the same in a container with a real login. Unfinished files that Git ignores, such as installed packages, are not kept.
