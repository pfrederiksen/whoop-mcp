"""WHOOP MCP server (MCPServer / stdio by default) + OAuth helper CLI."""

from __future__ import annotations

import argparse
import difflib
import ipaddress
import json
import logging
import os
import sys
import time
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import CallToolResult, InputRequiredResult, TextContent, ToolAnnotations
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from whoop_mcp import __version__
from whoop_mcp.auth import auth_token_from_env, wrap_app_with_optional_auth
from whoop_mcp.client import (
    DEFAULT_LIMIT,
    DEFAULT_MAX_PAGES,
    DEFAULT_MAX_RECORDS,
    WhoopClient,
    WhoopError,
)
from whoop_mcp.metrics import CONTENT_TYPE as METRICS_CONTENT_TYPE
from whoop_mcp.metrics import (
    UNKNOWN_TOOL,
    classify_tool_result,
    get_metrics,
)
from whoop_mcp.oauth import (
    run_auth_login,
    run_auth_refresh,
    run_auth_revoke,
    run_auth_status,
)
from whoop_mcp.redact import install_token_redact_filter, redact_secrets
from whoop_mcp.tokens import TokenStore

logger = logging.getLogger("whoop_mcp")

READ_ONLY_ANNOTATIONS = ToolAnnotations(readOnlyHint=True, openWorldHint=True)

_DEFAULT_ALLOWED_HOSTS = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
_DEFAULT_ALLOWED_ORIGINS = [
    "http://127.0.0.1:*",
    "http://localhost:*",
    "http://[::1]:*",
]


def _unknown_arguments_message(
    tool_name: str, unknown: list[str], valid: list[str]
) -> str:
    unknown_list = ", ".join(sorted(unknown))
    valid_list = ", ".join(valid)
    msg = (
        f"Unknown argument(s) for {tool_name}: {unknown_list}. "
        f"Valid arguments: {valid_list}."
    )
    suggestions: list[str] = []
    for name in sorted(unknown):
        matches = difflib.get_close_matches(name, valid, n=1, cutoff=0.6)
        if matches:
            suggestions.append(f"Did you mean {matches[0]!r} instead of {name!r}?")
    if suggestions:
        msg += " " + " ".join(suggestions)
    return msg


def _advertise_no_additional_properties(server: MCPServer) -> None:
    for tool in server._tool_manager.list_tools():
        params = tool.parameters
        if isinstance(params, dict):
            params["additionalProperties"] = False


class WhoopMCPServer(MCPServer):
    """MCPServer that rejects unknown tools/call argument keys before dispatch."""

    async def call_tool(  # type: ignore[override]
        self,
        name: str,
        arguments: dict[str, Any],
        context: Any | None = None,
    ) -> CallToolResult | InputRequiredResult:
        started = time.perf_counter()
        tool = self._tool_manager.get_tool(name)
        # Bound label cardinality: only registered tool names are exported.
        tool_label = name if tool is not None else UNKNOWN_TOOL
        outcome = "success"
        try:
            result = await self._call_tool_inner(name, arguments, context, tool)
        except BaseException:
            outcome = "error"
            raise
        else:
            outcome = classify_tool_result(result)
            return result
        finally:
            get_metrics().record_tool_call(
                tool_label, outcome, time.perf_counter() - started
            )

    async def _call_tool_inner(
        self,
        name: str,
        arguments: dict[str, Any],
        context: Any | None,
        tool: Any | None,
    ) -> CallToolResult | InputRequiredResult:
        if tool is not None and arguments:
            props = (tool.parameters or {}).get("properties") or {}
            if isinstance(props, dict) and props:
                unknown = [key for key in arguments if key not in props]
                if unknown:
                    valid = list(props.keys())
                    message = _unknown_arguments_message(name, unknown, valid)
                    return CallToolResult(
                        content=[
                            TextContent(
                                type="text",
                                text=json.dumps({"error": message}),
                            )
                        ],
                        is_error=True,
                    )
        return await super().call_tool(name, arguments, context)


