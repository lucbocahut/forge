# Forge

Forge turns GitHub issues into pull requests, with independent code review and
security audit before merge.

**Forge is being rebuilt, and there is nothing to install from `main` right now.**
New, small parts are added step by step, and old code is removed as they replace it.
A new installer will follow ([#54](https://github.com/lucbocahut/forge/issues/54)).

The complete previous version, with its installer, command line client and
documentation, is on the [`old-forge`](https://github.com/lucbocahut/forge/tree/old-forge)
branch. It is no longer developed.

## What is here

| Directory | What it is |
| --- | --- |
| `forge/engine`, `forge/agents`, `forge/box`, `forge/github`, `forge/machines` | The new Forge, not yet joined together: what happens next, who does it, the locked room it happens in, GitHub, and room on each machine |
| `forge/web` | The new screens, for the person at this computer |
| `simulation/` | A made-up world in which the new parts are tried out |
| `forge/`, everything else | The old server, which leaves piece by piece. It cannot be installed from here |
| `forge_client/` | One file of shared checks that the old server still uses |
| `ui/` | What is left of the old web app (Nuxt): sign-in and repository settings. |
| `deploy/` | The old worker image and its isolation policies |
| `docs/` | [Documentation](docs/README.md) of the old code that is still here |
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
python3 -m unittest tests.test_store_db  # one file
```

The web app has unit tests and browser tests; see [`ui/README.md`](ui/README.md):

```sh
cd ui && npm ci && npm test && npm run test:e2e
```

All tests use made-up data and change nothing on GitHub. GitHub runs them on every
pull request, together with a scan for secrets.

Read [CONTRIBUTING.md](CONTRIBUTING.md) before contributing and
[SECURITY.md](SECURITY.md) for reporting a vulnerability.

## License

MIT. See [LICENSE](LICENSE).
