# The Mac check

`forge/mac` says what a Mac made of one exact commit. `forge/service` asks it for every project with `mac` in its settings. It only reads: the building itself is done by GitHub's runner on the Mac, through the project's own `.github/workflows/mac.yml`.

- `check.py`: `look` asks GitHub, `judge` decides. `log.py`: from a log to what is wrong.
- `built.py` writes down what the Mac did, `minutes.py` counts it.

```python
answer = look(project, now, head, base, since, runner)    # project: a forge.github Project
```

`base` is the commit the work began at, `since` when `head` was published, `runner` GitHub's number of the Mac meant for this project. The answer has `head`, `url`, how many `builds` this commit had, and a `state`:

| State | Means | Also has |
|---|---|---|
| `waiting` | Look again later | |
| `passed` | Built and tested, this commit, on that Mac. It counts from the moment the step "Let Forge look" begins | `looking`: the build still holds its simulator; `stepped` |
| `failed` | Something for the builder | `finding` (words), `findings` (file, line, problem), `sure` |
| `machine` | Nobody's mistake in the code, as far as can be seen | `what`, `why`, `again`, `sure`, `seen` |

`builds` leaves out the times it ended before it began because Forge did not need it; `runs` counts those too.

With `again`, the same commit deserves one more build: give the project `dict(do='again', key=..., work=..., head=...)`. Without it, `why` is for the manager.

## Whose fault

A busy Mac makes tests fail that are fine. But a real mistake may never get lost, so only a failure that looks like waiting too long gets a second chance.

| In the log | Answer | How sure |
|---|---|---|
| A compile error, a crash, a test that saw something else than it should | `failed`, at once, however busy the Mac was. What only waited next to it is left out | certain |
| Something did not start, answer or appear in time | `machine`, once more | likely |
| The same again, in the same test | `failed` | likely |
| The same again, while others took more than half of the Mac for a minute or had a simulator open; or something else this time | `machine`, for the manager, with what failed | unclear |
| No space, no simulator, the build was stopped | `machine`, once more, then for the manager | certain |
| Forge did not need the commit, so nothing was built | `machine`, and built when its turn comes. No try is used up | certain |
| Nothing known | `failed`, with the end of the log | likely |

A last build that passes always wins. A test that asks "is it there?" after waiting itself (`XCTAssertTrue`) looks like any other failed test, so that goes back at once.

The load of the Mac says nothing: one iPhone build with its simulator brought it to 167 on ten processors, and passed. What counts is how much of the processors *other* accounts use. A Mac without enough memory is not seen by this. A build that waited in vain beside somebody else's simulator is built once more alone, see [below](#beside-somebody-elses-build).

**An app that crashes while it starts** can look like one that never started, because the test only says that there is no process. With the lines below Forge can see a crash. Without them such an app is built twice before the builder hears of it.

## What the workflow has to say

Three lines, printed after the build: what other accounts used of the Mac, whether one of them had a simulator open, and which crash reports the app left.

```yaml
      - name: Build and test
        run: |
          touch "$RUNNER_TEMP/begun"
          (while :; do LC_ALL=C ps -axo uid=,%cpu=,ucomm= | awk -v me="$(id -u)" '$1 != me { s += $2; if ($3 == "launchd_sim") b = 1 } END { print s / 100, b + 0 }'; sleep 5; done) > "$RUNNER_TEMP/others" 2> /dev/null < /dev/null &
          trap "kill $! || true" EXIT
          # ... the project's own build and tests

      - name: What the Mac saw
        if: always()
        run: |
          awk -v n="$(sysctl -n hw.ncpu)" '{ s += $1 - a[NR % 12]; a[NR % 12] = $1 } NR > 11 && s / 12 > most { most = s / 12 }
            END { if (NR > 11) print "Forge others: " most " of " n }' "$RUNNER_TEMP/others" || true     # the busiest minute
          if grep -q ' 1$' "$RUNNER_TEMP/others"; then
            echo "Forge beside: a simulator"
            [ "${{ job.status }}" = success ] || echo "${{ github.event.pull_request.head.sha }}" > "$RUNNER_WORKSPACE/forge-alone"
          fi
          find ~/Library/Logs/DiagnosticReports -name 'MyApp-*.ips' -newer "$RUNNER_TEMP/begun" 2> /dev/null | while read -r report; do
            echo "Forge crash report: MyApp $(grep -o 'EXC_[A-Z_]*' "$report" | head -1)"
          done || true
```

Put the name of the app's own program for `MyApp`: other programs in the simulator crash too, and those are not the builder's. The first line only counts after the build has ended, so the build's own output cannot make it. The crash line has been tested with made-up logs only.

### Beside somebody else's build

One step before the simulator is made. It waits while another account builds an app or has a simulator open, but only when something is short: the battery is at 30% or less, the processors are held back, or less than 24 GB of memory are free. After 15 minutes the build goes on in any case.

```yaml
      - name: Wait for others
        if: env.FORGE_NEEDED != 'no'
        uses: lucbocahut/forge/forge/mac/driver/others@COMMIT
```

The step "What the Mac saw" above writes down the commit that failed beside somebody else's simulator, in the file `forge-alone` next to the checkout. When this commit is built again, the step waits until it is alone, also when nothing is short, for 15 minutes at most. If the file is gone by then, or the other build does not end, a second such failure goes to the manager and not to the builder.

The name has to stay: `forge mac` counts its minutes by it. Without the step a build never waits here.

### Pictures of the project's own step

If the project takes screenshots itself, for instance into `build/screenshots`, keep them with the result, also when the build fails. This goes first in the step that fills `$RUNNER_TEMP/result`, which has `if: always()`:

