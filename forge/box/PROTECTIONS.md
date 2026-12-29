# Protections, compared with the old runner

**Kept**
- No way to the container program, to files of the host or to another project. One work folder and one read-only package are all that is mounted.
- No rights (`cap-drop ALL`, `no-new-privileges`), user 1000, read-only system, own process, IPC and network spaces, the AppArmor profile and the system-call filter.
- Limits for memory (no swap), processor, processes, work folder and log.
- A network without a way out. Only the gateway has one: to the hosts of the model on port 443, checked against the name in the TLS greeting, and read-only to four package registries, and to the two of Rust when the image has Rust. Private and local addresses are refused, also when a public name points to them.
- Names follow from the session, every part carries its label, and what is found is compared with what was asked. Everything is looked at before anything is removed.
- The model program's own sandbox hides the login and the report from every command it runs. Its policy belongs to the image. Without the AppArmor profile no model program starts.
- The login is handed over last, is never in a command, setting or image, and is removed from what is kept. Work that contains it is refused.
- Nothing is removed before the result is saved. An unclear answer never means gone.
- Code goes out as a bundle that is checked in a copy apart: right commit, right start, whole, within size.

**Stricter now**
- The agent's own container is compared with what was asked, too; before, only the helpers were.
- No connection to a Git server at all. The commits come as a file.
- Only the hosts of the session's own model, not of all of them.
- Without a model and without packages there is no gateway at all.
- Helpers of different sessions cannot reach each other.
- Inspectors have no tool to change files, and a file they hand in is not even read.
- One more way out, only for the iPhone tester: named actions for one simulator, at most 4 KB each, through a socket that only its own gateway sees. The model programs may start one tool server, and only the one in the image.
- Links that leave the project and links to other projects are refused.
- A report must fit how the container really ended.

**Changed**
- The AppArmor profile is a copy named `forge-box` that also lets the container program's own profile (`runc`, `crun`) send signals. Found in a real test: on Ubuntu 24.04 the old profile blocks every request to stop, so a worker could only be torn down, never asked to finish. Docker's own profile allows the same. It must be loaded on the server before the runner is used there.

**Judged once more, before the first real run**
- *The check that the model program's own sandbox works.* It is back, in another form. The old runner tried Codex before each session, and Claude only at installation, with a real request. Now `forge/service/sandbox.py` tries both without a model: a command inside the real sandbox, in a container as closed off as an agent's, looks for invented secrets and tries to change the report. First it must succeed without the sandbox, so that the proof means something. It is made for each image every 6 hours; until it passes, no agent with that image starts. A restart of Forge keeps a proof only on the same ground: the image, the code that proves, the profile, the list of system calls, Docker, the kernel's settings and the same start of the machine. When any of it differs or cannot be read, it is made again. The profile is judged by its file, because Forge's account may not ask the kernel what is loaded: whoever loads another profile under the same name as root, without changing the file, is not noticed for up to 6 hours, as before. It takes 1 to 2 seconds. Not before each session: what it depends on is the image and the machine. If somebody unloads the profile in between, containers do not start at all.
- *Claude with an API key through a proxy on the host,* which kept the key out of the container. Not carried over, so API keys are refused: Forge takes only sign-ins it can renew. **Gap:** the access key of a sign-in is in the container for as long as the session runs, also with the old runner. The program's sandbox hides it from the commands of an agent. If that sandbox fails, somebody could use the subscription for at most some hours, from anywhere, but could not renew it, sign in elsewhere or reach GitHub with it.
- *Shortening a login.* `forge/service/logins.py` does it: an agent gets no code to renew. Only one place renews, one at a time, in a container of its own without any project's code.

**Not carried over**
- *Private packages straight from Git.* The old runner offered allowed repositories to package managers. Without it such an install fails. That is less work done, not less protection.

**The program itself**
- Forge's account may use Docker, and whoever may use Docker is as good as root on that machine. It was so before. So nothing else of value belongs on that machine.
- Releases are done by programs of the owner outside the project, under an account that sees no sign-in.
- The screens listen on 127.0.0.1 and know only devices that were signed in with a link made on the server. Before, the private network's own names were trusted.
- Backups hold no sign-in.

**Known limits**
- When the tests run without a model, they run as the same user as the program that watches them, so code under test could change its own report. It could also simply pass. A report must still match how the container ended.
- The work folder lives in memory, as before.
