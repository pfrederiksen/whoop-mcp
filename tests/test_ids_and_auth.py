"""Regression tests for 64-bit / int32-wrapped WHOOP IDs and auth status freshness."""

from __future__ import annotations

import json
import time

import httpx
import pytest
import respx

from whoop_mcp.client import (
    API_BASE_URL,
    TOKEN_URL,
    WhoopClient,
    WhoopError,
    int32_alias,
    validate_resource_id,
)
from whoop_mcp.server import _ok, mcp
from whoop_mcp.tokens import TokenData, TokenStore

ABOVE_INT32 = 2149895815  # first cycle IDs past 2**31
WRAPPED = -2145071481  # the same ID as WHOOP serializes it (signed 32-bit)
BELOW_INT32 = 2000000001


async def _noop_sleep(_seconds: float) -> None:
    return None


class TestIdHandling:
    def test_alias_round_trip(self) -> None:
        assert ABOVE_INT32 - 2**32 == WRAPPED
        assert int32_alias(str(ABOVE_INT32)) == str(WRAPPED)
        assert int32_alias(str(WRAPPED)) == str(ABOVE_INT32)

    @pytest.mark.parametrize(
        "value",
        [str(BELOW_INT32), "0", str(2**32), str(2**63 - 1), "11111111-2222-3333-4444-555555555555"],
    )
    def test_no_alias_outside_wrapped_range(self, value: str) -> None:
        assert int32_alias(value) is None

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (ABOVE_INT32, str(ABOVE_INT32)),
            (WRAPPED, str(WRAPPED)),
            (2**63 - 1, "9223372036854775807"),
            (2**53 + 1, "9007199254740993"),
            (f" {ABOVE_INT32} ", str(ABOVE_INT32)),
        ],
    )
    def test_validate_resource_id_never_narrows(self, value: int | str, expected: str) -> None:
        assert validate_resource_id(value) == expected

    def test_validate_resource_id_rejects_bool(self) -> None:
        with pytest.raises(WhoopError, match="boolean"):
            validate_resource_id(True)

    def test_ok_preserves_large_and_negative_ids(self) -> None:
        payload = {"records": [{"cycle_id": ABOVE_INT32}, {"cycle_id": WRAPPED}, {"id": 2**63 - 1}]}
        decoded = json.loads(_ok(payload))
        assert [r.get("cycle_id", r.get("id")) for r in decoded["records"]] == [
            ABOVE_INT32,
            WRAPPED,
            2**63 - 1,
        ]

    def test_cycle_tool_schemas_accept_string_or_unbounded_integer(self) -> None:
        tools = {t.name: t for t in mcp._tool_manager.list_tools()}
        for name, arg in [
            ("get_cycle", "cycle_id"),
            ("get_cycle_sleep", "cycle_id"),
            ("get_cycle_recovery", "cycle_id"),
            ("get_sleep", "sleep_id"),
            ("get_workout", "workout_id"),
        ]:
            prop = tools[name].parameters["properties"][arg]
            types = {opt.get("type") for opt in prop.get("anyOf", [prop])}
            assert types == {"string", "integer"}, (name, prop)
            assert "int32" not in json.dumps(prop)
            assert "maximum" not in json.dumps(prop)


