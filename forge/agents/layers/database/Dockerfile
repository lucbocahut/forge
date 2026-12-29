# Databases that live inside one agent's own space and disappear with it.
ARG PARENT
FROM mongo:8.0@sha256:4968f22d0c6c10ef29952f3e807f62872ba22b3312f25803564fbfc08255efc2 AS mongodb
FROM ${PARENT}
USER root
RUN apt-get update && apt-get install -y postgresql redis-server \
      libcurl4 libssl3 libsnappy1v5 liblzma5 libzstd1 libsasl2-2 \
    && rm -rf /var/lib/apt/lists/* \
    && for name in initdb postgres psql; do ln -sf /usr/lib/postgresql/*/bin/$name /usr/local/bin/$name; done
COPY --from=mongodb /usr/bin/mongod /usr/bin/mongod
RUN mongod --version > /dev/null
COPY --chmod=0755 with-database.py /usr/local/bin/with-database
COPY --chmod=0755 prove.sh /opt/forge/proofs/database
USER 1000:1000
