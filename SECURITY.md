# Security Policy

## Supported versions

| Version | Supported |
|---|---|
| 0.1.x | Yes (latest) |

## Reporting a vulnerability

Please use **GitHub private vulnerability reporting** via this repository's
[Security tab](https://github.com/pfrederiksen/whoop-mcp/security/advisories/new).
Do **not** open a public issue for token leaks, auth bypasses, or remote-exposure bugs.

## Credential and token handling

`whoop-mcp` handles sensitive OAuth2 credentials (`WHOOP_CLIENT_ID`, `WHOOP_CLIENT_SECRET`)
and persisted user tokens (`access_token`, `refresh_token`):

- Client credentials are read **only** from environment variables and are never written to disk.
- OAuth tokens are persisted atomically (temp file -> `fsync` -> `os.replace`) with mode `0600` inside a `0700` directory. Startup logs a warning if permissions are looser than `0600`.
- WHOOP rotates `refresh_token` on every refresh; refresh operations are guarded by both an `asyncio.Lock` and an `fcntl` advisory file lock to prevent double-refresh races.
- Logs and error messages pass through a redaction filter that scrubs `WHOOP_CLIENT_SECRET`, `MCP_AUTH_TOKEN`, `Bearer` tokens, OAuth query/body parameters (`access_token`, `refresh_token`, `code`), and email addresses. `httpx`/`httpcore` loggers are kept at `WARNING+`.
- `get_profile` returns user PII to the MCP caller only and never logs it.
- Token revocation (`DELETE /v2/user/access`) is intentionally **not** exposed as an MCP tool — it is only available via the CLI (`whoop-mcp auth revoke --yes`).

## Network exposure

The default transport is **stdio** (no listening socket). When running **streamable-http**:

- Bind to `127.0.0.1`, a LAN interface, or a Tailscale IP — never expose unauthenticated HTTP to the public internet.
- Set `MCP_AUTH_TOKEN` so `/mcp` requires `Authorization: Bearer <token>` (`/health` stays open, exact path only).
- Set `MCP_ALLOWED_HOSTS` to explicit hostnames (e.g. `whoop.example.local:*`) rather than `*`.
- Run the non-root container (`uid 10001`), keep `.env` mode `0600`, and keep `read_only: true`, `cap_drop: [ALL]`, and `no-new-privileges: true` enabled in Compose.
