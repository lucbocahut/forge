# Forge

Forge turns GitHub issues into pull requests, with independent code review and
security audit before merge.

**Forge is being rebuilt and has done no real work from `main` yet.** The parts below are
joined in one program that can be installed ([how](docs/install.md)). It was tested from an
issue to a merged pull request with an invented GitHub and an invented model, and real containers.

The previous version, with its installer, command line client and documentation, is
on the [`old-forge`](https://github.com/lucbocahut/forge/tree/old-forge) branch.
It is no longer developed.

## What is here

| Directory | What it does |
| --- | --- |
| `forge/engine` | Decides what happens next ([more](docs/engine.md)) |
| `forge/agents` | Describes the agents and builds the images they work in |
| `forge/box` | Runs one agent in a locked container ([what protects it](forge/box/PROTECTIONS.md)) |
| `forge/github` | Sees what happens on GitHub and does there what the engine decided ([more](docs/github.md)) |
| `forge/mac` | Reads what a Mac build says about a commit ([more](docs/mac.md)), and lets an inspector use its app ([more](docs/phone.md)). A builder can build, test and look at its app there while it works ([more](docs/workshop.md)). `reader.py` tells Forge about the battery ([more](docs/power.md)) |
| `forge/machines` | Knows the room on each machine and who can start where |
| `forge/web` | The screens |
| `forge/service` | Joins all of this in one program on a server ([more](docs/service.md)) |
| `install/` | Puts it on a server |
| `simulation/` | A made-up world in which the engine is tried out |
| `tests/` | Tests of everything above |

Open issues say what is being built.

## See the new screens

An invented day, with the real engine and simulated agents. It needs Python 3.10 or newer, and nothing else:

```sh
python3 -m forge.web --simulate
```

Open the address it prints. You can answer questions, stop and start projects, and give jobs. Nothing real happens, and only this computer can open the page.

## Development

The Python code uses only the standard library:

```sh
python3 tools/run_tests.py             # everything, side by side
python3 -m unittest tests.test_engine  # one file
```

All tests use made-up data and change nothing on GitHub. GitHub runs them on every
pull request, together with a scan for secrets.

Read [CONTRIBUTING.md](CONTRIBUTING.md) before contributing and
[SECURITY.md](SECURITY.md) for reporting a vulnerability.

## License

MIT. See [LICENSE](LICENSE).
