# Security

## Report a vulnerability

Report vulnerabilities privately through GitHub: open the repository's
**Security** tab and choose **Report a vulnerability**, or go directly to
[the private report form](https://github.com/lucbocahut/forge/security/advisories/new).
Do not open a public issue for a vulnerability.

Do not publish exploit details, credentials, private source or raw worker output.
A private report should identify the affected Forge revision, impact and minimal
reproduction. Use synthetic data and redact credentials.

## What to expect now

Forge is being rebuilt and cannot be installed yet. The parts on `main` are tested
on their own, but no complete installation has been tested. Do not rely on them to
protect anything.

The previous version is on the
[`old-forge`](https://github.com/lucbocahut/forge/tree/old-forge) branch, with
[its own security description](https://github.com/lucbocahut/forge/blob/old-forge/SECURITY.md).
It is no longer developed.

## How the new parts are meant to protect

- **Agents work in containers.** They share the kernel of the host, so this is not the
  separation a virtual machine gives. The host, its container program and its
  administrators are trusted. [What protects the box, and its known limits](forge/box/PROTECTIONS.md).
- **Agents get no GitHub login and no connection to a Git server.** Commits go in and
  come out as files. Only `forge/github`, outside the container, writes to GitHub.
- **Agents do get the login of their model.** The model program's own sandbox hides it
  from the commands it runs. An allowed service can still receive what an agent sends.
- **The screens** listen on the server itself only. A phone reaches them through something private in front, and
  only after it was signed in with a link made on the server.
