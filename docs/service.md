# Forge on a server

`python3 -m forge.service run` is all of Forge in one program. The engine decides; the other parts gather facts and carry out what it decided.

| Part | Does |
|---|---|
| `service.py` | One thread for each part: engine, agents, images, each project on GitHub, sign-ins |
| `briefs.py` | What each agent is told |
| `ship.py` | Releases, through programs of the owner |
| `logins.py` | Keeps and renews the sign-ins; signs in as the GitHub App |
| `simulator.py` | Brings an iPhone inspector and the simulator with its commit together |
| `sandbox.py` | Proves that the model programs' own sandbox holds on this machine |
| `proofs.py` | Keeps for some hours which images passed, also over a restart |
| `settings.py` | Reads the settings and brings the engine's store in line |
| `backup.py` | Copies what cannot be made again |

Every part tells the engine's store by itself and reads there what to do. Nothing is handed from one to the other, so the program may die anywhere: agents go on in their containers, and after a new start each part goes on from its own files. Everybody wakes on events and looks around every 10 seconds.

The Mac check (`forge/mac`) is connected: with `mac` set, each commit of that project is also built by GitHub on that Mac. An inspector can use the app of that build in its simulator, see [the iPhone tester](phone.md), and a builder can build, test and look at its app there while it works, see [the workshop](workshop.md). Nobody scans logs yet either.

## Installing

[Step by step](install.md), for Ubuntu 24.04. `install/install.sh` is safe to repeat. It installs Docker, loads the protection profile and the list of system calls, makes the accounts `forge` and `forge-release` and the folders below, and the service, switched off.

| Place | What |
|---|---|
| `/etc/forge/forge.toml`, `/etc/forge/agents/` | The settings, and one file for each agent |
| `/etc/forge-release/` | Your programs that put a project online |
| `/opt/forge/releases/`, `/opt/forge/current` | The versions of Forge, and the one in use |
| `/var/lib/forge/` | What Forge knows, and the sign-ins |

## Commands

| Command | Does |
|---|---|
| `forge status` | What is going on, and which part has trouble |
| `forge time NAME ISSUE` | Where the time of each job of an issue went, from the issue to the merge |
| `forge stop`, `forge start` | Begin nothing new, at once; and again |
| `forge on NAME`, `forge off NAME` | One project |
| `forge device` | A link that signs in one phone or computer, once, within ten minutes |
| `forge devices`, `forge forget ID` | Which ones there are; sign one out |
| `forge mac [DAY] [--builds]` | Where the Mac's minutes of a day went, see [the Mac](mac.md#where-its-minutes-go) |
| `forge backup`, `forge restore FOLDER` | Copy; go back to a copy. There is one every night, and the last 14 stay |
| `sudo forge update [version]` | Ends the program, makes a copy, starts the new version. If that does not run within 90 seconds, the old one comes back, with what was written meanwhile. Agents at work go on |

**When a version keeps its data in another form.** The new version changes the store by itself when it first opens it: numbered steps in `forge/engine/store.py`, only forward, all in one transaction. A crash leaves the old form or the new one, and the next start goes on from there. The update tries this on a copy first and refuses a version that cannot do it.

An older version does not start on a store that was changed; it damages nothing. When a new version fails during the update, the store gets its earlier form again: each step also has a way back, and what was written since stays. Only when that does not work, or the old version does not run on it, the copy made just before takes its place. Then what was written since is lost to Forge, but kept in a folder `before-…`.

To go back later: `sudo systemctl stop forge`, `sudo forge unform` with the copy from before that update, `sudo forge update OLD-COMMIT`, `sudo systemctl start forge`.

## The screens

They listen on 127.0.0.1 only. To reach them from a phone, put something private in front that passes on to that port, such as `tailscale serve`, and write its address in `[screens] address`. The installer does not do this. Being in the private network is not enough: only devices signed in with a link see or change anything. A device that was not used for 180 days is forgotten.

## A project

```toml
[projects."owner/name"]
people = ["your-github-name"]     # only their issues and comments count
start = "ready"                   # "ready": only issues with that label; "people": all of theirs
about = "A web shop for bicycle parts."
standard = "Every page works without a mouse."   # may be left out. Every agent hears it, and a breach blocks
test = "npm test"
needs = ["web"]                   # what its tests need: web, database, browser
memory = 4                        # GB for its tests
lock = "package-lock.json"        # these three save every agent the installation of packages
packages = "node_modules"
install = "npm ci"
checks = ["code"]                 # besides the tests: code, tryout, privacy, security, simulator
agents = []                       # empty: all of them
mac = 17                          # only for an iPhone app: GitHub's number of the runner on your Mac, see mac.md
workshop = 12                     # lets a builder use that Mac while it works: the number of a pull request, see workshop.md
ship = "script"                   # or "merge": it is done when it is merged
release = "/etc/forge-release/shop"
live = "/etc/forge-release/shop-live"
close = "/etc/forge-release/shop-close"
```

The packages are made once, from the main branch, and every test run, builder and inspector gets a copy. For Rust: `needs = ["web", "rust"]`, `lock = "Cargo.lock"`, `packages = "cargo-packages"`, `install = "cargo fetch --locked"`. An inspector also gets the outcome of the test run on the same commit, with the end of what it printed, and does not repeat it.

`release new|back COMMIT FOLDER` puts the files in FOLDER online, for good (`new`) or because a release failed (`back`). It may be asked twice for the same. `live` prints the full commit that is online: ask the running program, do not remember it, because this answer decides whether a release worked. `close` and `open` shut a project off and open it again when there are signs of a break-in; without them Forge stops its own work and asks you.

When `release` fails, the end of what it wrote to standard error goes to the builder who repairs it, and so to a model: write no secret there.

They run as the account `forge-release`, which sees none of Forge's sign-ins. Code of a project never runs here, only what your program does with it.

## Tests

`tests/test_service.py` goes from an issue to a merged pull request with an invented GitHub and an invented model. With `tests/box/lab.sh` the containers are real, and one test kills the program again and again. `tests/service/install.sh` proves the installer in a machine of its own.
