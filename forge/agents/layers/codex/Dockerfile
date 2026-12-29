# The program only. A login is handed over by the runner, for one session, and is never in an image.
ARG PARENT
FROM ${PARENT} AS program
USER root
RUN npm install --global @openai/codex@0.163.0 && mkdir -p /out/usr/local/bin /out/usr/local/lib/node_modules \
    && mv /usr/local/lib/node_modules/@openai /out/usr/local/lib/node_modules/ \
    && ln -s ../lib/node_modules/@openai/codex/bin/codex.js /out/usr/local/bin/codex
FROM scratch
# The whole folder: copying a link by its own name would copy the file behind it.
COPY --from=program /out/ /
