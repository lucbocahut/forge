# Resize pictures and compare them.
ARG PARENT
FROM ${PARENT}
USER root
RUN apt-get update && apt-get install -y python3-pil && rm -rf /var/lib/apt/lists/*
COPY --chmod=0755 prove.py /opt/forge/proofs/images
USER 1000:1000
