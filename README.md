<p align="center">
  <img src="docs/assets/header.png" alt="whoop-mcp" width="100%" />
</p>

<p align="center"><em>Ask your AI about your WHOOP recovery, HRV, sleep, strain, and workouts — self-hosted and read-only via MCP.</em></p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="MIT License" /></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.11%2B-blue.svg" alt="Python 3.11+" /></a>
  <a href="https://modelcontextprotocol.io"><img src="https://img.shields.io/badge/MCP-compatible-green.svg" alt="MCP compatible" /></a>
  <a href="docs/deployment.md"><img src="https://img.shields.io/badge/docker-ready-2496ED.svg" alt="Docker ready" /></a>
</p>

# whoop-mcp

Self-hosted, **read-only** [MCP](https://modelcontextprotocol.io) server for the [WHOOP Developer API v2](https://developer.whoop.com). Connect Claude, Cursor, or any MCP client to your own WHOOP data — recovery, HRV, sleep stages, physiological cycles, workouts, and body measurements — while keeping your OAuth credentials and tokens on your own machine.

> **Disclaimer:** `whoop-mcp` is an independent, community-maintained project and is not affiliated with, endorsed by, or supported by WHOOP, Inc.

## Features

- **13 read-only MCP tools** — all annotated with `readOnlyHint=True` and `openWorldHint=True`
- **OAuth2 with automatic rotating refresh tokens** — atomic `0600` persistence, `asyncio` + `fcntl` file locking to prevent double-refresh, proactive refresh ~60s before expiry, and single-retry on `401`
- **Built-in OAuth helper CLI** — `whoop-mcp auth login` (localhost callback or `--paste` for headless/Docker), `status`, `refresh`, and `revoke` (CLI-only)
- **Resilient HTTP client** — respects `Retry-After` on `429` and uses exponential backoff with jitter on `5xx`/timeouts
- **stdio** (Claude Desktop / Cursor) or **streamable-HTTP** (Docker / LAN / Tailscale) with optional `MCP_AUTH_TOKEN` bearer auth and `MCP_ALLOWED_HOSTS` DNS-rebinding protection
- **Secret- & PII-safe logging** — tokens, client secrets, auth codes, and emails are redacted from logs and errors ([SECURITY.md](SECURITY.md))
- **Prometheus metrics** — `GET /metrics` on the same port as `/mcp` (no auth; LAN/tailnet only) for VictoriaMetrics/Prometheus scrapes ([docs/metrics.md](docs/metrics.md))

## Quick start

1. **Create a WHOOP Developer App** at [developer-dashboard.whoop.com](https://developer-dashboard.whoop.com) — see [docs/setup.md](docs/setup.md).
2. **Install**:
   ```bash
   python -m venv .venv
   source .venv/bin/activate
   pip install -e .
   ```
3. **Configure & authenticate**:
   ```bash
   export WHOOP_CLIENT_ID="your-client-id"
   export WHOOP_CLIENT_SECRET="your-client-secret"
   whoop-mcp auth login
   ```
4. **Run** (stdio by default, or streamable-HTTP via Docker):
   ```bash
   whoop-mcp
   ```

## MCP tools

| Tool | Description |
|---|---|
| `list_recoveries` | Paginated recovery records (score, HRV, RHR, SpO2, skin temp) |
| `list_cycles` | Paginated physiological cycles (strain, kilojoule, heart rate) |
| `list_sleeps` | Paginated sleep records (stages, efficiency, respiratory rate) |
| `list_workouts` | Paginated workouts (`sport_name`, strain, HR zone durations) |
| `get_cycle` | Single cycle by ID; accepts negative or >2^31 IDs (`404` returns graceful not-found) |
| `get_sleep` | Single sleep by ID (`404` returns graceful not-found) |
| `get_workout` | Single workout by ID (`404` returns graceful not-found) |
| `get_cycle_sleep` | Sleep associated with a cycle ID |
| `get_cycle_recovery` | Recovery associated with a cycle ID |
| `get_latest_recovery` | Compact summary of the most recent `SCORED` recovery |
| `get_profile` | Basic user profile (returned to caller only, never logged) |
| `get_body_measurements` | Height, weight, and max heart rate |
| `auth_status` | Token presence, granted scopes, and live access-token expiry (refreshes an expired token first; never token values) |

See [docs/tools.md](docs/tools.md) for full arguments and example outputs.

## Documentation

- [Setup (WHOOP Developer App)](docs/setup.md) — registering an app and obtaining Client ID/Secret
- [OAuth & Token Management](docs/oauth.md) — login flow, paste mode, rotation, locking, and revoke
- [Deployment (Docker, Tailscale & LAN)](docs/deployment.md) — Compose, bearer auth, host allowlists, backups
- [Tools Reference](docs/tools.md) — every tool, parameter, and sample response
- [Metrics](docs/metrics.md) — Prometheus `/metrics` endpoint, metric list, scrape config
- [Troubleshooting](docs/troubleshooting.md) — `401`/`invalid_grant`, `421`, `429`, empty ranges, permissions
- [Development](docs/development.md) — local setup, testing, and linting

## License

[MIT](LICENSE) — Copyright (c) 2026 Paul Frederiksen.
