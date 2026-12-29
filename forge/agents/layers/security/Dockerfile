# Look for secrets and for packages with known holes, without internet.
ARG PARENT
FROM ${PARENT}
ARG TARGETARCH
USER root
RUN set -eu; case "$TARGETARCH" in \
      arm64) leaks=e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080; name=arm64; holes=883a9bd165b837e92a745ec87d7a307d663420009f553d1a78415a399a7d63fc;; \
      amd64) leaks=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb; name=x64; holes=57f5f728d1d2e5fe74c38e9e900d3ce707316b206360cfc3a798eb997d183b1f;; \
      *) echo "no scanners for $TARGETARCH"; exit 1;; esac; \
    /opt/forge/fetch "https://github.com/gitleaks/gitleaks/releases/download/v8.30.1/gitleaks_8.30.1_linux_$name.tar.gz" "$leaks" /tmp/leaks.tgz; \
    tar -xzf /tmp/leaks.tgz -C /usr/local/bin gitleaks; rm /tmp/leaks.tgz; \
    /opt/forge/fetch "https://github.com/google/osv-scanner/releases/download/v2.8.1/osv-scanner_linux_$TARGETARCH" "$holes" /usr/local/bin/osv-scanner; \
    chmod 0755 /usr/local/bin/gitleaks /usr/local/bin/osv-scanner
COPY --chmod=0755 prove.py /opt/forge/proofs/security
USER 1000:1000
