"""Tests for Prometheus /metrics exposition and metric recording."""

from __future__ import annotations

import re

import httpx
import pytest
import respx
from starlette.testclient import TestClient

from whoop_mcp import __version__
from whoop_mcp.auth import BearerAuthMiddleware
from whoop_mcp.client import WhoopClient
from whoop_mcp.metrics import (
    Metrics,
    classify_tool_result,
    get_metrics,
    normalize_status,
)
from whoop_mcp.oauth import TOKEN_URL
from whoop_mcp.server import mcp, transport_security_from_env
from whoop_mcp.tokens import TokenData, TokenStore

API_BASE_URL = "https://api.prod.whoop.com/developer"


async def _noop_sleep(_seconds: float) -> None:
    return None


def _value(text: str, series: str) -> float | None:
    for line in text.splitlines():
        if line.startswith(series + " ") or line == series:
            return float(line.rsplit(" ", 1)[1])
    return None


# --- exposition format ---------------------------------------------------


def test_render_has_help_type_and_all_metrics() -> None:
    text = Metrics("9.9.9").render()
    for name, kind in [
        ("whoop_mcp_tool_calls_total", "counter"),
        ("whoop_mcp_tool_call_duration_seconds", "histogram"),
        ("whoop_mcp_api_errors_total", "counter"),
        ("whoop_mcp_api_rate_limited_total", "counter"),
        ("whoop_mcp_token_refreshes_total", "counter"),
        ("whoop_mcp_token_refresh_failures_total", "counter"),
        ("whoop_mcp_last_successful_fetch_timestamp_seconds", "gauge"),
        ("whoop_mcp_build_info", "gauge"),
    ]:
        assert f"# TYPE {name} {kind}" in text
        assert f"# HELP {name} " in text
    assert 'whoop_mcp_build_info{version="9.9.9"} 1' in text
    assert text.endswith("\n")


def test_histogram_buckets_are_cumulative() -> None:
    m = Metrics("x")
    m.record_tool_call("list_cycles", "success", 0.001)
    m.record_tool_call("list_cycles", "success", 0.12)
    text = m.render()
    assert 'whoop_mcp_tool_call_duration_seconds_bucket{tool="list_cycles",le="0.005"} 1' in text
    assert 'whoop_mcp_tool_call_duration_seconds_bucket{tool="list_cycles",le="0.25"} 2' in text
    assert 'whoop_mcp_tool_call_duration_seconds_bucket{tool="list_cycles",le="+Inf"} 2' in text
    assert 'whoop_mcp_tool_call_duration_seconds_count{tool="list_cycles"} 2' in text
    assert re.search(
        r'whoop_mcp_tool_call_duration_seconds_sum\{tool="list_cycles"\} 0\.121\b', text
    )


def test_normalize_status_bounds_label_values() -> None:
    assert normalize_status(429) == "429"
    assert normalize_status("503") == "503"
    assert normalize_status("timeout") == "timeout"
    assert normalize_status("weird-user-input-12345") == "other"


def test_labels_are_escaped() -> None:
    m = Metrics("x")
    m.record_tool_call('a"b\\c', "success", 0.1)
    assert 'tool="a\\"b\\\\c"' in m.render()


# --- /metrics route ------------------------------------------------------


def test_metrics_route_returns_prometheus_text() -> None:
    client = TestClient(mcp.streamable_http_app())
    resp = client.get("/metrics")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain; version=0.0.4")
    assert f'whoop_mcp_build_info{{version="{__version__}"}} 1' in resp.text


def test_metrics_bypasses_bearer_auth_like_health() -> None:
    app = BearerAuthMiddleware(mcp.streamable_http_app(), expected_token="expected-secret")
    client = TestClient(app)
    assert client.get("/metrics").status_code == 200
    assert client.get("/health").status_code == 200
    assert client.get("/mcp").status_code == 401


def test_metrics_not_subject_to_allowed_hosts_check() -> None:
    security = transport_security_from_env("whoop.example.local:*")
    client = TestClient(mcp.streamable_http_app(transport_security=security))
    resp = client.get("/metrics", headers={"Host": "scraper.example.internal:8000"})
    assert resp.status_code == 200


# --- tool call instrumentation ------------------------------------------


