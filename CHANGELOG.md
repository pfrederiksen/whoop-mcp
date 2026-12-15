# Changelog

All notable changes to this project are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.2.1] — 2026-12-15

### Fixed

- `auth_status` reported `expired: true` with a days-old `expires_at` while data
  calls kept working. The tool only read the token file, and the stored access
  token is routinely expired between requests (each data call refreshes it). The
  MCP tool now refreshes an expired access token first (new `refresh_if_expired`
  parameter, default `true`) and reports the real current expiry, or a redacted
  `refresh_error` if the refresh token is no longer valid.
- Cycle IDs past 2^31: WHOOP serializes cycle IDs as signed 32-bit integers, so
  new cycles come back negative (for example `-2145071481` for `2149895815`).
  `get_cycle`, `get_cycle_sleep`, and `get_cycle_recovery` now retry once with the
  other 32-bit spelling after a `404`, so either form works (WHOOP's recovery
  endpoint only accepts the negative one).
- A refresh response without `refresh_token` or `scope` now keeps the previous
  values instead of failing.

### Changed

- ID tool arguments (`cycle_id`, `sleep_id`, `workout_id`) accept a string or an
  integer of any size and are handled as strings, never narrowed.
- `auth_status` adds `expires_in_seconds`, `obtained_at`, `auto_refresh`, and
  `refreshed`. The token file gains an optional `obtained_at` field; older files
  load unchanged and no migration is needed.
- `whoop-mcp auth status` explains that an expired access token refreshes on the
  next request.

## [0.2.0] — 2026-12-10

### Added

- Prometheus text exposition at `GET /metrics` on the same port as `/mcp`:
  `whoop_mcp_tool_calls_total{tool,outcome}`, `whoop_mcp_tool_call_duration_seconds{tool}` (histogram),
  `whoop_mcp_api_errors_total{status}`, `whoop_mcp_api_rate_limited_total`,
  `whoop_mcp_token_refreshes_total`, `whoop_mcp_token_refresh_failures_total`,
  `whoop_mcp_last_successful_fetch_timestamp_seconds`, and `whoop_mcp_build_info{version}`.
  No new runtime dependencies (minimal hand-rolled exposition).
- `/metrics` bypasses `MCP_AUTH_TOKEN` like `/health` and is not subject to the `MCP_ALLOWED_HOSTS` check.
- `docker-compose.override.example.yml` for a pinned image tag, the `local` logging driver, and the data path; `docker-compose.override.yml` is now git-ignored.
- Metrics guide: [docs/metrics.md](docs/metrics.md), including a sample scrape config.

## [0.1.0] — 2026-12-09

### Added

- Initial release of `whoop-mcp`, a self-hosted, read-only MCP server for the WHOOP Developer API v2.
- 13 read-only MCP tools (`list_recoveries`, `list_cycles`, `list_sleeps`, `list_workouts`, `get_cycle`, `get_sleep`, `get_workout`, `get_cycle_sleep`, `get_cycle_recovery`, `get_latest_recovery`, `get_profile`, `get_body_measurements`, `auth_status`) with `readOnlyHint=True` and `openWorldHint=True`.
- OAuth2 token store with atomic `0600` persistence, `asyncio` + `fcntl` refresh locking, proactive refresh ~60s before expiry, and single-retry on `401`.
- Built-in CLI subcommands: `whoop-mcp auth login` (local callback + `--paste` headless mode), `status`, `refresh`, and `revoke --yes`.
- Streamable-HTTP and stdio transports, `/health` liveness endpoint, optional `MCP_AUTH_TOKEN` bearer middleware, `MCP_ALLOWED_HOSTS` DNS-rebinding protection, and secret/PII log redaction.
- Dockerfile (`python:3.13-slim`, non-root uid `10001`), `docker-compose.yml`, and full documentation under `docs/`.
