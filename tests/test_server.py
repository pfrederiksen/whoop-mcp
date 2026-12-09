"""Tests for MCP server: /health, tool registration, annotations, security, permissions."""

from __future__ import annotations

import logging
import os

import pytest
from starlette.testclient import TestClient

from whoop_mcp import __version__
from whoop_mcp.server import mcp, transport_security_from_env
from whoop_mcp.tokens import TokenData, TokenStore

EXPECTED_TOOLS = {
    "list_recoveries",
    "list_cycles",
    "list_sleeps",
    "list_workouts",
    "get_cycle",
    "get_sleep",
    "get_workout",
    "get_cycle_sleep",
    "get_cycle_recovery",
    "get_latest_recovery",
    "get_profile",
    "get_body_measurements",
    "auth_status",
}


def test_health_endpoint_returns_ok_with_no_upstream_call() -> None:
    app = mcp.streamable_http_app()
    client = TestClient(app)
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "version": __version__}


def test_all_tools_registered_and_annotated_read_only() -> None:
    tools = mcp._tool_manager.list_tools()
    names = {t.name for t in tools}
    assert names == EXPECTED_TOOLS
    assert "revoke" not in names
    assert "revoke_access" not in names
    for tool in tools:
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.open_world_hint is True
        dumped = tool.annotations.model_dump(by_alias=True)
        assert dumped["readOnlyHint"] is True
        assert dumped["openWorldHint"] is True


async def test_unknown_tool_argument_rejected() -> None:
    result = await mcp.call_tool("list_recoveries", {"bogus_arg": 123})
    assert result.is_error is True
    assert "Unknown argument" in result.content[0].text


def test_transport_security_from_env() -> None:
    default_sec = transport_security_from_env("")
    assert default_sec.enable_dns_rebinding_protection is True
    assert "127.0.0.1:*" in default_sec.allowed_hosts

    open_sec = transport_security_from_env("*")
    assert open_sec.enable_dns_rebinding_protection is False

    custom_sec = transport_security_from_env("whoop.example.local:*")
    assert custom_sec.enable_dns_rebinding_protection is True
    assert "whoop.example.local:*" in custom_sec.allowed_hosts
    assert "https://whoop.example.local:*" in custom_sec.allowed_origins


def test_token_file_permission_warning(
    token_store: TokenStore,
    valid_tokens: TokenData,
    caplog: pytest.LogCaptureFixture,
) -> None:
    token_store.save(valid_tokens)
    assert token_store.check_permissions() is True

    os.chmod(token_store.path, 0o644)
    with caplog.at_level(logging.WARNING, logger="whoop_mcp"):
        assert token_store.check_permissions() is False
    assert "permissive mode" in caplog.text
