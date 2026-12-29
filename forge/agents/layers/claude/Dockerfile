# The program only. A login is handed over by the runner, for one session, and is never in an image.
ARG PARENT
FROM ${PARENT} AS program
USER root
RUN npm install --global @anthropic-ai/claude-code@2.1.273 && ln -sf ../lib/node_modules/@anthropic-ai/claude-code/bin/claude.exe /usr/local/bin/claude && claude --version
COPY control.py /tmp/control.py
RUN python3 /tmp/control.py && chmod -R a+rX /opt/forge/claude-control
FROM scratch
COPY --from=program /usr/local/lib/node_modules/@anthropic-ai /usr/local/lib/node_modules/@anthropic-ai
COPY --from=program /usr/local/bin/claude /usr/local/bin/claude
COPY --from=program /opt/forge/claude-control /opt/forge/claude-control
