# Change, build and test web code.
ARG PARENT
FROM ${PARENT}
USER root
RUN apt-get update && apt-get install -y build-essential && rm -rf /var/lib/apt/lists/* \
    && npm install --global corepack@0.34.0 && COREPACK_HOME=/opt/forge/corepack corepack prepare pnpm@10.23.0 --activate \
    && corepack enable && chmod -R a+rX /opt/forge/corepack && rm -rf /root/.npm
ENV COREPACK_HOME=/opt/forge/corepack COREPACK_ENABLE_DOWNLOAD_PROMPT=0 COREPACK_ENABLE_AUTO_PIN=0
COPY --chmod=0755 prove.sh /opt/forge/proofs/web
USER 1000:1000