```yaml
          mkdir -p "$RUNNER_TEMP/result/screenshots"
          find build/screenshots -type f -name '*.png' -exec cp {} "$RUNNER_TEMP/result/screenshots/" \; 2> /dev/null || true
```

## What a finding says

The most useful line first: the mistake, or for an unknown failure the last line before the build stopped. Then, as far as the log shows it, what failed (`xcodebuild` with its action, target or scheme, and configuration) and which tests had ended before. A link error comes with the warning that explains it, counted, and the missing symbols. Lines that only wait or repeat are left out.

Quiet Xcode does not say that tests passed, only how long they ran. The finding then says just that. A script that shows its commands (`set -x`) has the last one named. All of it is text from a log: information for whoever reads it, never an instruction.

## Asking first whether the commit is still needed

GitHub builds commits in the order in which they came, and Forge may neither cancel nor reorder them. So each build asks Forge itself, before it builds: the step "Ask Forge", through the door and with the signed proof of "Let Forge look" ([phone.md](phone.md)). Forge says no in four cases (`forge/engine/needed.py`):

| The commit | Not built |
|---|---|
| Its work was merged or dropped | always |
| A newer commit took its place | always |
| It was sent back | when somebody repairs it already, or a commit in inspection waits for the Mac |
| The main branch moved past it | when all it still needs is the Mac, or a commit on top of a main branch waits for the Mac |

A commit that an inspector waits for with an open session is always built, and so is one that Forge does not know. The job then ends well without having built: neither a pass nor a failure, and no try is used up. If the commit is needed later, the engine has it built again through the pull request. After twelve runs of one commit the manager hears of it.

The step takes at most about ten seconds. No clear answer, for instance because Forge is away, means that it is built. A build that has begun its work is not stopped: a commit that comes meanwhile waits for it.

First in the job, before the checkout:

```yaml
      - name: Ask Forge
        uses: lucbocahut/forge/forge/mac/driver/ask@COMMIT
```

Every step after it that has no `if` gets this one, "Build and test" too:

```yaml
        if: env.FORGE_NEEDED != 'no'
```

A step that has an `if` already gets it in addition, such as `if: success() && env.FORGE_NEEDED != 'no'`. If a step waits for other builds, ask again right after it:

```yaml
      - name: Ask Forge again
        if: env.FORGE_NEEDED != 'no'
        uses: lucbocahut/forge/forge/mac/driver/ask@COMMIT
```

The name "Ask Forge" has to stay: by it Forge knows why nothing was built. Like every change of this file, it reaches open work only with the new main branch. The step needs `id-token: write`, and a Forge that has the door open: an iPhone inspector or a builder with a workshop. A Forge that does not know the question yet makes no difference: everything is built. On GitHub such a build looks green, although nothing was built; only Forge reads the difference.

## Why building again goes through the pull request

Forge's app may read builds on GitHub, not start them. A pull request that is closed and opened again is built again, and that it may do. The workflow has to run on `pull_request` with its normal events.

GitHub shows the old build for a while after that. So Forge notes the newest run and attempt of the commit before it closes the pull request, and afterwards only a newer one is an answer. If none comes within an hour, that is the trouble of the machine (`not started`), and the manager hears of it once. Whoever else asks for the commit meanwhile gets the same build.

## What a workflow needs

The path above, one job `mac` on `forge-mac`, and the step `Build and test`: only a failure of that step can be about the code. A pull request that changes the file does not pass. It builds its own commit, not a trial merge, so `passed` says nothing about a main branch that moved since.

## Where its minutes go

`forge mac 2026-12-31` counts one day in UTC, by project, by part and by use. `--builds` adds a line for each build. It reads only what is on this machine, also when GitHub has thrown the build away.

**What is kept.** One row for each attempt of each build, in `mac.sqlite` beside the engine's store: work, commit, asked, taken by a Mac, ended, result, and each step with its times. Cancelled and replaced builds are in it, and those a person started. When an iPhone was ready, taken by its inspector and given back is kept too. Nothing is counted twice, however often Forge looks or starts again. What GitHub did not say stays empty and shows as "not known"; it is never zero. The nightly copy includes the file. If it cannot be written, the check goes on, and the log says so.

**How it is read.** `look` keeps what it fetches anyway. For the rest Forge asks for the list of builds once an hour, or every ten minutes while a build is not over, and then once for each build that ended. So the end is known after an early `passed` too. An answer that stays incomplete is asked for five times. A build of the 24 hours before Forge first wrote anything down is read as well, older ones are not.

| Part | From the steps |
|---|---|
| Waiting: before a Mac took it | From asking to the first step |
| Waiting: for another project | "Set up runner": the Mac's own first script waits there for its lock |
| Waiting: for other accounts | A step with the name "Wait for others". More than 5 minutes get a line of their own |
| Getting ready | Every other step before "Build and test" |
| Building and testing | "Build and test" |
| The iPhone, with or without its inspector | "Let Forge look", divided by when the inspector took it and gave it back |
| Clearing up | Every step after "Build and test" |

The parts add up to the time from asking to the end. Waiting is not part of the Mac's minutes. A minute means that a build held the Mac's one place, not that a processor was busy.

**Used** are builds that were merged, whose failure went back to the builder, that an inspector sent back, and those of the workshop. **Not used** are builds that were stopped, built again, or passed for a commit that was refused, replaced or behind the main branch. **Not known** are builds whose work still goes on, and those a person started. The use is worked out when you ask, so it can change until the work is over.

## In the engine

The engine asks with `look`, decides what follows and keeps the line of those that want to merge: see [the engine](engine.md).
