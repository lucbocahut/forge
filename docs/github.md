# GitHub

`forge/github` sees what happens on GitHub and does there what the engine decided. `forge/service` runs it.

- `project.py`: `Project`, the only thing to use. One for each project, and the only writer there (a second one gets `Busy`).
- `reading.py`: from what changed to facts. `writing.py`: the jobs. `source.py`: commits. `wire.py`: one request. `store.py`: what is remembered.

```python
p = Project(folder, 'someone/thing', login, me='forge[bot]', people=['owner'])
p.read(now)              # take in what changed
p.want(now, command)     # save what the engine wants; its key counts once
p.step(now)              # do what is due -> when to come back
for id, fact in p.facts():
    engine.report(now, fact); p.taken(id)     # repeat until it was accepted
```

`login(fresh)` gives a token for a short time. It is asked for each request, never saved, and left out of every error.

## What it does

| Command | Does | Answer |
|---|---|---|
| `publish` | One commit from an agent's result, on `forge/work-<work>`, with a pull request | `published`: `head`, `pull`, changed `files` |
| `merge` | Merges `head` onto `tip`, and only if the main branch still ends there | `effect`, with the new `tip`, and `on`: what it was really merged onto |
| `update` | One commit that joins the branch of `work` at `head` with the main version `tip`, made by Forge itself | `published`, with the new `head` |
| `again` | Closes the pull request of `work` at `head` and opens it again, so that GitHub builds the same commit once more | `effect` |
| `issue`, `close` | A new issue; closes one that did not change since | `effect` |
| `close` with `work` | Closes the pull request of dropped work with one line, `text`, and leaves the branch. Refused when anybody else changed that branch | `effect` |
| `comment` | A comment | `commented` |
| `sync` | Reads everything that was missed | `effect`, after the facts themselves |

`publish` takes `work`, `title`, `text`, `issues`, `bundle` (the runner's file, kept until the answer), `head` (its last commit), `base` (the commit the agent began at) and `with` (commits of the main branch it may have merged). GitHub signs the commit, so it gets another number: the `head` in the answer is the one to check and merge, not the one in the runner. `give` writes the file with commits for a runner.

It also tells: `issue`, `tip`, `comment`, `checks` (public checks), `pull` (a person merged or closed it), `strange` (someone else changed or deleted Forge's branch) and `trouble` (a person has to repair something, at most once a day).

## Whose words count

An issue is `trusted` when a person on the list put on `ready` and nobody else changed the text or title since. With `start='people'`, one that only people on the list ever wrote is trusted without the label. `hold` always wins. `text(number)` marks each comment the same way. A login in the list counts as that person, also when an agent uses it.

## Why nothing is done twice

Every job is saved first, starts from the top each time, and looks before each step.

- A branch only moves from the commit Forge knows to the next one, in one step at GitHub. There is no force.
- GitHub allows one open pull request for a branch.
- For a merge, Forge first makes the commit with both parents: `tip`, the main version it was tested with, and `head`. Then it moves the main branch from `tip` to that commit in one step. If anybody was faster, GitHub refuses and nothing happened. After a lost answer Forge looks whether that very commit is in the main branch.
- An issue or comment carries a hidden mark. After a lost answer it is looked for during two minutes before it is written again.
- Closing counts how often Forge closed the issue before, so one that a person opened again stays open.
- `again` notes each half before it does it. After a crash the pull request always ends open.

GitHub sees by itself that the pull request is merged, because its commit is now in the main branch. Until it says so, the branch stays.

If GitHub does not let Forge make that commit or move the main branch, GitHub merges instead, so that nothing stands still. It does so at once after a 403, and otherwise when it still refuses after two minutes. Forge's log then has the reason (`is merged by GitHub`).

**A protected main branch** often takes changes only through the pull request. There GitHub merges from the start. When GitHub merges, it can be told only the head. The main version is read right before, and `on` in the answer says what it was; if that is not what was tested, the engine tests the main version before it releases anything. To close this gap too, switch on "Require branches to be up to date before merging" there.

After a limit or an outage nothing is asked until the time GitHub gave, or 30 seconds, then longer each time up to 15 minutes.

## Tests

`tests/fake_github.py` is a small GitHub in front of a real Git repository. `tests/test_github.py` stops the program before every write, and lets every writing request fail in six ways. `FORGE_FULL=1` does that for the reading requests too.
