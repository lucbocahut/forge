# An agent that uses the iPhone app

The inspector for `simulator` (example: `pixel.toml`) opens the app of one exact commit on an iPhone simulator, uses it like a person, looks at it, and passes it or sends it back with what the screen showed. The agent stays in its closed container on Linux.

```
agent ── tools ──> its gateway ── socket ──> Forge (127.0.0.1:8792) <── asks for the next action ── driver in the simulator, on the Mac
```

1. A project's Mac build has passed "Build and test". Its next step, "Let Forge look", tells Forge which build it is.
2. If the simulator check of this commit is still to be done, the build gets a key, puts its app back on its own simulator and starts the driver, a small UI test. Otherwise the step ends at once.
3. The Mac check counts as passed from here on, so the engine can start the inspector. It gets the phone with its commit, for 20 minutes at most.
4. When its session ends, the driver ends, and the build removes its simulator.

Nothing is built twice, and the build keeps the Mac's one place all the time. A phone waits 15 minutes for its inspector. It is let go sooner when nobody will come: when the commit was sent back, or when the main branch moved past it, because it is then brought up to date and built anew. If the inspector comes too late, Forge has the same commit built once more, up to four builds.

**Waiting for a phone.** The inspector's session is open while it waits, but its time begins only when it has its phone. There is one request for each commit, in the folder `phones-asked`, so a restart begins no new wait. It ends after 160 minutes: as long as one build may wait for the Mac and last. While Forge is off this time stands still. When no phone comes in that time, or no build can bring one, the inspector does not start at all. The manager hears once that the equipment failed (`machine`); a build without the step "Let Forge look" is `cannot` instead, because trying again does not help. A commit that nobody inspects any more loses its request.

**A pass needs a screen.** Forge writes down which actions showed the app to which session, for which commit and build: no picture, no text. A pass without that is not taken. It counts as trouble of the equipment (`machine`), so no builder is sent and the check is done again. The screens and what the inspector says it looked at are kept apart, in the event `seen`.

## What it can do

`look`, `tap`, `hold`, `swipe`, `type`, `erase`, `back`, `restart`, `dark`, `large_text`. Each answers with a picture and a list of what is on the screen. `forge/mac/actions.py` is the list; Forge checks every action against it, and the driver (`forge/mac/driver/Phone.swift`) knows no others.

Measured on a real simulator on 29 and 30 December 2026, in the account that builds: a look takes about half a second, a tap with its picture 2 to 3 seconds (1 second in a signed-in account), a new start of the app 8. From "tests passed" to the first picture: about 30 seconds.

- **Dark mode goes on once and stays on.** After the first switch a simulator can keep its old look while it reports the new one, and only a new simulator helps. A build that takes pictures itself has the same trouble: compare the light ones with each other too.
- **A question of the system**, such as for the camera, is in the picture but not in the list. Asking the system for it takes a minute in an account without a screen.
- **Which model.** On the same real screens with known faults Claude named all of them and Codex, twice, only some. So `pixel` runs on Claude.

## What keeps it closed

- **The agent** has no way to the Mac. Its gateway has one more door, only for a session with a phone: one address, one kind of request, 4 KB. Behind it is a socket that only this gateway sees. Forge decides which phone that is; the agent cannot name one.
- **The driver** has no commands, no files and no other app. Text is typed on the phone's keyboard. A tap needs the app in front, so an app that opened another one has to be started again.
- **Whoever connects is a stranger.** Forge listens on 127.0.0.1 only. A build proves itself with a paper that GitHub signs for this one build, for Forge alone, valid for minutes and used once. Then Forge asks GitHub whether that build runs right now, on the Mac meant for this project, and for which commit. No key is in the repository, its settings, a command or a log: it goes to the driver in a file that is removed as soon as it is read.
- **A key** works for one phone and ends with the session, after its time, after 90 seconds of silence, when a second program uses it, or when it answers what nobody asked. Messages have a size.
- **What comes back** is data: pictures must be pictures, texts lose hidden characters and are cut, and the agent is told that they are the app's words.

**Known limit.** The app under test and the driver run under the same account of the Mac, as its tests do. An app that wanted to could show its inspector a false screen. It could also simply pass its own tests.

## Nothing stays behind

The driver ends by itself when Forge is silent for a minute, and after 20 minutes in any case. The step ends all its processes, the workflow deletes the simulator, and the Mac's own scripts end whatever a build left running, a few minutes after it is over. When Forge stops, all phones end.

## Switching it on

The Mac must reach Forge at 127.0.0.1:8792. If Forge runs in a virtual machine on that Mac, one more line in the tunnel does it:

```
-L 127.0.0.1:8792:127.0.0.1:8792
```

The project's `.github/workflows/mac.yml`, changed by hand on its main branch: allow the build to say who it is, and add the step after "Build and test", before the simulator is deleted.

```yaml
permissions:
  contents: read
  id-token: write                 # only lets a step prove which build it is

      - name: Let Forge look
        if: success()
        continue-on-error: true   # what it finds is Forge's business, not the build's
        timeout-minutes: 45
        uses: lucbocahut/forge/forge/mac/driver@COMMIT
        with:
          app: ${{ runner.temp }}/derived/Build/Products/Debug-iphonesimulator/MyApp.app
          simulator: ${{ env.UDID }}
```

The job's own limit must leave room for it: 90 minutes are enough. Work that began before this change has to take in the new main branch first.

Then put `pixel.toml` in `/etc/forge/agents/` and start Forge again. Every change to files of screens (`WHEN` in `forge/service/settings.py`) gets the check by itself, and a manager can ask for it. `checks = ["simulator"]` asks for it always. Another port: `[phone] port` in the settings, and `port` in the step.
