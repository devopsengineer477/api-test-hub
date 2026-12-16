# Hardened sandbox image for Bruno JS execution (see src/ath/bruno/js_sandbox.py).
# Only the Node runner is added. The container is started with --network none,
# a read-only root filesystem, no capabilities and a non-root user at run time.
FROM docker.io/library/node:20-alpine
COPY sandbox_runner.js /opt/ath/sandbox_runner.js
