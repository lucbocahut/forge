# The engine

`forge/engine` decides what happens next in Forge. It is tested on its own and with the simulation; `forge/service` runs it.

- `schema.sql`: the facts, the views that follow from them (stage of work, place of an agent, room on a machine, inbox), and guards that refuse what may never happen.
- `reports.py`: `Engine.report(now, fact)` takes in one fact from the world. It may come late, twice or in the wrong order.
- `engine.py`: `Engine.step(now)` decides, writes the decisions down and returns what should be happening outside. `RULES` lists the recovery rules.
- `account.py`: where the time of one job went. It only reads.
- `store.py`: SQLite; each report and each step is one transaction.

Who starts where is the answer of `forge/machines` ([issue 57](https://github.com/lucbocahut/forge/issues/57)). The engine hands it all turns in order: urgent first, then work that has begun, then the rest; within each the person's order of projects, then the oldest. After a day a job counts as begun, so no job waits without limit. The booking is part of the session and counts until its container is proven gone. The table `waiting` says of every turn that cannot start why (`code`, one of `CODES` in `forge/machines/allocate.py` or `day used up`, and in `data` which agent, machine, model or thing it is about), since when, and until when if that is known. An agent that holds something only one can use, such as Xcode, takes other work only when nobody waits for it.

A result of a builder waits on its machine as a `publish` command. The work has a commit only when `forge/github` reports `published`, under the number GitHub gave it; that commit is checked and merged. When a person merges a pull request, it is done, and the main branch is tested by itself before the next release. When they close it, the work stops. When work is dropped, Forge closes its pull request (`close` with `work`), unless somebody else added to it. When somebody else changes a branch of Forge, that work stops, is never merged by Forge, and one question asks whether to start it again.

The result of a builder and of an inspector has the form in `forge/agents/forms.py`. Each start carries what was asked (`title`, `why`, `issues`) and the `findings` so far: which commit, which check, and in words where, what and when. `advice` of an inspector never sends anything back and wakes nobody: the event `advice` keeps it, and the person sees it in the history of the job. A builder that goes on begins at the commit GitHub published (`head`), a fresh one at the main version (`tip`).

One session for each machine and lock file installs the packages of the main version (task `ready`), once the fact `lock` says what they depend on. A disk that fills up is cleaned of finished work, but not while a result of that work is on its way to GitHub; `results` names the sessions whose results may go too.

**The Mac.** A project whose checks have `mac` is also built on a Mac, by GitHub. No container does that, so the command is `look` {fence, work, head, base, since, over}: whoever connects the parts calls `forge.mac.look` with it now and then, and reports `done` with that answer as `result` once its state is not `waiting`. With `over` nobody wants the answer any more: report `gone` when nothing of that commit is building. The session holds the machine's Xcode place for at most 160 minutes. GitHub starts the build itself, so the place only keeps Forge's own agents away.

GitHub builds in the order in which the commits came, and Forge does not know that order. So a commit takes the place only when the Mac has answered about it (the event `mac said`, for exactly this commit and its latest build): the place is taken for a moment, and the iPhone inspector follows while the build still holds its simulator open. If the answer comes while other checks run, it is kept until they end. When the Mac is off, the commit takes its turn without an answer.

Each commit has its own time to be answered: 160 minutes from its latest build. After that it counts as passed over when a commit that came later has had its answer for half an hour, or when the Mac said nothing about any commit for twice as long. As long as only earlier ones are answered it still stands in line: also builds of replaced commits run there, and nobody asks about those. Time in which nobody listened does not count: Forge, the project or the Mac was off. When the time is over, the manager hears that this commit has no answer, and when the Mac last said anything about another one. No place on the Mac is taken for that. If the answer comes before the manager read it, the message goes away.

A failure of the machine builds the same commit once more (`again`), then goes to the manager twice, then to the person. It never counts against the work.

While other checks run on a commit, the engine looks at its Mac build too, with a `fence` that begins with `mac:` and no session. Only a failure counts then: the work goes back at once, the check that runs on that commit ends, and the finding stands in `public` as `{"mac": words}`. Everything else is asked again when it is the Mac's turn, which comes as soon as there is an answer. The engine also looks when another check already sent the commit back and nobody repairs it yet: then the next builder gets both findings, or hears that the build passed (`mac_build`), and it stays one failure. The manager does not wait for the Mac.

**A builder that tries things on the Mac** (`needs = ["xcode"]`, issue 140). Its session runs on Linux and goes on; only its workshop on the Mac comes and goes. In the store it needs `workshop`, which the Linux machine offers once, so there is one such session at a time over all projects. The Mac's own `xcode` stays for checks, so a check never waits for that session.

`Engine.workshop(project, what)` says whether a workshop may be there now: `new`, or `open` for one that is there already. `None` is yes, otherwise it is one sentence why not. It changes nothing, so ask as often as needed, from any thread with a store of its own.

- A check goes first: no, while the Mac owes an answer about a commit in inspection of any project, or an inspector uses the simulator. A commit that was sent back does not count, nor one that is held, nor one nobody heard of for 160 minutes. So a builder never waits for its own old commit.
- Many checks in a row: after 30 minutes behind them the builder has the Mac for 20 minutes, and checks wait. Whoever starts jobs on the Mac has to let the workshop take the next free place then; the engine cannot order what GitHub has queued.
- No new one from 20% battery on, and none at all from 10%. No new one while somebody else builds an app there and power or memory is short ([power](power.md)).

A builder may end with the outcome `waits`, reported as `result` {"waits": "mac"}. That is no failure. Its files are kept, the job rests, and the same agent goes on from there once a new workshop may open; who has waited longest goes first. Every fourth time, or after two hours in one go, the manager hears of it as a failure with the cause `machine` and a `why`.

**A job that fails.** Everything that stops a job is a failure, and the manager puts it right. After each one it is woken with the event `failed`. `cause` keeps apart what it was: `finding`, `tests`, `mac build`, `conflict`, `machine` (container gone, no memory), `no result`, `lacks something` (with `missing`), `check not done`, `GitHub`; a commit that several checks sent back has them all, joined by "and". With it come `tries`, `findings` (the service sets those on earlier commits apart, as `earlier_findings`), the last `commit` and `mac_build`, as they are when the manager's session starts. It answers for each such work:

- `go_on` {work, why, wish, needs, lacks}. An empty `why` keeps the old one. The next builder begins at the last commit, also when it is somebody else. With `lacks` the manager says which ability no agent here has: the work rests and one question tells the person. It goes on by itself once an agent can do it.
- `drop`, with smaller pieces in `works` if it likes.
- `judged` {finding, word}: one word for each finding about this work that has none yet: `right`, `more than asked`, `wrong` or `unclear`. Without them the answer is not taken and is asked for again. `forge/engine/findings.py` keeps the words, adds whether the next commit changed the named file and whether the Mac built what was said not to compile, and counts them for each inspector. The screens show shares from 20 cases on.
- `overrule` {work, check, why}, for a finding that does not count while the commit is right as it is. No builder is sent. The verdict goes, the event `overruled` keeps the finding and the reason, the same commit goes on with its inspection, and what it passed stays passed. That check runs again with `overruled` in its command, so the inspector knows what was taken back and why. `may_be_overruled` in the event names the checks for which this is possible: only an inspector's opinion about the last commit, never the tests, the Mac build, a conflict or security, and at most twice for each check of a work. Anything else stands, and a builder goes on as after `go_on`. The store itself refuses to lose any other verdict.
- An inspector gets in `to_check` what its check sent back before, and says in `earlier` {finding, repaired} for each whether it is repaired. Without that its answer is asked for again, and nothing passes with a finding that is not repaired. The manager and the next builder read it as `repaired`: `yes`, `no` or `not known`. What was overruled, or judged `wrong` or `more than asked`, is not asked.
- `leave_out`, for a check that cannot be done and that a manager added. The verdict then has `passed` and not `counts`, with the reason. The checks a project always wants, also those for certain files, stay. A manager's wish for the check `simulator` becomes a check with the first commit that changes a file of the app. Until then, for scripts, `docs`, `.github` and the like (`NO_APP` in `reports.py`), the history says that nobody looks.

`because` {work, text} is the cause in the manager's words. It stands in `history` as `Why it failed (cause): ...`, to be counted.

A failure wakes the manager at once; only trouble of a machine, which often hits several jobs, waits for the others like any burst. If the manager fails twice on it, or an hour passes, the job goes on by the old rule: the same builder, and after its second failure another one, on another model if there is one. Without a manager a commit that failed its tests is put aside when somebody else takes over.

The manager hears of each failure of each work before the person is asked. The person is asked when the manager has decided eight times about a job, and after four more each time they decide; the event before that has `owner_is_next`, and the question shows the manager's `because`. The pieces of one issue count together, get one question, and cutting a job up counts as a decision too. When a part of the issue is merged, that count begins again. Two things always count: eight decisions about the same job, and sixteen about the issue, so tiny merged pieces do not hide a hard one for ever. Conflicts do not count, unless there are sixteen. What the engine does for safety is no failure: a machine that was off, a model at its limit, no power, a turn given up for something urgent.

**When nobody answers.** Each question has its own time until the advice is followed. For a job that failed too often the advice can always be undone: make it smaller, drop it and keep the issue open, or start a repair again. So it is followed after an hour (`[questions] advice_after_minutes`, 10 to 1440). When that happened twice for one issue without a merge, the next one waits for a day, and so do all other questions. A final question never answers itself. The page says at what time it happens. What was decided so stands under "Decided without you", once, for a week or until the person says "Fine" or takes the other option. Then `take_back` ends what the first decision began; what was merged stays. The question itself stays as it ended, with `later` or `fine` in its `data`.

**No part of an issue gets lost.** While a job goes on, the manager may add further works for the same issue, in answer to `failed`, `refused`, `merged` or `missing`. The same title or the same `why` as an open work is refused. So is everything after the eighth job that was added to an issue since its owner last changed it; then the person is asked whether to build that too, and "Build it" allows four more.

What was refused comes back once as the event `refused` {title, wanted, refused}, for each open issue it was about. Refused a second time, it only stands in the history.

When the last work of an issue is merged, the manager gets `merged` with the title, `why` and changes of each work, beside the issue's text. It plans what is missing or says `nothing`. Only after that answer, and once all is released, Forge closes the issue.

The new main version is often known a moment before the receipt of the merge that made it. So when the main branch moves while a merge is under way, the tests of main and of the merged job wait until the receipt is there, for two minutes at most. Other jobs go on. If the merge was made on the version that was tested, nothing is tested again.

A Mac build says something about one commit alone. So when the main branch moved, the next to merge gets a new commit on top of it (`update`, answered by `published`) and all its checks run again. Only one at a time, and for at most six hours the others wait for it; an urgent job may pass.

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
python3 -m simulation.run scenarios      # every scenario; "scenarios 6 100" plays six seeds from 100 on
python3 -m simulation.run rules          # leave out one rule after another; "rules 1 8" is the first of eight parts
python3 -m simulation.run weeks 0 250    # random weeks of disasters, the engine dying at random writes
python3 -m simulation.run crashes        # die before every single write of every scenario
python3 -m simulation.record --scenario "A bad day" --out day.json   # one change at a time, for a screen to play back
python3 -m simulation.timing day.json   # where the time went: working on what, or waiting for what
```

The checks of a pull request play each scenario once, with seed 0. `gh workflow run long.yml --ref BRANCH` plays all of the above on GitHub, side by side, with other seeds each day. Some scenarios fail there now and then, on main too (issue 203), so compare with main before you blame a change.

In a recording, `start` is the picture at the first minute and each entry of `events` is one change; `simulation.record.apply` shows what each does to the picture. Besides the changes themselves, `stage` says that work moved because of something else, and `session_queued` / `session_unqueued` say that a turn waits, changes place, or no longer waits.

## Why nothing ran

`waited` keeps for good what a job or a manager waited for: the turn, the work, the reason as a code, what it is about (machine, model or thing), from and until. A new row begins only when the reason changes, and waits under ten seconds are not kept. A job that has no turn has a row too, for example while the Mac builds it or while it is in line to be merged. The table holds no words of an issue or of a person.

A line in `history` has a `code` beside its words when it is about a switch (`forge on`, `project off` ...), a model (`model limit`, `model signed out`, `model ok`), the power (`power little` ...) or the start of the program (`version`).

`account(db, work)` divides the time from the issue to the merge. Each moment counts once, for the first reason that holds, so the parts add up to the whole; what nobody can explain has a line of its own. While the program is off, the engine's clock stands still. That time is added as its own line. `forge time NAME ISSUE` shows it. Every scenario and every random week checks that the parts add up.
