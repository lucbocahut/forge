# Installing Forge, step by step

For an empty machine with Ubuntu 24.04. Better give it one of its own: Forge may use Docker, and that is as good as root there. Nothing works by itself before step 6.

**1. Install.** Safe to repeat.

```sh
git clone https://github.com/lucbocahut/forge.git && cd forge && git checkout COMMIT
sudo install/install.sh
```

**2. Hand over the sign-ins.** You need a file `.credentials.json` of Claude Code and an `auth.json` of Codex, each from a sign-in made for Forge alone: a code to renew works once, so a sign-in that is also used elsewhere ends in one of the two places. Put them where only root can read them, here `/root`. Nothing is shown.

```sh
sudo sh -c 'forge login claude < /root/claude.json'
sudo sh -c 'forge login codex < /root/codex.json'
sudo install -o forge -g forge -m 400 /root/github-app.pem /etc/forge/github-app.pem
sudo shred -u /root/claude.json /root/codex.json /root/github-app.pem
```

**3. Check who can read them.** Each line must begin with `forge 400` or `forge 600`; `forge check` also complains when others can.

```sh
sudo sh -c 'stat -c "%U %a %n" /etc/forge/github-app.pem /var/lib/forge/logins/*/login.json'
```

**4. Fill in the settings.** `sudoedit /etc/forge/forge.toml`: the number and name of the GitHub App under `[github]`, and one project ([what each line means](service.md#a-project)). In `/etc/forge/agents/`, delete the agents you do not want: each kind of image takes some GB. Then:

```sh
sudo forge check
```

**5. Start the program.** It first builds and proves the images, which takes a while. It reads the project on GitHub, but begins nothing.

```sh
sudo systemctl enable --now forge
sudo forge status        # until the project shows its main version, and no part has trouble
```

**6. Turn on one project.** From now on Forge works on issues with the label `ready` that a person from `people` gave.

```sh
sudo forge on owner/name
sudo forge start
```

**7. Watch.** `sudo forge status`, `journalctl -u forge -f`, or the screens: `ssh -L 8790:127.0.0.1:8790 THE-MACHINE`, then open the link that `sudo forge device` prints. For a phone, see [the screens](service.md#the-screens).

**8. Stop.** `sudo forge stop` begins nothing new, at once; agents that are busy finish. `sudo forge off owner/name` ends the work on one project. `sudo systemctl stop forge` ends the program; containers that are busy go on until their time is up.

**9. Undo.**

```sh
sudo forge update OLD-COMMIT               # another version; it goes back by itself when that does not run
#   after an update that changed the database, see "When a version keeps its data in another form" in service.md
sudo forge restore /var/lib/forge/backups/WHICH    # an earlier copy; only with the program stopped
sudo install/remove.sh                     # take Forge off; settings, data and sign-ins stay
sudo install/remove.sh --everything        # those too
```

Merged pull requests and released versions stay as they are: undo those on GitHub.

## What it cannot do yet

- **Let builders work on a Mac.** A project can have its commits built on a Mac by GitHub, and [an inspector can use the app there](phone.md), but builders that need an iPhone get no work.
- **Read logs.** Nobody looks for errors by itself.
- **Use API keys.** Only sign-ins of Claude Code and Codex that can be renewed. See [why](../forge/box/PROTECTIONS.md).
