# The model program on top of what the agent can do, then the runner's own files. A change in those rebuilds only this.
ARG PARENT
ARG MODEL
FROM ${MODEL} AS model
FROM ${PARENT} AS rules
USER root
COPY --from=inside . /rules/opt/forge/
COPY prove.sh /rules/opt/forge/proofs/program
# The rules of a model program count only when its user can read them, and may never be writable for that user.
RUN mkdir -p /rules/etc/claude-code /rules/etc/codex \
    && cp /rules/opt/forge/claude-policy.json /rules/etc/claude-code/managed-settings.json \
    && cp /rules/opt/forge/codex-policy.toml /rules/etc/codex/requirements.toml \
    && chown -R 0:0 /rules && chmod -R u=rwX,go=rX /rules && chmod 0755 /rules/opt/forge/proofs/program
FROM ${PARENT}
COPY --link --from=model / /
COPY --link --from=rules /rules/ /