def is_loopback_host(host: str) -> bool:
    """Return True when ``host`` is clearly loopback-only."""
    text = (host or "").strip().lower()
    if not text:
        return False
    if text in {"localhost", "127.0.0.1", "::1", "[::1]"}:
        return True
    candidate = text[1:-1] if text.startswith("[") and text.endswith("]") else text
    try:
        return ipaddress.ip_address(candidate).is_loopback
    except ValueError:
        return False


def warn_insecure_http_defaults(*, host: str, transport: str) -> None:
    """Log prominent warnings for risky HTTP defaults (do not refuse to start)."""
    if transport not in {"streamable-http", "sse"}:
        return
    token = auth_token_from_env()
    if not token and not is_loopback_host(host):
        logger.warning(
            "SECURITY: HTTP transport bound to non-loopback host %r without "
            "MCP_AUTH_TOKEN. Set MCP_AUTH_TOKEN so /mcp requires "
            "Authorization: Bearer <token> (/health stays public).",
            host,
        )
    allowed = (os.environ.get("MCP_ALLOWED_HOSTS") or "").strip()
    if allowed == "*" and not token:
        logger.warning(
            "SECURITY: MCP_ALLOWED_HOSTS=* with no MCP_AUTH_TOKEN disables "
            "DNS rebinding protection and leaves /mcp unauthenticated. "
            "Set MCP_AUTH_TOKEN on trusted networks."
        )


def parse_allowed_hosts(raw: str | None) -> list[str] | None:
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    if text == "*":
        return []
    hosts = [part.strip() for part in text.split(",") if part.strip()]
    return hosts or None


def transport_security_from_env(
    raw_hosts: str | None = None,
) -> TransportSecuritySettings:
    """Build transport security settings from ``MCP_ALLOWED_HOSTS``."""
    if raw_hosts is None:
        raw_hosts = os.environ.get("MCP_ALLOWED_HOSTS")
    parsed = parse_allowed_hosts(raw_hosts)
    if parsed is None:
        return TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=list(_DEFAULT_ALLOWED_HOSTS),
            allowed_origins=list(_DEFAULT_ALLOWED_ORIGINS),
        )
    if parsed == []:
        return TransportSecuritySettings(enable_dns_rebinding_protection=False)

    hosts = list(dict.fromkeys([*_DEFAULT_ALLOWED_HOSTS, *parsed]))
    origins = list(_DEFAULT_ALLOWED_ORIGINS)
    for host in parsed:
        if host.endswith(":*"):
            base = host[:-2]
            origins.append(f"http://{base}:*")
            origins.append(f"https://{base}:*")
        else:
            origins.append(f"http://{host}")
            origins.append(f"https://{host}")
    origins = list(dict.fromkeys(origins))
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts,
        allowed_origins=origins,
    )


mcp = WhoopMCPServer(
    "whoop",
    instructions=(
        "Read-only access to WHOOP developer API v2: recoveries, physiological "
        "cycles, sleep, workouts, body measurements, and basic user profile. "
        "Date filters accept ISO dates (YYYY-MM-DD, interpreted as start of day UTC) "
        "or ISO datetimes; start must be before end. Collection tools default to "
        "a single page (limit 1-25) and support all_pages=true for auto-pagination."
    ),
    version=__version__,
)


def _client() -> WhoopClient:
    return WhoopClient()


def _ok(payload: dict[str, Any]) -> str:
    return json.dumps(payload, indent=2, default=str)


def _err(exc: Exception) -> str:
    if isinstance(exc, WhoopError):
        return json.dumps({"error": redact_secrets(str(exc))}, indent=2)
    safe = redact_secrets(f"{type(exc).__name__}: {exc}")
    logger.error("Unexpected error: %s", safe)
    return json.dumps({"error": safe}, indent=2)


@mcp.custom_route("/health", methods=["GET"])
async def health_check(_request: Request) -> Response:
    """Cheap liveness probe for streamable-HTTP (no upstream WHOOP call)."""
    return JSONResponse({"status": "ok", "version": __version__})


