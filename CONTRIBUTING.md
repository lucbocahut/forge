# Contributing

Open an issue describing the concrete behavior you want to change. Include
synthetic examples or redacted diagnostics; never post credentials, raw private
worker output, or another repository's private source.

Changes to what the engine refuses, to the box around an agent, or to what is written
to GitHub need tests of the failures, not just of the successful path.

Run the tests with `python3 tools/run_tests.py`. Tests must not change anything on
the real GitHub. Use visibly fake credentials in fixtures.
Where a test needs a credential prefix, build the value from that prefix and
repeated placeholder characters. Keep runtime state, configuration, logs,
database files, and authentication outside version control. Describe the problem,
resulting behavior, and validation in pull requests.
