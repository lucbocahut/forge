# Power

A laptop can say "charging" and still run empty, because the charger is too weak for the work. Then the system holds the processors back, builds fail that are fine, and in the end the computer goes out. Forge looks at the battery itself and does less in time.

## What Forge does

| The battery | What happens | Until |
|---|---|---|
| Sinks, and would be empty within 6 hours | One message to the owner. Work goes on as before | |
| 30%, or the processors are held back | One heavy job at a time | 50%, and no longer held back |
| 20% | Nothing new begins | 30% |
| 10% | Everybody stops at a safe point. Their work is kept and goes on by itself later | 15% |

- **One message for each charger**, at most once a day. It goes away when another charger is connected or the battery is fine again.
- **Failed while the processors were held back:** tests, Mac builds and agents that took too long count against nobody. Tests and Mac builds run again when the processors are free. After three such builds of the same commit the answer counts.
- **Somebody else builds an app on the same Mac:** Forge builds beside them. It waits, for an hour at most, only when something is short: the battery is at "little" or worse, the processors are held back, or less than 24 GB of memory are free. Forge itself still never has two simulators.
- **No word from the Mac:** after 10 minutes "enough" becomes "little". Without a battery, or without this setup, nothing changes.
- The resources screen shows the charger, the use, the battery and what follows from them.
- `forge status` says why less begins and until when, such as "waits: battery 20%, goes on at 30%".
- **Short checks do not go on at 20%.** In the simulator that shipped no more, and more of them were cut off later.

A build that GitHub already started on the Mac cannot be stopped by Forge. It ends by itself.

The rules are in `forge/machines/power.py`, with a simulator in `simulation/resources.py`.

**Why 24 GB.** One simulator with its build takes 9 to 14 GB ([measured](workshop.md)). The other 10 GB are the margin: the virtual machines and the other build may still take more than they hold now. Measured on a Mac with 64 GB, with two virtual machines of 32 and 8 GB and one simulator running its tests: 50% free, so 32 GB, and 1.9 GB of swap in use. With a second simulator and its build beside it, seen once: 38% free, so 24 GB, and 3.5 GB of swap. How much slower the tests are then has not been measured.

In the simulator, 40 weeks with somebody who builds apps for six hours a day: minutes in which work waits for them went from 1941 to 5 in a week, and an iPhone job took 176 minutes instead of 212. No app check failed because of it. Of the tests on Linux 4.9 failed in a week instead of 4.2, because both want the same processors.

## The reader

Forge runs in a virtual machine and cannot see the battery. So `forge/mac/reader.py` runs on the Mac every two minutes. It sends six numbers and ends: battery, watts of the charger, watts in use, how fast the processors are, how many app builds and simulators of others are running, and how many GB of memory are free (what `memory_pressure` shows).

- Old and new work together. A reader that does not say how much memory is free makes Forge wait for others as before. A Forge that does not know this number refuses it, and the reader then sends the rest without it.
- It needs no special rights. It reads `pmset`, `ioreg`, `sysctl` and the list of programs, and does a tiny calculation.
- It goes one way. Forge answers with "taken" or "refused" and nothing else, and the reader does nothing with it.
- Forge checks every number when it arrives. Anything else is refused.
- A build on the Mac can reach the same door. It does not have the key, so it cannot pretend.

## Setting it up

1. In the virtual machine, make a key and tell Forge where it is:

```sh
openssl rand -hex 32 | sudo install -m 640 -o root -g forge /dev/stdin /etc/forge/power.key
```

```toml
[power]
key = "/etc/forge/power.key"
# port = 8793                          # on 127.0.0.1 only
```

Do this only when a version of Forge that knows this setting is running: an older one does not start with it. Then restart Forge.

2. One more line in the tunnel from the Mac to the virtual machine: `-L 127.0.0.1:8793:127.0.0.1:8793`

3. On the Mac, as the person who is usually signed in, **not** as the account of the builds: make a folder that only this person can read (`mkdir -m 700`). Put `forge/mac/reader.py` in it, and the same key as the file `key` (`chmod 600`).

4. Copy `install/mac/power.plist` to `~/Library/LaunchAgents/forge.power.plist`. Put the full path of the folder for each `FOLDER` and the account of the builds for `ACCOUNT`. Then:

```sh
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/forge.power.plist
```

The resources screen shows "Power" within two minutes. If not, `last-error.txt` in that folder says why. `launchctl bootout gui/$(id -u)/forge.power` ends it.

The first run remembers how fast the processors are, so do it when the Mac is not held back. To measure anew, delete the file `fastest`.

**A newer reader:** copy `forge/mac/reader.py` over the one in the folder. The next run, within two minutes, uses it. Nothing has to be started again.
