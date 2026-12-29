# Only for tests of the runner. The images agents run in are made elsewhere.
FROM python:3.12-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/* && mkdir /work && chown 1000:1000 /work
COPY forge/box/inside/ tests/box/fake.py /opt/forge/
# So that the gateway's real rules can be tried with a program that has no login.
COPY tests/box/fake.py /opt/forge/claude.py
RUN chmod -R u=rwX,go=rX /opt/forge
