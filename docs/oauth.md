# OAuth & Token Management

`whoop-mcp` includes a built-in OAuth2 helper CLI on the same `whoop-mcp` entry point.

## Redirect URI choices

- **Recommended (`http://localhost:8765/callback`)**: Register `http://localhost:8765/callback` in the WHOOP Developer Dashboard.
  - On a local machine, `whoop-mcp auth login` starts a one-shot local HTTP listener on `localhost:8765/callback` to capture `?code=...&state=...` automatically.
  - On a headless server or inside Docker, pass `--paste`: open the printed URL in any browser, approve access, and paste the full redirected URL from your browser's address bar (even if the browser shows a "can't connect" page for `localhost:8765`).
- **Alternative (your own HTTPS URL)**: Register an HTTPS URL you control (e.g. `https://whoop.example.local/callback`) and run `whoop-mcp auth login --redirect-uri https://whoop.example.local/callback --paste`.

## CLI commands

### Log in (one-time)

```bash
# Local machine (opens browser + one-shot localhost callback listener)
whoop-mcp auth login

# Headless / Docker (prints URL, prompts you to paste redirected URL)
docker compose exec -it whoop-mcp whoop-mcp auth login --paste
```

- Generates a random **8-character** `state` parameter (WHOOP requires length 8) and verifies it on callback to prevent CSRF.
- Exchanges the authorization code at `https://api.prod.whoop.com/oauth/oauth2/token` and writes the token file atomically with mode `0600`.
- Prints only `Saved tokens; scopes: ...; expires at ...` — never prints token values.

### Check status

```bash
whoop-mcp auth status
```

Shows whether tokens exist, their granted scopes, and the access-token expiry timestamp. Never prints tokens.

This command reads the token file only and makes no network call. WHOOP access
tokens last about an hour, so between requests it can report
`access token expired; refreshed automatically on next request`. That is normal:
the next API call refreshes and saves new tokens. Run `whoop-mcp auth refresh` to
refresh now, or call the `auth_status` MCP tool, which refreshes an expired token
first by default.

### Force refresh

```bash
whoop-mcp auth refresh
```

Forces an immediate refresh-token exchange and persists the rotated tokens atomically.

### Revoke access (CLI-only)

```bash
whoop-mcp auth revoke --yes
```

Calls `DELETE /v2/user/access` on WHOOP and deletes the local token file. Intentionally **not** exposed as an MCP tool.

## Token rotation, locking, and atomic persistence

WHOOP **rotates** `refresh_token` on every refresh and immediately invalidates the old refresh token. To keep your token file safe:

- **Atomic writes**: Every save writes to a temporary file in the same directory with mode `0600`, calls `fsync`, and atomically swaps it into place with `os.replace`.
- **Refresh locking**: Refresh calls are guarded by both an in-process `asyncio.Lock` and an advisory `fcntl` file lock. After acquiring both locks, `whoop-mcp` re-reads the token file so concurrent requests never double-refresh.
- **Proactive + reactive refresh**: A valid access token is reused until ~60 seconds before expiry, then refreshed once and saved; on an unexpected `401` the client refreshes once and retries once.
- **What is saved on refresh**: the new access token, its expiry, the rotated refresh token, and `obtained_at` (issue time). If WHOOP ever omits `refresh_token` or `scope` from a refresh response, the previous values are kept rather than failing.
- **Token file format**: `access_token`, `refresh_token`, `expires_at` (Unix seconds), `scope`, `token_type`, and since 0.2.1 the optional `obtained_at`. Older files load unchanged, and older versions ignore `obtained_at`, so no migration is needed in either direction.
- **When refresh fails**: If a refresh token is revoked or invalidated (`invalid_grant`), re-run `whoop-mcp auth login` (or `docker compose exec -it whoop-mcp whoop-mcp auth login --paste`).
