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
| `simulation/` | A made-up world in which the new parts are tried out |
| `forge/`, everything else | The old server, which leaves piece by piece. It cannot be installed from here |
| `forge_client/` | One file of shared checks that the old server still uses |
| `ui/` | What is left of the old web app (Nuxt): sign-in and repository settings. The new screens will be built here |
| `deploy/` | The old worker image and its isolation policies |
| `docs/` | [Documentation](docs/README.md) of the old code that is still here |
| `tests/` | Tests of everything above |

Open issues say what is being built.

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
