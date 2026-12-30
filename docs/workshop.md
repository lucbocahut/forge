# A builder works with the Mac

Issue 140. A builder for iPhone apps writes on Linux, where Swift for an iPhone cannot be built. With a workshop it can build and test on the Mac while it works. It is on for a project with `workshop` in its settings, and off without.

## How it goes

1. The builder's tool names all files of its checkout with Git's numbers. If no workshop is open, Forge asks for one.
2. The Mac's job proves who it is and asks for work, through the same door as a [phone](phone.md).
3. The Mac says which files it lacks. The builder sends only those that Forge does not have either.
4. `build`, or `test` with chosen tests or all of them. The answer names file and line. If it takes longer than 45 seconds, the builder writes on and asks with `wait`.
5. `open` builds and shows the app. Then `look`, `tap`, `hold`, `swipe`, `type`, `erase`, `back`, `restart`, `dark` and `large_text`, each with a picture and the list of what is on the screen, as [Pixel](phone.md) has them. What is open stays as it was built until the next `open`; a test closes it.
6. Forge takes the work only with a green build and a green test of exactly the files in its commit; one other file, and it is refused. The tools say when that is so. The Mac's full check afterwards stays the proof.

A builder that cannot get it green ends with `failed` and says why. That goes to the manager as a failure. A refused hand-in does too, and the next session of the same builder finds the files again. When only the Mac is missing it ends with `waits`: no failure, and it goes on later ([more](engine.md)).

A test run in which no test ran is not green.

## Its turn, when checks do not end

After 30 minutes behind checks the engine gives the builder the Mac for 20 minutes. Forge asks for the job at once then, and once a workshop is open, no check of any project ends it during that time. **It is not certain that it opens in time.** GitHub gives the jobs of one project to the Mac in the order they were asked for, and a job of another project takes the Mac's one lock when it happens to look first. Forge may not reorder or cancel jobs. So what was queued before goes first; a check takes 4 to 30 minutes, and with one long or two normal ones in front the turn can be over before the job begins. Then it is refused, ends within seconds, and the builder waits for its next turn.

## On the Mac

`forge/mac/driver/work.py` runs in the job. Before each build it makes the checkout exactly what the builder has, whatever an earlier build did to it. Build products stay, so the next build is fast. The project's own preparation runs again only when one of its files changed. The simulator starts at the first test or `open` and is off after two minutes without use, which closes the app too. None starts while another one of the build account is on, nor beside the app build or simulator of another account when power or memory is short ([power](power.md)): the builder is told so. One that was dark is replaced, because it does not come back to light.

Looking uses Pixel's driver, `Phone.swift`, unchanged. Here it asks the job for its next action instead of Forge, over a port the system picks. So there is one connection to Forge, and Forge checks each action and each picture as it does for Pixel.

When Forge ends the session, or is silent for a minute, a running build ends with everything it started, and the simulator is deleted. A simulator that was killed with the job is left to the Mac's own cleanup.

## Measured

On 30 December 2026, from the builder's tool to the real Xcode and back, on a small app with an invented Rust library of five common packages:

| Step | Seconds |
|---|---|
| From asking to the first result, with a new job and a new Rust | 66–82 |
| ... of that: installing Rust | 18–33 |
| ... of that: the library and the first build | 29–31 |
| A build after one changed file | 1–2 |
| A compile error, with file and line | 1.4 |
| The first test, which starts a new simulator | 85–92 |
| A unit test, passed or failed | 8–9 |
| A UI test, with the build before it | 21–28 |
| `open`, when the simulator has to start | 129–132 |
| `open`, when it is on | 28 |
| A tap or a swipe, with its picture | 3 |
| Dark mode, largest text, a new start of the app | 5–9 |

Memory of the whole build account, as macOS counts it (`footprint`), each second or slower: **1 GB for the first build with Rust, 0.6 GB for a later one, 9 to 14 GB while the simulator is on**, also when it does nothing, and 0.4 GB when it is off. The simulator needs it, not the app: a new one starts over 200 programs. So the 14 GB that Forge reserves are what it takes, and a workshop without a simulator needs far less.

- Looking, 13 minutes with two pauses: never more than one simulator (counted every 3 seconds), off about two minutes after the last use, and then under 1 GB.
- Forge died during a test: the job ended by itself after 58 seconds, with nothing left.
- The job was cancelled during a test: after 9 seconds nothing was left.
- A check began to wait during a test: the test ended normally, the builder got its answer, and then the job ended.

**A real Claude builder** got a small job on 30 December 2026: two more buttons, a question before one of them, remember the number, look finished also in dark and with the largest text. With the Mac it took 9.8 minutes: 4 builds with a look, 13 taps and other looks, one run of all 10 tests, all green, handed in exactly as tested. A builder without the Mac did the same job in 65 seconds and at half the price, said honestly that nothing was compiled, and its 12 tests passed at the first try too. So a small and plain job does not need this. It pays where a first try is usually wrong.

## The job in a project

On the main branch, in `mac.yml`, because only this file is let in by the Mac. `permissions` needs `id-token: write`.

```yaml
  mac:
    if: github.event.pull_request.head.repo.full_name == github.repository && github.head_ref != 'forge/workshop'
    # ... as before

  workshop:
    if: github.event.pull_request.head.repo.full_name == github.repository && github.head_ref == 'forge/workshop'
    runs-on: forge-mac
    timeout-minutes: 90
    steps:
      - uses: actions/checkout@...              # as in the job above
        with:
          persist-credentials: false
      # what the project needs, such as Rust, as in the job above
      - uses: lucbocahut/forge/forge/mac/driver/workshop@COMMIT
        with:
          project: MyApp.xcodeproj
          scheme: MyApp
          prepare: scripts/build-library.sh     # only when one of `sources` changed
          sources: core Cargo.lock
          each: xcodegen generate               # before every build
```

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

## Switching it on

1. The project has the Mac check (`mac`, see [mac.md](mac.md)), and the job above on its main branch.
2. Once, by hand: a branch `forge/workshop` with one empty commit on the main branch, and a pull request from it. It stays open for good and is never merged. Forge starts the job by closing and opening it, and refuses to touch it when it holds a change or comes from another branch.
3. A builder with a place on the Mac in `/etc/forge/agents/`, such as `ember.toml` in the examples: `needs = ["rust", "xcode"]`.
4. The one line, with the number of that pull request, and a start of Forge:

```toml
[projects."owner/name"]
workshop = 12
```

**To switch it off, remove that line** and start Forge again. The builder is set aside, no workshop opens, and the other builders do the work as before. Nothing else has to be undone.

## How the service does it (`forge/service/workshop.py`)

- The engine says whether a workshop may be there: a check of any project goes first, one builder at a time over all projects, and a low battery ends it.
- A builder's place outlives a new start of Forge. What ran at that moment on the Mac is lost, and the builder is told to ask again.
- When nothing comes for ten minutes, the job is started once more. If GitHub refuses, the builder hears why, and it is tried again after an hour.
- The screens show the builds and test runs of a job next to its time. These numbers stay; the code goes when the work is merged or dropped.