class TestCycleLookups:
    @respx.mock
    async def test_wrapped_negative_id_is_passed_through(
        self, token_store: TokenStore, valid_tokens: TokenData
    ) -> None:
        token_store.save(valid_tokens)
        route = respx.get(f"{API_BASE_URL}/v2/cycle/{WRAPPED}").mock(
            return_value=httpx.Response(200, json={"id": WRAPPED})
        )
        async with WhoopClient(token_store=token_store, sleep_fn=_noop_sleep) as client:
            result = await client.get_cycle(WRAPPED)
        assert route.call_count == 1
        assert result == {"id": WRAPPED}

    @respx.mock
    async def test_unsigned_id_falls_back_to_wrapped_alias_on_404(
        self, token_store: TokenStore, valid_tokens: TokenData
    ) -> None:
        token_store.save(valid_tokens)
        unsigned = respx.get(f"{API_BASE_URL}/v2/cycle/{ABOVE_INT32}/recovery").mock(
            return_value=httpx.Response(404, json={})
        )
        wrapped = respx.get(f"{API_BASE_URL}/v2/cycle/{WRAPPED}/recovery").mock(
            return_value=httpx.Response(200, json={"cycle_id": WRAPPED, "score_state": "SCORED"})
        )
        async with WhoopClient(token_store=token_store, sleep_fn=_noop_sleep) as client:
            result = await client.get_cycle_recovery(ABOVE_INT32)
        assert unsigned.call_count == 1
        assert wrapped.call_count == 1
        assert result["cycle_id"] == WRAPPED

    @respx.mock
    async def test_wrapped_id_falls_back_to_unsigned_alias_on_404(
        self, token_store: TokenStore, valid_tokens: TokenData
    ) -> None:
        token_store.save(valid_tokens)
        respx.get(f"{API_BASE_URL}/v2/cycle/{WRAPPED}/sleep").mock(
            return_value=httpx.Response(404, json={})
        )
        respx.get(f"{API_BASE_URL}/v2/cycle/{ABOVE_INT32}/sleep").mock(
            return_value=httpx.Response(200, json={"id": "uuid-sleep", "cycle_id": ABOVE_INT32})
        )
        async with WhoopClient(token_store=token_store, sleep_fn=_noop_sleep) as client:
            result = await client.get_cycle_sleep(str(WRAPPED))
        assert result["id"] == "uuid-sleep"

    @respx.mock
    async def test_not_found_after_both_spellings(
        self, token_store: TokenStore, valid_tokens: TokenData
    ) -> None:
        token_store.save(valid_tokens)
        a = respx.get(f"{API_BASE_URL}/v2/cycle/{ABOVE_INT32}").mock(
            return_value=httpx.Response(404, json={})
        )
        b = respx.get(f"{API_BASE_URL}/v2/cycle/{WRAPPED}").mock(
            return_value=httpx.Response(404, json={})
        )
        async with WhoopClient(token_store=token_store, sleep_fn=_noop_sleep) as client:
            result = await client.get_cycle(ABOVE_INT32)
        assert (a.call_count, b.call_count) == (1, 1)
        assert result["found"] is False
        assert result["cycle_id"] == str(ABOVE_INT32)

    @respx.mock
    async def test_in_range_id_has_no_retry(
        self, token_store: TokenStore, valid_tokens: TokenData
    ) -> None:
        token_store.save(valid_tokens)
        route = respx.get(f"{API_BASE_URL}/v2/cycle/{BELOW_INT32}").mock(
            return_value=httpx.Response(404, json={})
        )
        async with WhoopClient(token_store=token_store, sleep_fn=_noop_sleep) as client:
            result = await client.get_cycle(BELOW_INT32)
        assert route.call_count == 1
        assert result["found"] is False


