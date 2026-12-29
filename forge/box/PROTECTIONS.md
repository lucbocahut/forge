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
- Links that leave the project and links to other projects are refused.
- A report must fit how the container really ended.

**Changed**
- The AppArmor profile is a copy named `forge-box` that also lets the container program's own profile (`runc`, `crun`) send signals. Found in a real test: on Ubuntu 24.04 the old profile blocks every request to stop, so a worker could only be torn down, never asked to finish. Docker's own profile allows the same. It must be loaded on the server before the runner is used there.

**Not carried over**
- *Private packages straight from Git.* The old runner offered allowed repositories to package managers. Without it such an install fails. That is less work done, not less protection.
- *Claude with an API key through a proxy on the host,* which kept the key out of the container. The gateway still has it; the runner does not switch it on. Until it does, use a sign-in, not an API key.
- *Shortening a login to one that ends soon* happens before the runner, in the function that gives it the login. **That function must do it**, or a worker gets a login that can renew itself.
- *The check that the model program's own sandbox works,* before each session. It needs the real programs in the image.

**Known limits**
- When the tests run without a model, they run as the same user as the program that watches them, so code under test could change its own report. It could also simply pass. A report must still match how the container ended.
- The work folder lives in memory, as before.