@mcp.custom_route("/metrics", methods=["GET"])
async def metrics_endpoint(_request: Request) -> Response:
    """Prometheus text exposition (no auth; LAN/tailnet only)."""
    return Response(get_metrics().render(), media_type=METRICS_CONTENT_TYPE)


# --- Collection tools ---


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def list_recoveries(
    start: str | None = None,
    end: str | None = None,
    limit: int = DEFAULT_LIMIT,
    next_token: str | None = None,
    all_pages: bool = False,
    max_pages: int = DEFAULT_MAX_PAGES,
    max_records: int = DEFAULT_MAX_RECORDS,
) -> str:
    """List WHOOP recovery records (newest first).

    Args:
        start: Inclusive ISO date (YYYY-MM-DD, start of day UTC) or ISO datetime.
        end: Exclusive ISO date or ISO datetime (defaults to now).
        limit: Records per page (1-25, default 10).
        next_token: Pagination cursor from a previous call.
        all_pages: Follow next_token until exhausted or a cap is reached.
        max_pages: Page cap when all_pages=true (default 40, hard cap 200).
        max_records: Record cap when all_pages=true (default 1000, hard cap 10000).
    """
    try:
        async with _client() as client:
            return _ok(
                await client.list_recoveries(
                    start=start,
                    end=end,
                    limit=limit,
                    next_token=next_token,
                    all_pages=all_pages,
                    max_pages=max_pages,
                    max_records=max_records,
                )
            )
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def list_cycles(
    start: str | None = None,
    end: str | None = None,
    limit: int = DEFAULT_LIMIT,
    next_token: str | None = None,
    all_pages: bool = False,
    max_pages: int = DEFAULT_MAX_PAGES,
    max_records: int = DEFAULT_MAX_RECORDS,
) -> str:
    """List WHOOP physiological cycles (strain, kilojoule, heart rate; newest first).

    Args:
        start: Inclusive ISO date (YYYY-MM-DD, start of day UTC) or ISO datetime.
        end: Exclusive ISO date or ISO datetime (defaults to now).
        limit: Records per page (1-25, default 10).
        next_token: Pagination cursor from a previous call.
        all_pages: Follow next_token until exhausted or a cap is reached.
        max_pages: Page cap when all_pages=true (default 40, hard cap 200).
        max_records: Record cap when all_pages=true (default 1000, hard cap 10000).
    """
    try:
        async with _client() as client:
            return _ok(
                await client.list_cycles(
                    start=start,
                    end=end,
                    limit=limit,
                    next_token=next_token,
                    all_pages=all_pages,
                    max_pages=max_pages,
                    max_records=max_records,
                )
            )
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def list_sleeps(
    start: str | None = None,
    end: str | None = None,
    limit: int = DEFAULT_LIMIT,
    next_token: str | None = None,
    all_pages: bool = False,
    max_pages: int = DEFAULT_MAX_PAGES,
    max_records: int = DEFAULT_MAX_RECORDS,
) -> str:
    """List WHOOP sleep records (stages, efficiency, respiratory rate; newest first).

    Args:
        start: Inclusive ISO date (YYYY-MM-DD, start of day UTC) or ISO datetime.
        end: Exclusive ISO date or ISO datetime (defaults to now).
        limit: Records per page (1-25, default 10).
        next_token: Pagination cursor from a previous call.
        all_pages: Follow next_token until exhausted or a cap is reached.
        max_pages: Page cap when all_pages=true (default 40, hard cap 200).
        max_records: Record cap when all_pages=true (default 1000, hard cap 10000).
    """
    try:
        async with _client() as client:
            return _ok(
                await client.list_sleeps(
                    start=start,
                    end=end,
                    limit=limit,
                    next_token=next_token,
                    all_pages=all_pages,
                    max_pages=max_pages,
                    max_records=max_records,
                )
            )
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def list_workouts(
    start: str | None = None,
    end: str | None = None,
    limit: int = DEFAULT_LIMIT,
    next_token: str | None = None,
    all_pages: bool = False,
    max_pages: int = DEFAULT_MAX_PAGES,
    max_records: int = DEFAULT_MAX_RECORDS,
) -> str:
    """List WHOOP workouts (sport_name, strain, heart-rate zone durations; newest first).

    Args:
        start: Inclusive ISO date (YYYY-MM-DD, start of day UTC) or ISO datetime.
        end: Exclusive ISO date or ISO datetime (defaults to now).
        limit: Records per page (1-25, default 10).
        next_token: Pagination cursor from a previous call.
        all_pages: Follow next_token until exhausted or a cap is reached.
        max_pages: Page cap when all_pages=true (default 40, hard cap 200).
        max_records: Record cap when all_pages=true (default 1000, hard cap 10000).
    """
    try:
        async with _client() as client:
            return _ok(
                await client.list_workouts(
                    start=start,
                    end=end,
                    limit=limit,
                    next_token=next_token,
                    all_pages=all_pages,
                    max_pages=max_pages,
                    max_records=max_records,
                )
            )
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