class TestAuthFreshness:
    @respx.mock
    async def test_refresh_persists_rotated_tokens_and_status_shows_new_expiry(
        self, token_store: TokenStore, expired_tokens: TokenData
    ) -> None:
        token_store.save(expired_tokens)
        respx.post(TOKEN_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "access_token": "access-new",
                    "refresh_token": "refresh-new",
                    "expires_in": 3600,
                    "scope": "read:recovery offline",
                },
            )
        )
        respx.get(f"{API_BASE_URL}/v2/user/profile/basic").mock(
            return_value=httpx.Response(200, json={"user_id": 1})
        )
        async with WhoopClient(
            client_id="cid", client_secret="secret", token_store=token_store,
            sleep_fn=_noop_sleep,
        ) as client:
            assert client.auth_status()["expired"] is True
            await client.get_profile()
            status = client.auth_status()

        stored = token_store.load()
        assert stored is not None
        assert stored.access_token == "access-new"
        assert stored.refresh_token == "refresh-new"
        assert stored.expires_at > time.time() + 3000
        assert stored.obtained_at is not None
        assert status["expired"] is False
        assert status["expires_at"] == stored.expires_at_iso()
        assert status["expires_in_seconds"] > 3000
        assert "access-new" not in json.dumps(status)
        assert "refresh-new" not in json.dumps(status)

    @respx.mock
    async def test_valid_access_token_is_reused_without_refresh(
        self, token_store: TokenStore, valid_tokens: TokenData
    ) -> None:
        token_store.save(valid_tokens)
        token_route = respx.post(TOKEN_URL).mock(return_value=httpx.Response(500))
        respx.get(f"{API_BASE_URL}/v2/user/profile/basic").mock(
            return_value=httpx.Response(200, json={"user_id": 1})
        )
        async with WhoopClient(
            client_id="cid", client_secret="secret", token_store=token_store,
            sleep_fn=_noop_sleep,
        ) as client:
            for _ in range(3):
                await client.get_profile()
        assert token_route.call_count == 0
        assert token_store.load() == valid_tokens

    @respx.mock
    async def test_refresh_without_rotated_refresh_token_keeps_previous(
        self, token_store: TokenStore, expired_tokens: TokenData
    ) -> None:
        token_store.save(expired_tokens)
        respx.post(TOKEN_URL).mock(
            return_value=httpx.Response(
                200, json={"access_token": "access-new", "expires_in": 3600}
            )
        )
        async with WhoopClient(
            client_id="cid", client_secret="secret", token_store=token_store
        ) as client:
            await client.refresh_tokens(force=True)
        stored = token_store.load()
        assert stored is not None
        assert stored.access_token == "access-new"
        assert stored.refresh_token == expired_tokens.refresh_token
        assert stored.scope == expired_tokens.scope

    @respx.mock
    async def test_check_auth_refreshes_expired_token(
        self, token_store: TokenStore, expired_tokens: TokenData
    ) -> None:
        token_store.save(expired_tokens)
        route = respx.post(TOKEN_URL).mock(
            return_value=httpx.Response(
                200,
                json={"access_token": "a2", "refresh_token": "r2", "expires_in": 3600},
            )
        )
        async with WhoopClient(
            client_id="cid", client_secret="secret", token_store=token_store
        ) as client:
            status = await client.check_auth()
            again = await client.check_auth()
        assert route.call_count == 1
        assert status["refreshed"] is True
        assert status["expired"] is False
        assert again["refreshed"] is False
        assert again["expires_at"] == status["expires_at"]

    @respx.mock
    async def test_check_auth_reports_refresh_failure_without_raising(
        self, token_store: TokenStore, expired_tokens: TokenData
    ) -> None:
        token_store.save(expired_tokens)
        respx.post(TOKEN_URL).mock(
            return_value=httpx.Response(400, json={"error": "invalid_grant"})
        )
        async with WhoopClient(
            client_id="cid", client_secret="secret", token_store=token_store
        ) as client:
            status = await client.check_auth()
        assert status["refreshed"] is False
        assert status["expired"] is True
        assert "invalid_grant" in status["refresh_error"]
        assert expired_tokens.refresh_token not in json.dumps(status)

    async def test_check_auth_without_refresh_is_offline(
        self, token_store: TokenStore, expired_tokens: TokenData
    ) -> None:
        token_store.save(expired_tokens)
        async with WhoopClient(token_store=token_store) as client:
            status = await client.check_auth(refresh_if_expired=False)
        assert status["expired"] is True
        assert status["refreshed"] is False

    def test_legacy_token_file_without_obtained_at_loads(self, token_store: TokenStore) -> None:
        token_store.path.parent.mkdir(parents=True, exist_ok=True)
        token_store.path.write_text(
            json.dumps(
                {
                    "access_token": "a",
                    "refresh_token": "r",
                    "expires_at": 1.0,
                    "scope": "offline",
                    "token_type": "Bearer",
                }
            )
        )
        loaded = token_store.load()
        assert loaded is not None
        assert loaded.obtained_at is None
        assert "obtained_at" not in loaded.to_dict()