async def test_tool_calls_counted_by_tool_and_outcome() -> None:
    m = get_metrics()
    before = m.render()
    await mcp.call_tool("auth_status", {})
    await mcp.call_tool("list_recoveries", {"bogus_arg": 1})
    await mcp.call_tool("list_recoveries", {"start": "not-a-date"})
    text = m.render()

    def delta(series: str) -> float:
        return (_value(text, series) or 0) - (_value(before, series) or 0)

    assert delta('whoop_mcp_tool_calls_total{tool="auth_status",outcome="success"}') == 1
    assert (
        delta(
            'whoop_mcp_tool_calls_total{tool="list_recoveries",outcome="invalid_arguments"}'
        )
        == 1
    )
    assert delta('whoop_mcp_tool_calls_total{tool="list_recoveries",outcome="error"}') == 1
    assert delta('whoop_mcp_tool_call_duration_seconds_count{tool="auth_status"}') == 1


async def test_unknown_tool_name_is_bounded_label() -> None:
    m = get_metrics()
    try:
        await mcp.call_tool("attacker-controlled-name-xyz", {})
    except Exception:  # noqa: BLE001
        pass
    text = m.render()
    assert "attacker-controlled-name-xyz" not in text
    assert 'tool="unknown"' in text


def test_classify_tool_result_shapes() -> None:
    from mcp_types import CallToolResult, TextContent

    ok = CallToolResult(content=[TextContent(type="text", text='{"records": []}')])
    err = CallToolResult(content=[TextContent(type="text", text='{"error": "boom"}')])
    invalid = CallToolResult(
        content=[TextContent(type="text", text='{"error": "Unknown argument(s) ..."}')],
        is_error=True,
    )
    assert classify_tool_result(ok) == "success"
    assert classify_tool_result(err) == "error"
    assert classify_tool_result(invalid) == "invalid_arguments"


# --- WHOOP API + refresh instrumentation --------------------------------


@respx.mock
async def test_api_errors_and_rate_limit_counters(
    token_store: TokenStore, valid_tokens: TokenData
) -> None:
    token_store.save(valid_tokens)
    m = get_metrics()
    before = m.render()
    respx.get(f"{API_BASE_URL}/v2/cycle").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "0"}),
            httpx.Response(500),
            httpx.Response(200, json={"records": [], "next_token": None}),
        ]
    )
    async with WhoopClient(
        token_store=token_store, max_retries=3, sleep_fn=_noop_sleep
    ) as client:
        await client.list_cycles()
    text = m.render()

    def delta(series: str) -> float:
        return (_value(text, series) or 0) - (_value(before, series) or 0)

    assert delta('whoop_mcp_api_errors_total{status="429"}') == 1
    assert delta('whoop_mcp_api_errors_total{status="500"}') == 1
    assert delta("whoop_mcp_api_rate_limited_total") == 1
    assert delta("whoop_mcp_last_successful_fetch_timestamp_seconds") > 0


@respx.mock
async def test_token_refresh_success_and_failure_counters(
    token_store: TokenStore, expired_tokens: TokenData
) -> None:
    token_store.save(expired_tokens)
    m = get_metrics()
    before = m.render()
    route = respx.post(TOKEN_URL)
    route.mock(return_value=httpx.Response(400, json={"error": "invalid_grant"}))
    async with WhoopClient(
        client_id="cid", client_secret="csecret", token_store=token_store
    ) as client:
        with pytest.raises(Exception):  # noqa: B017, PT011
            await client.refresh_tokens()
    route.mock(
        return_value=httpx.Response(
            200,
            json={
                "access_token": "a-new",
                "refresh_token": "r-new",
                "expires_in": 3600,
                "scope": "offline",
                "token_type": "Bearer",
            },
        )
    )
    async with WhoopClient(
        client_id="cid", client_secret="csecret", token_store=token_store
    ) as client:
        await client.refresh_tokens()
    text = m.render()
    assert (_value(text, "whoop_mcp_token_refresh_failures_total") or 0) - (
        _value(before, "whoop_mcp_token_refresh_failures_total") or 0
    ) == 1
    assert (_value(text, "whoop_mcp_token_refreshes_total") or 0) - (
        _value(before, "whoop_mcp_token_refreshes_total") or 0
    ) == 1


async def test_metrics_output_contains_no_tokens_or_profile_data(
    token_store: TokenStore, valid_tokens: TokenData
) -> None:
    token_store.save(valid_tokens)
    text = TestClient(mcp.streamable_http_app()).get("/metrics").text
    assert valid_tokens.access_token not in text
    assert valid_tokens.refresh_token not in text
    for label in re.findall(r'(\w+)="', text):
        assert label in {"tool", "outcome", "status", "le", "version"}
