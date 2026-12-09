"""Tests for BearerAuthMiddleware."""

from __future__ import annotations

from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from whoop_mcp.auth import BearerAuthMiddleware, extract_bearer_token, tokens_match


def _make_app(expected_token: str | None) -> BearerAuthMiddleware:
    async def health(_request):
        return JSONResponse({"status": "ok"})

    async def mcp_endpoint(_request):
        return JSONResponse({"ok": True})

    app = Starlette(
        routes=[
            Route("/health", health),
            Route("/mcp", mcp_endpoint),
        ]
    )
    return BearerAuthMiddleware(app, expected_token=expected_token)


def test_extract_bearer_token() -> None:
    assert extract_bearer_token("Bearer abc123") == "abc123"
    assert extract_bearer_token("bearer   xyz ") == "xyz"
    assert extract_bearer_token("Basic abc") is None
    assert extract_bearer_token(None) is None


def test_tokens_match() -> None:
    assert tokens_match("same", "same") is True
    assert tokens_match("same", "diff") is False
    assert tokens_match("short", "longer-token") is False


def test_middleware_passes_when_no_token_configured() -> None:
    client = TestClient(_make_app(None))
    assert client.get("/mcp").status_code == 200
    assert client.get("/health").status_code == 200


def test_middleware_gates_mcp_but_keeps_health_open() -> None:
    client = TestClient(_make_app("expected-secret"))
    assert client.get("/health").status_code == 200
    assert client.get("/mcp").status_code == 401
    assert client.get("/mcp", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert (
        client.get("/mcp", headers={"Authorization": "Bearer expected-secret"}).status_code
        == 200
    )
