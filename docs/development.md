# Development

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

Or with `uv`:

```bash
uv venv
uv pip install -e ".[dev]"
```

## Running tests and lint

All unit tests are mocked with `respx` and make no live network calls:

```bash
pytest -q
ruff check src tests
```

## Project layout

```text
src/whoop_mcp/
  __init__.py    # Package version
  auth.py        # Optional HTTP BearerAuthMiddleware
  client.py      # Async WHOOP API v2 client, refresh locking, retries, pagination
  oauth.py       # OAuth2 helper CLI (login, status, refresh, revoke)
  redact.py      # Secret and PII redaction filter
  server.py      # MCPServer, 13 read-only tools, /health, CLI entry point
  tokens.py      # Atomic 0600 token persistence + fcntl lock
tests/
  conftest.py
  test_auth.py
  test_client.py
  test_oauth.py
  test_redact.py
  test_server.py
```

## Project layout note

`src/whoop_mcp/metrics.py` holds the dependency-free Prometheus registry used by
`GET /metrics` (see [metrics.md](metrics.md)).
