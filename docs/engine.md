# The engine

`forge/engine` decides what happens next in Forge. It is tested on its own and with the simulation; `forge/service` runs it.

- `schema.sql`: the facts, the views that follow from them (stage of work, place of an agent, room on a machine, inbox), and guards that refuse what may never happen.
- `reports.py`: `Engine.report(now, fact)` takes in one fact from the world. It may come late, twice or in the wrong order.
- `engine.py`: `Engine.step(now)` decides, writes the decisions down and returns what should be happening outside. `RULES` lists the recovery rules.
- `store.py`: SQLite; each report and each step is one transaction.

Who starts where is the answer of `forge/machines` ([issue 57](https://github.com/lucbocahut/forge/issues/57)). The engine hands it all turns in order: urgent first, then work that has begun, then the rest; within each the person's order of projects, then the oldest. After a day a job counts as begun, so no job waits without limit. The booking is part of the session and counts until its container is proven gone. The table `waiting` says of every turn that cannot start why (`code`, one of `CODES` in `forge/machines/allocate.py` or `day used up`, and in `data` which agent, machine, model or thing it is about), since when, and until when if that is known. An agent that holds something only one can use, such as Xcode, takes other work only when nobody waits for it.

A result of a builder waits on its machine as a `publish` command. The work has a commit only when `forge/github` reports `published`, under the number GitHub gave it; that commit is checked and merged. When a person merges a pull request, it is done, and the main branch is tested by itself before the next release. When they close it, the work stops. When work is dropped, Forge closes its pull request (`close` with `work`), unless somebody else added to it. When somebody else changes a branch of Forge, that work stops, is never merged by Forge, and one question asks whether to start it again.

The result of a builder and of an inspector has the form in `forge/agents/forms.py`. Each start carries what was asked (`title`, `why`, `issues`) and the `findings` so far: which commit, which check, and in words where, what and when. A builder that goes on begins at the commit GitHub published (`head`), a fresh one at the main version (`tip`).

One session for each machine and lock file installs the packages of the main version (task `ready`), once the fact `lock` says what they depend on. A disk that fills up is cleaned of finished work, but not while a result of that work is on its way to GitHub; `results` names the sessions whose results may go too.

**The Mac.** A project whose checks have `mac` is also built on a Mac, by GitHub. No container does that, so the command is `look` {fence, work, head, base, since, over}: whoever connects the parts calls `forge.mac.look` with it now and then, and reports `done` with that answer as `result` once its state is not `waiting`. With `over` nobody wants the answer any more: report `gone` when nothing of that commit is building. The session holds the machine's Xcode place for at most 160 minutes. GitHub starts the build itself, so the place only keeps Forge's own agents away.

A failure of the machine builds the same commit once more (`again`), then goes to the manager twice, then to the person. It never counts against the work.

While other checks run on a commit, the engine looks at its Mac build too, with a `fence` that begins with `mac:` and no session. Only a failure counts then: the work goes back at once, the check that runs on that commit ends, and the finding stands in `public` as `{"mac": words}`. Everything else is asked again when it is the Mac's turn. The engine also looks when another check already sent the commit back and nobody repairs it yet: then the next builder gets both findings, and it stays one failed try.

**A job that does not get on.** A builder whose `result` has `missing` was blocked: that is no failed try. The event `blocked` tells the manager what it lacks. After four failed tries, or when builders of a job lacked something four times, the event `tries` gives it the job with `tries` (how each ended), `findings`, the last `commit` and `mac_build`, all as they are when its session starts. If the Mac still has to answer about that commit, the manager is woken after its answer, or after an hour. For both it answers `go_on` {work, why, wish, needs} or `drop`, with smaller pieces in `works` if it likes. After `tries`, `go_on` also gives four new tries. The person gets the question only when the job, or what replaced it, is stuck again.

The next builder begins at the last commit. Only a commit that failed its tests is put aside, when somebody else takes over after the second failure.

**A check that nobody can do.** An inspector whose `result` has `cannot` found nothing; it could not do the check. One other agent may try, then the event `cannot` tells the manager why. With `leave_out` the manager can leave out a check that a manager added. The verdict then has `passed` and not `counts`, with the reason. The checks a project always wants, also those for certain files, stay.

Such a build says something about one commit alone. So when the main branch moved, the next to merge gets a new commit on top of it (`update`, answered by `published`) and all its checks run again. Only one at a time, and for at most six hours the others wait for it; an urgent job may pass.

The fact `waits` {fence} says that Forge itself still gets something ready for a session that has not begun, such as its image. That time is not the session's: its start and its end move along, and it does not end as `away`.

The fact `stop` {work} is the person stopping one job. Its issue stays open, and nobody plans it again by itself. Repairs are Forge's own and cannot be stopped this way.

Of a model at its limit the store keeps until when, and in `sure` whether somebody said so or it is only the time to try again; `used` is the part of the limit that is used, empty when unknown.

The engine reads no clock, starts nothing and uses no network. Whoever carries out its commands must follow four rules:

1. Deliver waiting reports first, then ask for a step. After a start, that includes what runs on each machine.
2. A command is repeated until a report answers it. Do each thing once for its key, and answer the same when asked again.
3. A session that was told to stop may never begin afterwards.
4. Repeat a report until it was accepted.

`simulation` is a made-up world that keeps its own record of what really happened and checks the engine against it.

```sh
python3 -m simulation.run scenarios      # every scenario
python3 -m simulation.run rules          # leave out one rule after another
python3 -m simulation.run weeks 0 250    # random weeks of disasters, the engine dying at random writes
python3 -m simulation.run crashes        # die before every single write of every scenario
python3 -m simulation.record --scenario "A bad day" --out day.json   # one change at a time, for a screen to play back
python3 -m simulation.timing day.json   # where the time went: working on what, or waiting for what
```

In a recording, `start` is the picture at the first minute and each entry of `events` is one change; `simulation.record.apply` shows what each does to the picture. Besides the changes themselves, `stage` says that work moved because of something else, and `session_queued` / `session_unqueued` say that a turn waits, changes place, or no longer waits.
