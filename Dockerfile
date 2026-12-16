# Multi-arch friendly: python:3.13-slim publishes linux/amd64 and linux/arm64.
# Primary target: linux/amd64.
# Build locally:
#   docker build -t whoop-mcp:local .
# Build for arm64 (e.g. Raspberry Pi / Apple Silicon / Synology):
#   docker buildx build --platform linux/arm64 -t whoop-mcp:local --load .
# Multi-platform (registry push):
#   docker buildx build --platform linux/amd64,linux/arm64 -t you/whoop-mcp:latest --push .

FROM python:3.15-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY src ./src

RUN pip install --no-cache-dir . \
    && useradd -r -u 10001 app \
    && mkdir -p /data \
    && chown 10001:10001 /data \
    && chmod 0700 /data

VOLUME ["/data"]

USER app

ENV MCP_TRANSPORT=stdio \
    WHOOP_TOKEN_FILE=/data/tokens.json
# Required for OAuth / token refresh: WHOOP_CLIENT_ID, WHOOP_CLIENT_SECRET (never logged)
# Optional: MCP_AUTH_TOKEN for HTTP bearer auth (never logged)
# Do not bake secrets into the image — pass them at runtime.

EXPOSE 8000

# Passes immediately for stdio; GET /health for HTTP transports (no upstream call).
# Compose also defines a healthcheck — see docker-compose.yml.
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import os,sys,urllib.request; t=os.environ.get('MCP_TRANSPORT','stdio'); sys.exit(0) if t in ('stdio','') else urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('MCP_PORT','8000'), timeout=2)"

ENTRYPOINT ["whoop-mcp"]
CMD []
