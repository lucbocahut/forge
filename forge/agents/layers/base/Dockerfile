# Every agent stands on this. Exact base image, and system packages as they were on one day.
# That day must be later than the base image, or its packages are newer than those they need.
FROM node:24-trixie-slim@sha256:fc3d17e5f2086c620cceb5410af6a7b1e44e6e3079865fbd991101784c896fe6
RUN rm -f /etc/apt/sources.list.d/* \
    && printf 'deb [check-valid-until=no] http://snapshot.debian.org/archive/%s\n' \
         'debian/20261228T000000Z trixie main' 'debian/20261228T000000Z trixie-updates main' \
         'debian-security/20261228T000000Z trixie-security main' > /etc/apt/sources.list \
    && printf 'Acquire::Retries "5";\nAPT::Install-Recommends "false";\n' > /etc/apt/apt.conf.d/80agents \
    && apt-get update && apt-get install -y git ca-certificates ripgrep python3 bubblewrap socat \
    && rm -rf /var/lib/apt/lists/* && ln -s /usr/bin/python3 /usr/local/bin/python3 \
    && mkdir -p /opt/forge/claude-tools && mv /usr/bin/bwrap /opt/forge/claude-tools/bwrap && install -d -o 1000 -g 1000 /work
COPY --chmod=0755 fetch.py /opt/forge/fetch
COPY --chmod=0755 prove-code.sh /opt/forge/proofs/code
USER 1000:1000
WORKDIR /work
