# Documentation

Forge is being rebuilt; see the [README](../README.md) for what works now.
These pages describe the old server. They stay only while its code is still on
`main`. The complete old version, with all its documentation, is on the
[`old-forge`](https://github.com/lucbocahut/forge/tree/old-forge) branch.
Commands that start with `forge install` belong to the old client and exist only there.

Shown as Help in the old web app:

- [Getting set up](onboarding.md)
- [How an issue moves](issue-state-machine.md)
- [Workers, accounts and merging](factory-runtime.md) and the [runtime reference](factory-runtime-reference.md), with the settings for a Mac runner

Workers, builds and isolation:

- [Job environments](job-environments.md), with Apple builds and simulator tests
- [Verification outside the worker](human-verification.md)
- [Coding harness adapters](harness-adapters.md)
- [Git mirror](git-mirror.md), [package cache](package-cache.md) and [provider key proxy](provider-api-key-proxy.md)

Server:

- [Installation](installation.md) and [schema upgrades](store-migration.md)
- [Sign-in](operator-sign-in.md)
- [Interface rules](operator-ui.md) and [illustrations](assets/README.md)