# --- Single-resource tools ---


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def get_cycle(cycle_id: str | int) -> str:
    """Get a single WHOOP physiological cycle by ID (404 returns a graceful not-found).

    Args:
        cycle_id: Cycle ID exactly as returned by WHOOP (string or integer; may be
            negative or above 2**31). The 32-bit alias is retried on 404.
    """
    try:
        async with _client() as client:
            return _ok(await client.get_cycle(cycle_id))
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def get_sleep(sleep_id: str | int) -> str:
    """Get a single WHOOP sleep record by ID (404 returns a graceful not-found).

    Args:
        sleep_id: ID exactly as returned by WHOOP (a UUID string in API v2).
    """
    try:
        async with _client() as client:
            return _ok(await client.get_sleep(sleep_id))
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def get_workout(workout_id: str | int) -> str:
    """Get a single WHOOP workout record by ID (404 returns a graceful not-found).

    Args:
        workout_id: ID exactly as returned by WHOOP (a UUID string in API v2).
    """
    try:
        async with _client() as client:
            return _ok(await client.get_workout(workout_id))
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def get_cycle_sleep(cycle_id: str | int) -> str:
    """Get the sleep associated with a specific WHOOP cycle ID.

    Args:
        cycle_id: Cycle ID exactly as returned by WHOOP (string or integer; may be
            negative or above 2**31). The 32-bit alias is retried on 404.
    """
    try:
        async with _client() as client:
            return _ok(await client.get_cycle_sleep(cycle_id))
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def get_cycle_recovery(cycle_id: str | int) -> str:
    """Get the recovery associated with a specific WHOOP cycle ID.

    Args:
        cycle_id: Cycle ID exactly as returned by WHOOP (string or integer; may be
            negative or above 2**31). The 32-bit alias is retried on 404.
    """
    try:
        async with _client() as client:
            return _ok(await client.get_cycle_recovery(cycle_id))
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


# --- Compact summary & user tools ---


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def get_latest_recovery() -> str:
    """Return the most recent SCORED recovery (score, HRV, RHR, SpO2, skin temp)."""
    try:
        async with _client() as client:
            return _ok(await client.get_latest_recovery())
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def get_profile() -> str:
    """Get basic WHOOP user profile (user_id, first/last name, email; never logged)."""
    try:
        async with _client() as client:
            return _ok(await client.get_profile())
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def get_body_measurements() -> str:
    """Get WHOOP body measurements (height_meter, weight_kilogram, max_heart_rate)."""
    try:
        async with _client() as client:
            return _ok(await client.get_body_measurements())
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def auth_status(refresh_if_expired: bool = True) -> str:
    """Check WHOOP OAuth tokens: presence, granted scopes, and live expiry (never tokens).

    Args:
        refresh_if_expired: Refresh an expired access token first (default true), so
            expires_at is the real current expiry and a dead refresh token shows up as
            refresh_error. Set false to report the stored file without network calls.
    """
    try:
        async with _client() as client:
            return _ok(await client.check_auth(refresh_if_expired=refresh_if_expired))
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


