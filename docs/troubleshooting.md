# Troubleshooting

## `401 Unauthorized` or `invalid_grant` on refresh

WHOOP rotates refresh tokens on every refresh and invalidates the previous one. If a refresh token was revoked, expired, or overwritten by restoring an old backup, re-authenticate:

```bash
whoop-mcp auth login
# or in Docker:
docker compose exec -it whoop-mcp whoop-mcp auth login --paste
```

## `auth_status` says `expired: true` but data still works

Access tokens last about an hour and are refreshed on the next request, so the
stored token can be expired while everything works. Before 0.2.1 the
`auth_status` tool only read the file. From 0.2.1 it refreshes first by default
and reports the real expiry; if it returns `refresh_error`, re-authenticate.

## Negative cycle IDs

WHOOP returns cycle IDs as signed 32-bit integers, so cycles created after the
sequence passed 2^31 have negative IDs (for example `-2145071481`). They are
valid: pass them to `get_cycle`, `get_cycle_sleep`, and `get_cycle_recovery`
exactly as returned. See [Tools: cycle IDs above 2^31](tools.md#cycle-ids-above-231-negative-cycle-ids).

## `421 Invalid Host header` (streamable-HTTP)

DNS-rebinding protection rejects unknown `Host` headers by default. Add your LAN or Tailscale MagicDNS hostname to `MCP_ALLOWED_HOSTS`:

```dotenv
MCP_ALLOWED_HOSTS=whoop.example.local:*
```

Then restart the container (`docker compose up -d`).

## `429 Too Many Requests`

`whoop-mcp` automatically retries `429` responses honoring the `Retry-After` header (and retries `5xx`/timeouts with exponential backoff + jitter up to `WHOOP_MAX_RETRIES`, default `5`). If you frequently hit rate limits, reduce `all_pages` date ranges or increase `WHOOP_MAX_RETRIES`.

## Empty results (`records: []`)

Empty results are returned with a `note` instead of an error. Common causes:
- The WHOOP strap was not worn during the requested date range.
- `start` and `end` are in UTC — date-only strings like `2026-12-09` mean `2026-12-09T00:00:00Z`.

## `PENDING_SCORE` or `UNSCORABLE`

WHOOP marks records as `PENDING_SCORE` while still processing or `UNSCORABLE` if insufficient sensor data was recorded. `get_latest_recovery` skips `PENDING_SCORE` / `UNSCORABLE` entries and returns the most recent `SCORED` recovery (or `found: false` with null fields if none is scored).

## Token file permission warning

At startup, `whoop-mcp` logs a warning if the token file has group or world permissions (anything looser than `0600`). Fix it with:

```bash
chmod 600 ~/.config/whoop-mcp/tokens.json
# or for Docker bind mount:
sudo chown 10001:10001 data && chmod 700 data && chmod 600 data/tokens.json
```

## `/metrics` returns `404`

Metrics are served only on the HTTP transports (`MCP_TRANSPORT=streamable-http`
or `sse`), at the same port as `/mcp`. Check the version with `/health`; metrics
were added in `0.2.0`.
