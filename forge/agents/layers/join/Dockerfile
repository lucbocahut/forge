# The model program on top of what the agent can do, then the runner's own files. A change in those rebuilds only this.
ARG PARENT
ARG MODEL
FROM ${MODEL} AS model
FROM ${PARENT}
COPY --link --from=model / /
COPY --link --from=inside --chmod=0644 . /opt/forge/
COPY --link --from=inside --chmod=0644 claude-policy.json /etc/claude-code/managed-settings.json
COPY --link --from=inside --chmod=0644 codex-policy.toml /etc/codex/requirements.toml
