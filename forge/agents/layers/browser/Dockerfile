# Use a page as a visitor would, and take pictures of it.
ARG PARENT
FROM ${PARENT}
USER root
RUN apt-get update && apt-get install -y chromium fonts-liberation fonts-noto-color-emoji && rm -rf /var/lib/apt/lists/* \
    && npm install --global playwright-core@1.55.0 && rm -rf /root/.npm
ENV PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH=/usr/bin/chromium PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 CHROME_BIN=/usr/bin/chromium \
    NODE_PATH=/usr/local/lib/node_modules
COPY --chmod=0755 prove.cjs /opt/forge/proofs/browser
USER 1000:1000
