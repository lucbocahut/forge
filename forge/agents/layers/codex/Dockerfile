# The program only. A login is handed over by the runner, for one session, and is never in an image.
ARG PARENT
FROM ${PARENT} AS program
USER root
RUN npm install --global @openai/codex@0.163.0 && ln -sf ../lib/node_modules/@openai/codex/bin/codex.js /usr/local/bin/codex && codex --version
FROM scratch
COPY --from=program /usr/local/lib/node_modules/@openai /usr/local/lib/node_modules/@openai
COPY --from=program /usr/local/bin/codex /usr/local/bin/codex