_advertise_no_additional_properties(mcp)


def _install_optional_http_auth() -> None:
    if not auth_token_from_env():
        return

    _orig_streamable = mcp.streamable_http_app
    _orig_sse = mcp.sse_app

    def streamable_http_app_with_auth(**kwargs: Any) -> Any:
        return wrap_app_with_optional_auth(_orig_streamable(**kwargs))

    def sse_app_with_auth(**kwargs: Any) -> Any:
        return wrap_app_with_optional_auth(_orig_sse(**kwargs))

    mcp.streamable_http_app = streamable_http_app_with_auth  # type: ignore[method-assign]
    mcp.sse_app = sse_app_with_auth  # type: ignore[method-assign]
    logger.info(
        "HTTP bearer auth enabled (MCP_AUTH_TOKEN set; /health remains open)"
    )


def _configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    for _name in ("httpx", "httpcore", "httpx2", "httpcore2"):
        logging.getLogger(_name).setLevel(logging.WARNING)
    install_token_redact_filter()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="whoop-mcp",
        description="Self-hosted, read-only MCP server for the WHOOP developer API v2.",
    )
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http", "sse"],
        default=os.environ.get("MCP_TRANSPORT", "stdio"),
        help="MCP transport (default: stdio)",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("MCP_HOST", "127.0.0.1"),
        help="Host for HTTP transports",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("MCP_PORT", "8000")),
        help="Port for HTTP transports",
    )

    subparsers = parser.add_subparsers(dest="command")
    auth_parser = subparsers.add_parser("auth", help="Manage WHOOP OAuth2 tokens")
    auth_sub = auth_parser.add_subparsers(dest="auth_command", required=True)

    login_p = auth_sub.add_parser("login", help="Authorize with WHOOP and save tokens")
    login_p.add_argument(
        "--redirect-uri",
        default=None,
        help="Override WHOOP_REDIRECT_URI (default: http://localhost:8765/callback)",
    )
    login_p.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not attempt to open the authorization URL in a browser",
    )
    login_p.add_argument(
        "--paste",
        action="store_true",
        help="Prompt to paste the redirected callback URL instead of listening locally",
    )

    auth_sub.add_parser("status", help="Show token status, scopes, and expiry")
    auth_sub.add_parser("refresh", help="Force an OAuth2 token refresh")

    revoke_p = auth_sub.add_parser(
        "revoke", help="Revoke WHOOP OAuth access and delete local token file"
    )
    revoke_p.add_argument(
        "--yes",
        action="store_true",
        help="Confirm revoking access (required)",
    )

    return parser


def main(argv: list[str] | None = None) -> None:
    parser = _build_parser()
    args = parser.parse_args(argv)
    _configure_logging()

    if args.command == "auth":
        try:
            if args.auth_command == "login":
                run_auth_login(
                    redirect_uri=args.redirect_uri,
                    no_browser=args.no_browser,
                    paste=args.paste,
                )
            elif args.auth_command == "status":
                run_auth_status()
            elif args.auth_command == "refresh":
                run_auth_refresh()
            elif args.auth_command == "revoke":
                run_auth_revoke(yes=args.yes)
        except Exception as exc:  # noqa: BLE001
            print(f"Error: {redact_secrets(str(exc))}", file=sys.stderr)
            sys.exit(1)
        return

    TokenStore().check_permissions()

    security = transport_security_from_env()
    if not security.enable_dns_rebinding_protection:
        logger.info(
            "DNS rebinding protection disabled (MCP_ALLOWED_HOSTS=*); "
            "use only on trusted networks"
        )
    else:
        logger.info("Allowed Host headers: %s", ", ".join(security.allowed_hosts))

    warn_insecure_http_defaults(host=args.host, transport=args.transport)
    _install_optional_http_auth()

    if args.transport == "stdio":
        mcp.run(transport="stdio")
    else:
        mcp.run(
            transport=args.transport,
            host=args.host,
            port=args.port,
            transport_security=security,
        )


if __name__ == "__main__":
    main()
