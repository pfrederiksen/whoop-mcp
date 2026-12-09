"""Tests for OAuth helper CLI: state, URL building, paste parsing, code exchange, status."""

from __future__ import annotations

import stat

import httpx
import pytest
import respx

from whoop_mcp.client import API_BASE_URL, TOKEN_URL, WhoopAuthError
from whoop_mcp.oauth import (
    STATE_LENGTH,
    build_auth_url,
    exchange_code,
    generate_state,
    parse_callback_url,
    run_auth_revoke,
    run_auth_status,
    verify_state,
)
from whoop_mcp.tokens import TokenData, TokenStore


def test_generate_state_is_exact_length_8() -> None:
    states = {generate_state() for _ in range(20)}
    assert all(len(s) == STATE_LENGTH for s in states)
    assert len(states) > 1


def test_build_auth_url_contains_scopes_and_state() -> None:
    url = build_auth_url(
        client_id="my-client",
        redirect_uri="http://localhost:8765/callback",
        state="AbCd1234",
    )
    assert "client_id=my-client" in url
    assert "state=AbCd1234" in url
    assert "offline" in url
    assert "read%3Arecovery" in url


def test_parse_callback_url_valid() -> None:
    code, state = parse_callback_url(
        "http://localhost:8765/callback?code=authcode999&state=AbCd1234"
    )
    assert code == "authcode999"
    assert state == "AbCd1234"


def test_parse_callback_url_errors() -> None:
    with pytest.raises(WhoopAuthError, match="access_denied"):
        parse_callback_url("http://localhost:8765/callback?error=access_denied")
    with pytest.raises(WhoopAuthError, match="code"):
        parse_callback_url("http://localhost:8765/callback?state=AbCd1234")
    with pytest.raises(WhoopAuthError, match="state"):
        parse_callback_url("http://localhost:8765/callback?code=abc")


def test_verify_state_rejects_mismatch() -> None:
    verify_state("AbCd1234", "AbCd1234")
    with pytest.raises(WhoopAuthError, match="state mismatch"):
        verify_state("WrongSt8", "AbCd1234")


@respx.mock
async def test_exchange_code_saves_atomically_with_0600(token_store: TokenStore) -> None:
    route = respx.post(TOKEN_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "access_token": "exchanged-access",
                "refresh_token": "exchanged-refresh",
                "expires_in": 3600,
                "scope": "read:recovery offline",
                "token_type": "Bearer",
            },
        )
    )
    tokens = await exchange_code(
        code="the-code",
        redirect_uri="http://localhost:8765/callback",
        client_id="cid",
        client_secret="csec",
        token_store=token_store,
    )
    assert route.call_count == 1
    assert tokens.access_token == "exchanged-access"
    saved = token_store.load()
    assert saved is not None
    assert saved.refresh_token == "exchanged-refresh"
    assert stat.S_IMODE(token_store.path.stat().st_mode) == 0o600


def test_cli_status_never_prints_tokens(
    token_store: TokenStore,
    valid_tokens: TokenData,
    capsys: pytest.CaptureFixture[str],
) -> None:
    token_store.save(valid_tokens)
    run_auth_status(token_store=token_store)
    out = capsys.readouterr().out
    assert "Authenticated" in out
    assert valid_tokens.access_token not in out
    assert valid_tokens.refresh_token not in out


def test_cli_revoke_requires_yes(token_store: TokenStore, valid_tokens: TokenData) -> None:
    token_store.save(valid_tokens)
    with pytest.raises(WhoopAuthError, match="--yes"):
        run_auth_revoke(yes=False, token_store=token_store)
    assert token_store.path.exists()


@respx.mock
def test_cli_revoke_deletes_token_file(
    token_store: TokenStore,
    valid_tokens: TokenData,
) -> None:
    token_store.save(valid_tokens)
    route = respx.delete(f"{API_BASE_URL}/v2/user/access").mock(
        return_value=httpx.Response(204)
    )
    run_auth_revoke(yes=True, token_store=token_store)
    assert route.call_count == 1
    assert not token_store.path.exists()
