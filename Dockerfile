# Worker Agent starter image.
#
# Build:   docker build -t <your-registry>/worker-agent:latest .
# Publish: docker push  <your-registry>/worker-agent:latest
# Then reference that image from a Harness Agent definition (see examples/).
#
# The image bundles the Harness MCP server (`harness-mcp-v2`) so the agent has
# no runtime network fetch and works even where `npx` cannot reach npm. If you
# prefer to fetch it at runtime instead, delete the Node/npm lines and the agent
# falls back to `npx -y harness-mcp-v2 stdio` automatically.

FROM python:3.12-slim

# --- Node + Harness MCP server (harness-mcp-v2) ---------------------------
# harness-mcp-v2 is distributed on npm and speaks stdio; the agent launches it
# as a subprocess and talks to it over the MCP protocol.
RUN apt-get update \
    && apt-get install -y --no-install-recommends nodejs npm ca-certificates \
    && npm install -g harness-mcp-v2 \
    && apt-get purge -y npm \
    && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python deps first for better layer caching.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY agent/ ./agent/

# Run as a non-root user — good hygiene for CI containers.
RUN useradd --create-home --uid 1000 agent && chown -R agent:agent /app
USER agent

# Harness invokes the container's entrypoint; PLUGIN_* env carries the inputs.
ENTRYPOINT ["python", "/app/agent/main.py"]
