# The Mac check

`forge/mac` says what a Mac made of one exact commit. It is tested on its own and with the simulation; no installed Forge uses it yet. It only reads: the building itself is done by GitHub's runner on the Mac, through the project's own `.github/workflows/mac.yml`.

- `check.py`: `look` asks GitHub, `judge` decides. `log.py`: from a log to what is wrong.

```python
answer = look(project, now, head, base, since, runner)    # project: a forge.github Project
```

`base` is the commit the work began at, `since` when `head` was published, `runner` GitHub's number of the Mac meant for this project. The answer has `head`, `url`, how many `builds` this commit had, and a `state`:

| State | Means | Also has |
|---|---|---|
| `waiting` | Look again later | |
| `passed` | Built and tested, this commit, on that Mac | |
| `failed` | Something for the builder | `finding` (words), `findings` (file, line, problem), `sure` |
| `machine` | Nobody's mistake in the code, as far as can be seen | `what`, `why`, `again`, `sure`, `seen` |

With `again`, the same commit deserves one more build: give the project `dict(do='again', key=..., work=..., head=...)`. Without it, `why` is for the manager.

## Whose fault

A busy Mac makes tests fail that are fine. But a real mistake may never get lost, so only a failure that looks like waiting too long gets a second chance.

| In the log | Answer | How sure |
|---|---|---|
| A compile error, a crash, a test that saw something else than it should | `failed`, at once, however busy the Mac was. What only waited next to it is left out | certain |
| Something did not start, answer or appear in time | `machine`, once more | likely |
| The same again, in the same test | `failed` | likely |
| The same again, while others took more than half of the Mac for a minute; or something else this time | `machine`, for the manager, with what failed | unclear |
| No space, no simulator, the build was stopped | `machine`, once more, then for the manager | certain |
| Nothing known | `failed`, with the end of the log | likely |

A last build that passes always wins. A test that asks "is it there?" after waiting itself (`XCTAssertTrue`) looks like any other failed test, so that goes back at once.

The load of the Mac says nothing: one iPhone build with its simulator brought it to 167 on ten processors, and passed. What counts is how much of the processors *other* accounts use. A Mac without enough memory is not seen by this.

**An app that crashes while it starts** can look like one that never started, because the test only says that there is no process. With the lines below Forge can see a crash. Without them such an app is built twice before the builder hears of it.

## What the workflow has to say

Two lines, printed after the build: what other accounts used of the Mac, and which crash reports the app left.

```yaml
      - name: Build and test
        run: |
          touch "$RUNNER_TEMP/begun"
          (while :; do LC_ALL=C ps -axo uid=,%cpu= | awk -v me="$(id -u)" '$1 != me { s += $2 } END { print s / 100 }'; sleep 5; done) > "$RUNNER_TEMP/others" 2> /dev/null < /dev/null &
          trap "kill $! || true" EXIT
          # ... the project's own build and tests

      - name: What the Mac saw
        if: always()
        run: |
          awk -v n="$(sysctl -n hw.ncpu)" '{ s += $1 - a[NR % 12]; a[NR % 12] = $1 } NR > 11 && s / 12 > most { most = s / 12 }
            END { if (NR > 11) print "Forge others: " most " of " n }' "$RUNNER_TEMP/others" || true     # the busiest minute
          find ~/Library/Logs/DiagnosticReports -name 'MyApp-*.ips' -newer "$RUNNER_TEMP/begun" 2> /dev/null | while read -r report; do
            echo "Forge crash report: MyApp $(grep -o 'EXC_[A-Z_]*' "$report" | head -1)"
          done || true
```

Put the name of the app's own program for `MyApp`: other programs in the simulator crash too, and those are not the builder's. The first line only counts after the build has ended, so the build's own output cannot make it. The crash line has been tested with made-up logs only.

## Why building again goes through the pull request

Forge's app may read builds on GitHub, not start them. A pull request that is closed and opened again is built again, and that it may do. The workflow has to run on `pull_request` with its normal events.

## What a workflow needs

The path above, one job `mac` on `forge-mac`, and the step `Build and test`: only a failure of that step can be about the code. A pull request that changes the file does not pass. It builds its own commit, not a trial merge, so `passed` says nothing about a main branch that moved since.

## What the engine does not have yet

1. A check that no agent and no container does: `mac` without a model, on a machine of kind `mac`, one at a time. Now only `test` may be without a model.
2. A command to begin looking, and time: at least 160 minutes (an hour of waiting and 100 minutes of building). Its session must not count as quiet or lost because no container reports it.
3. `failed` and `passed` as a verdict on `head`, with `finding`.
4. `machine` with `again`: the command above, not a failure of the work. The builder does not hear it and nothing is counted against them.
5. `machine` without `again`: one event for the manager with `why`, and no further tries until the manager says so. Not the usual four failures and a question to a person.
6. When the main branch moves, a decision whether a Mac build of `head` alone is still enough to merge.
