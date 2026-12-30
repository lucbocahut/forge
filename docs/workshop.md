# A builder works with the Mac

Issue 140. A builder for iPhone apps writes on Linux, where Swift for an iPhone cannot be built. With a workshop it can build and test on the Mac while it works. **Nothing uses this yet:** the builder's tools, Forge's side and the Mac's program work together in tests with pretend Xcode programs. No agent has the tools yet, and no project has the job.

## How it goes

1. The builder's tool names all files of its checkout with Git's numbers. If no workshop is open, Forge asks for one.
2. The Mac's job proves who it is and asks for work, through the same door as a [phone](phone.md).
3. The Mac says which files it lacks. The builder sends only those that Forge does not have either.
4. `build`, or `test` with chosen tests or all of them. The answer names file and line. If it takes longer than 45 seconds, the builder writes on and asks with `wait`.
5. Handing in will need a green build and a green test of exactly these files. The Mac's full check afterwards stays the proof.

A test run in which no test ran is not green.

## On the Mac

`forge/mac/driver/work.py` runs in the job. Before each build it makes the checkout exactly what the builder has, whatever an earlier build did to it. Build products stay, so the next build is fast. The project's own preparation runs again only when one of its files changed. The simulator starts at the first test and is off after two minutes without one. If another account builds or has a simulator, no test starts and the builder is told at once.

When Forge ends the session, or is silent for a minute, a running build ends with everything it started, and the simulator is deleted. A simulator that was killed with the job is left to the Mac's own cleanup.

A project will need a job of its own in `mac.yml` for this, with the action `forge/mac/driver/workshop`. Its text comes with the trial on a real Mac.

## When the Mac is needed elsewhere

A waiting check, or a low battery, ends the workshop after what it is doing now. Ten minutes without an action end it too. The builder keeps its files and its last answer, and its next action asks for a new workshop. None of this counts as a failure.

## What is kept

Code of a workshop is not on GitHub. So Forge keeps, in a folder only its own account can read, every file that was sent, which files made up each state, and each build and test with its outcome. It goes away when the work is merged or dropped.

## What is refused

- Paths outside the checkout, links, anything of `.git` or `.github`, and two names that a Mac takes for one.
- Any action but the named ones. Test names are letters, digits and `_`; no command ever comes from the builder.
- A file that the Mac was not told about, or that nobody asked the builder for.

The tool runs outside the sandbox of the agent's own commands, in a checkout that the agent can change. So it follows no link there, takes no file with a second name, and starts no program that the checkout's Git settings name.

## Where it runs

Tests and the app run outside any sandbox around the build, because macOS itself starts the simulator (measured on 30 December 2026). So unfinished code can reach what the build account can: also the keys of GitHub's runners there. This is not new, since the Mac's check starts as soon as a commit is handed in, next to its inspection. New is how often it happens, and that answers come within seconds. A second account without any keys is being prepared.

## For whoever connects it (`forge/mac/workshops.py`)

- `may(repo)` says in one sentence why no workshop may be open now, or `None`.
- `openings()` names the projects that need one started, `tidy()` ends what has to end, `green(work, files)` answers for the hand-in.
- `record.counts(work)` gives the number of builds and tests for the screens, `record.keep(works)` deletes what is finished.
