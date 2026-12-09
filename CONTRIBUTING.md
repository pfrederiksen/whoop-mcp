# Contributing

Thanks for helping improve `whoop-mcp`. Small, focused PRs are welcome.

Development setup, tests, lint, and project layout are documented in **[docs/development.md](docs/development.md)**.

```bash
git clone https://github.com/pfrederiksen/whoop-mcp.git
cd whoop-mcp
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pytest -q
ruff check src tests
```

Requires Python 3.11+. Never commit real `WHOOP_CLIENT_ID`, `WHOOP_CLIENT_SECRET`, `MCP_AUTH_TOKEN`, or `tokens.json` files.
