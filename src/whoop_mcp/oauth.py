"""One-time OAuth2 helper CLI (`whoop-mcp auth ...`)."""

from __future__ import annotations

import asyncio
import http.server
import os
import secrets
import string
import threading
import webbrowser
from collections.abc import Sequence
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from whoop_mcp.client import (
    AUTH_URL,
    DEFAULT_SCOPES,
    TOKEN_URL,
    USER_AGENT,
    WhoopAuthError,
    WhoopClient,
)
from whoop_mcp.redact import redact_secrets
from whoop_mcp.tokens import TokenData, TokenStore

DEFAULT_REDIRECT_URI = "http://localhost:8765/callback"
_STATE_ALPHABET = string.ascii_letters + string.digits
STATE_LENGTH = 8


def generate_state() -> str:
    """Generate an 8-character random OAuth state string (WHOOP requires length 8)."""
    return "".join(secrets.choice(_STATE_ALPHABET) for _ in range(STATE_LENGTH))


def build_auth_url(
    *,
    client_id: str,
    redirect_uri: str,
    state: str,
    scopes: Sequence[str] = DEFAULT_SCOPES,
    auth_url: str = AUTH_URL,
) -> str:
    if len(state) != STATE_LENGTH:
        raise ValueError(f"WHOOP OAuth state must be exactly {STATE_LENGTH} characters")
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": " ".join(scopes),
        "state": state,
    }
    return f"{auth_url}?{urlencode(params)}"


def parse_callback_url(url: str) -> tuple[str, str]:
    """Extract ``(code, state)`` from a redirected callback URL."""
    parsed = urlparse(url.strip())
    qs = parse_qs(parsed.query)
    if "error" in qs:
        err = qs["error"][0]
        desc = qs.get("error_description", [""])[0]
        raise WhoopAuthError(f"OAuth authorization error: {err} {desc}".strip())
    codes = qs.get("code")
    states = qs.get("state")
    if not codes or not codes[0].strip():
        raise WhoopAuthError("Callback URL is missing the 'code' query parameter.")
    if not states or not states[0].strip():
        raise WhoopAuthError("Callback URL is missing the 'state' query parameter.")
    return codes[0].strip(), states[0].strip()


def verify_state(received: str, expected: str) -> None:
    if not secrets.compare_digest(received, expected):
        raise WhoopAuthError(
            "OAuth state mismatch — aborting token exchange to prevent CSRF."
        )


