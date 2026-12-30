# Port numbers

Everything listens on 127.0.0.1 only, or inside an agent's own network. **Before you try something by hand, take a number from "Free for trials", never one that the running Forge has.** Through its tunnel, a number of the Forge in the virtual machine is taken on the Mac too.

| Number | Who listens | Where | To change it |
|---|---|---|---|
| 8790 | The screens | Forge's machine | `[screens] port`, `--port` |
| 8791 | The screens, through a tunnel | the Mac | the tunnel's own line |
| 8792 | The Mac's door: phones and workshops | Forge's machine, and the Mac through the tunnel | `[phone] port`, and `port` in the project's steps |
| 8793 | The battery reader's door | Forge's machine, and the Mac through the tunnel | `[power] port` |
| 8081 | Packages | inside an agent's network (`forge-registry`) | fixed |
| 8082 | The model | inside an agent's network (`forge-egress`) | fixed |
| 8083 | The iPhone or the Mac of this session | inside an agent's network (`forge-egress`) | fixed |
| 8797 to 8799 | Nobody: **free for trials** | | |

- In a workshop's job, and in every test, the system picks a free number itself. New things that only one program has to find should do the same.
- Two trials at once share these three numbers, so look first: `lsof -nP -iTCP:8797 -sTCP:LISTEN`.
- Whoever adds a fixed number adds it here.
