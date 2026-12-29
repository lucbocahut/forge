# The program only. A login is handed over by the runner, for one session, and is never in an image.
ARG PARENT
FROM ${PARENT} AS program
USER root
COPY control.py /tmp/control.py
RUN npm install --global @anthropic-ai/claude-code@2.1.273 && mkdir -p /out/usr/local/bin /out/usr/local/lib/node_modules /out/opt/forge \
    && mv /usr/local/lib/node_modules/@anthropic-ai /out/usr/local/lib/node_modules/ \
    && ln -s ../lib/node_modules/@anthropic-ai/claude-code/bin/claude.exe /out/usr/local/bin/claude \
    && python3 /tmp/control.py && mv /opt/forge/claude-control /out/opt/forge/ && chmod -R a+rX /out/opt/forge/claude-control
FROM scratch
# The whole folder: copying a link by its own name would copy the file behind it.
COPY --from=program /out/ /
