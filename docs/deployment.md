# Deployment (Docker, Tailscale & LAN)

`whoop-mcp` runs over **stdio** by default, or **streamable-HTTP** for Docker, LAN, and Tailscale deployments.

## Docker Compose (recommended for self-hosting)

The included `docker-compose.yml` binds to `127.0.0.1:8001` (mapping to port `8000` inside the container, so it can sit alongside `birdweather-mcp` on `8000`).

1. **Create `.env` (mode `600`)**:
   ```bash
   cp .env.example .env
   chmod 600 .env
   ```
   Fill in `WHOOP_CLIENT_ID`, `WHOOP_CLIENT_SECRET`, a strong random `MCP_AUTH_TOKEN`, and `MCP_ALLOWED_HOSTS` (e.g. `whoop.example.local:*`).

2. **Create the data directory owned by uid `10001`**:
   ```bash
   mkdir -p data
   sudo chown 10001:10001 data
   chmod 700 data
   ```

3. **Build and start**:
   ```bash
   docker compose up -d --build
   ```

4. **Authenticate once using `--paste`**:
   ```bash
   docker compose exec -it whoop-mcp whoop-mcp auth login --paste
   ```

5. **Verify health** (no upstream WHOOP call):
   ```bash
   curl -s http://127.0.0.1:8001/health
   # {"status":"ok","version":"0.2.0"}
   ```

## Connector URL & bearer auth

When `MCP_AUTH_TOKEN` is set, `/mcp` requires `Authorization: Bearer <token>` while `/health` remains open for container healthchecks.

Your MCP client connector URL has the shape:

```text
http://whoop.example.local:8001/mcp
# or behind a TLS reverse proxy / Tailscale Serve:
https://whoop.example.local/mcp
```

## Host allowlisting (`MCP_ALLOWED_HOSTS`)

By default, DNS-rebinding protection only allows loopback `Host` headers (`127.0.0.1:*`, `localhost:*`, `[::1]:*`). When clients connect via a LAN or Tailscale MagicDNS name, add it to `MCP_ALLOWED_HOSTS`:

```dotenv
MCP_ALLOWED_HOSTS=whoop.example.local:*
```

Avoid `MCP_ALLOWED_HOSTS=*` unless you are on a fully trusted network and have `MCP_AUTH_TOKEN` set.

## Backups, updates, and rollback

- **Backups**: Back up `./data/tokens.json` (mode `0600`) with your encrypted server backups. Note that because WHOOP rotates refresh tokens, restoring an older `tokens.json` after a refresh will require re-running `whoop-mcp auth login`.
- **Updating with rollback**: Tag the current working image before rebuilding so you can roll back immediately if needed:
  ```bash
  docker tag whoop-mcp-whoop-mcp:latest whoop-mcp:previous
  git pull
  docker compose up -d --build
  ```

## Metrics

`GET /metrics` on the same port serves Prometheus text exposition with no auth,
like `/health`. See [docs/metrics.md](metrics.md) for the metric list, label
rules, and a sample VictoriaMetrics/Prometheus scrape config.

## Host-specific compose overrides

To pin the image tag, set a logging driver, or point the data volume elsewhere
without modifying the tracked `docker-compose.yml`, copy the example override:

```bash
cp docker-compose.override.example.yml docker-compose.override.yml
```

Docker Compose merges `docker-compose.override.yml` automatically. That file is
git-ignored, so host-specific settings never appear as local changes in the
checkout.