async def exchange_code(
    *,
    code: str,
    redirect_uri: str,
    client_id: str,
    client_secret: str,
    token_store: TokenStore,
    token_url: str = TOKEN_URL,
    timeout: float = 30.0,
) -> TokenData:
    """Exchange an authorization code for access + refresh tokens and save atomically."""
    async with httpx.AsyncClient(
        timeout=timeout,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    ) as http:
        try:
            resp = await http.post(
                token_url,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "client_id": client_id,
                    "client_secret": client_secret,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
        except httpx.HTTPError as exc:
            raise WhoopAuthError(
                f"Token exchange network error: {redact_secrets(str(exc))}"
            ) from exc

    if resp.status_code >= 400:
        detail = redact_secrets(resp.text[:300], client_secret, code)
        raise WhoopAuthError(f"Token exchange failed (HTTP {resp.status_code}): {detail}")

    tokens = TokenData.from_token_response(resp.json())
    token_store.save(tokens)
    return tokens


def _is_localhost_uri(redirect_uri: str) -> bool:
    parsed = urlparse(redirect_uri)
    return parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1"}


def _wait_for_local_callback(redirect_uri: str, timeout: float = 300.0) -> tuple[str, str]:
    """Start a one-shot HTTP server on localhost to capture ``?code&state``."""
    parsed = urlparse(redirect_uri)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 80
    expected_path = parsed.path or "/"

    captured: dict[str, str] = {}
    done = threading.Event()

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            req_parsed = urlparse(self.path)
            if req_parsed.path != expected_path:
                self.send_response(404)
                self.end_headers()
                return
            captured["url"] = f"http://{host}:{port}{self.path}"
            body = (
                b"<html><body><h2>WHOOP authentication complete.</h2>"
                b"<p>You may close this tab and return to your terminal.</p>"
                b"</body></html>"
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            done.set()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            # Never log callback URLs (they contain the authorization code).
            return

    server = http.server.HTTPServer((host, port), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        if not done.wait(timeout=timeout):
            raise WhoopAuthError(
                f"Timed out waiting {int(timeout)}s for OAuth callback on {redirect_uri}"
            )
    finally:
        server.shutdown()
        server.server_close()

    return parse_callback_url(captured["url"])


def run_auth_login(
    *,
    redirect_uri: str | None = None,
    no_browser: bool = False,
    paste: bool = False,
    token_store: TokenStore | None = None,
    input_fn: object | None = None,
) -> TokenData:
    client_id = (os.environ.get("WHOOP_CLIENT_ID") or "").strip()
    client_secret = (os.environ.get("WHOOP_CLIENT_SECRET") or "").strip()
    if not client_id or not client_secret:
        raise WhoopAuthError(
            "WHOOP_CLIENT_ID and WHOOP_CLIENT_SECRET environment variables are required."
        )
    uri = (
        redirect_uri
        or os.environ.get("WHOOP_REDIRECT_URI")
        or DEFAULT_REDIRECT_URI
    ).strip()
    store = token_store or TokenStore()
    state = generate_state()
    url = build_auth_url(client_id=client_id, redirect_uri=uri, state=state)

    print("Open this URL in your browser to authorize WHOOP access:\n")
    print(f"  {url}\n")

    use_local = _is_localhost_uri(uri) and not paste
    if not no_browser and not paste:
        webbrowser.open(url)

    if use_local:
        print(f"Waiting for OAuth callback on {uri} ...")
        code, received_state = _wait_for_local_callback(uri)
    else:
        prompt = input_fn if callable(input_fn) else input
        pasted = str(
            prompt("Paste the full redirected URL from your browser address bar: ")
        ).strip()
        code, received_state = parse_callback_url(pasted)

    verify_state(received_state, state)
    tokens = asyncio.run(
        exchange_code(
            code=code,
            redirect_uri=uri,
            client_id=client_id,
            client_secret=client_secret,
            token_store=store,
        )
    )
    print(f"Saved tokens; scopes: {tokens.scope}; expires at {tokens.expires_at_iso()}")
    return tokens


def run_auth_status(*, token_store: TokenStore | None = None) -> dict[str, object]:
    client = WhoopClient(token_store=token_store)
    status = client.auth_status()
    if not status["authenticated"]:
        print(f"Not authenticated (no token file at {status['token_file']})")
    else:
        scopes = " ".join(status["scopes"]) if isinstance(status["scopes"], list) else ""
        if status["expired"]:
            state = "access token expired; refreshed automatically on next request"
        else:
            state = "access token valid"
        print(
            f"Authenticated ({state}); token file: {status['token_file']}; "
            f"scopes: {scopes}; expires at {status['expires_at']}"
        )
        if status["expired"]:
            print("Run `whoop-mcp auth refresh` to refresh now.")
    return status


def run_auth_refresh(*, token_store: TokenStore | None = None) -> TokenData:
    async def _do() -> TokenData:
        async with WhoopClient(token_store=token_store) as client:
            return await client.refresh_tokens(force=True)

    tokens = asyncio.run(_do())
    print(f"Refreshed tokens; scopes: {tokens.scope}; expires at {tokens.expires_at_iso()}")
    return tokens


def run_auth_revoke(*, yes: bool = False, token_store: TokenStore | None = None) -> None:
    if not yes:
        raise WhoopAuthError(
            "Refusing to revoke WHOOP access without --yes. "
            "Run `whoop-mcp auth revoke --yes` to confirm."
        )

    async def _do() -> None:
        async with WhoopClient(token_store=token_store) as client:
            await client.revoke_access()

    asyncio.run(_do())
    print("Revoked WHOOP access and deleted local token file.")
