# Changelog

All notable changes to this project are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] — 2026-12-09

### Added

- Initial release of `whoop-mcp`, a self-hosted, read-only MCP server for the WHOOP Developer API v2.
- 13 read-only MCP tools (`list_recoveries`, `list_cycles`, `list_sleeps`, `list_workouts`, `get_cycle`, `get_sleep`, `get_workout`, `get_cycle_sleep`, `get_cycle_recovery`, `get_latest_recovery`, `get_profile`, `get_body_measurements`, `auth_status`) with `readOnlyHint=True` and `openWorldHint=True`.
- OAuth2 token store with atomic `0600` persistence, `asyncio` + `fcntl` refresh locking, proactive refresh ~60s before expiry, and single-retry on `401`.
- Built-in CLI subcommands: `whoop-mcp auth login` (local callback + `--paste` headless mode), `status`, `refresh`, and `revoke --yes`.
- Streamable-HTTP and stdio transports, `/health` liveness endpoint, optional `MCP_AUTH_TOKEN` bearer middleware, `MCP_ALLOWED_HOSTS` DNS-rebinding protection, and secret/PII log redaction.
- Dockerfile (`python:3.13-slim`, non-root uid `10001`), `docker-compose.yml`, and full documentation under `docs/`.
