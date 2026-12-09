"""Tests for WhoopClient: pagination, validation, refresh, locking, retries, 404s."""

from __future__ import annotations

import asyncio
import stat
import time

import httpx
import pytest
import respx

from whoop_mcp.client import (
    API_BASE_URL,
    TOKEN_URL,
    WhoopClient,
    WhoopError,
    parse_iso_timestamp,
    validate_time_range,
)
from whoop_mcp.tokens import TokenData, TokenStore


async def _noop_sleep(_seconds: float) -> None:
    return None


class TestDateValidation:
    def test_date_only_means_start_of_day_utc(self) -> None:
        assert parse_iso_timestamp("2026-01-15") == "2026-01-15T00:00:00Z"

    def test_datetime_with_offset_normalized_to_utc(self) -> None:
        assert (
            parse_iso_timestamp("2026-01-15T08:30:00-05:00")
            == "2026-01-15T13:30:00Z"
        )

    def test_naive_datetime_assumed_utc(self) -> None:
        assert (
            parse_iso_timestamp("2026-01-15T08:30:00")
            == "2026-01-15T08:30:00Z"
        )

    def test_start_must_be_before_end(self) -> None:
        with pytest.raises(WhoopError, match="strictly before"):
            validate_time_range("2026-01-15", "2026-01-15")
        with pytest.raises(WhoopError, match="strictly before"):
            validate_time_range("2026-01-16", "2026-01-15")

    def test_invalid_date_rejected(self) -> None:
        with pytest.raises(WhoopError, match="Invalid"):
            parse_iso_timestamp("not-a-date")


class TestPaginationAndEmpty:
    @respx.mock
    async def test_all_pages_follows_next_token(
        self, token_store: TokenStore, valid_tokens: TokenData
    ) -> None:
        token_store.save(valid_tokens)
        route = respx.get(f"{API_BASE_URL}/v2/recovery").mock(
            side_effect=[
                httpx.Response(
                    200,
                    json={"records": [{"id": 1}, {"id": 2}], "next_token": "tok2"},
                ),
                httpx.Response(
                    200,
                    json={"records": [{"id": 3}], "next_token": None},
                ),
            ]
        )
        async with WhoopClient(token_store=token_store, sleep_fn=_noop_sleep) as client:
            result = await client.list_recoveries(limit=2, all_pages=True)

        assert route.call_count == 2
        assert result["count"] == 3
        assert [r["id"] for r in result["records"]] == [1, 2, 3]
        assert result["next_token"] is None
        assert result["truncated"] is False
        assert result["pages_fetched"] == 2

    @respx.mock
    async def test_max_pages_cap_truncates_with_resume_token(
        self, token_store: TokenStore, valid_tokens: TokenData
    ) -> None:
        token_store.save(valid_tokens)
        respx.get(f"{API_BASE_URL}/v2/cycle").mock(
            side_effect=[
                httpx.Response(200, json={"records": [{"id": 1}], "next_token": "p2"}),
                httpx.Response(200, json={"records": [{"id": 2}], "next_token": "p3"}),
            ]
        )
        async with WhoopClient(token_store=token_store, sleep_fn=_noop_sleep) as client:
            result = await client.list_cycles(limit=1, all_pages=True, max_pages=2)

        assert result["count"] == 2
        assert result["truncated"] is True
        assert result["next_token"] == "p3"
        assert result["pages_fetched"] == 2

    @respx.mock
    async def test_max_records_cap_truncates(
        self, token_store: TokenStore, valid_tokens: TokenData
    ) -> None:
        token_store.save(valid_tokens)
        respx.get(f"{API_BASE_URL}/v2/activity/workout").mock(
            return_value=httpx.Response(
                200,
                json={"records": [{"id": 1}, {"id": 2}, {"id": 3}], "next_token": "more"},
            )
        )
        async with WhoopClient(token_store=token_store, sleep_fn=_noop_sleep) as client:
            result = await client.list_workouts(limit=3, all_pages=True, max_records=2)

        assert result["count"] == 2
        assert result["truncated"] is True

    @respx.mock
    async def test_empty_results_include_friendly_note(
        self, token_store: TokenStore, valid_tokens: TokenData
    ) -> None:
        token_store.save(valid_tokens)
        respx.get(f"{API_BASE_URL}/v2/activity/sleep").mock(
            return_value=httpx.Response(200, json={"records": [], "next_token": None})
        )
        async with WhoopClient(token_store=token_store, sleep_fn=_noop_sleep) as client:
            result = await client.list_sleeps(start="2026-01-01", end="2026-01-02")

        assert result["records"] == []
        assert result["count"] == 0
        assert result["truncated"] is False
        assert "note" in result
        assert "device" in result["note"].lower()


class TestRefreshAndLocking:
    @respx.mock
    async def test_proactive_refresh_persists_atomically_with_0600(
        self, token_store: TokenStore, expired_tokens: TokenData
    ) -> None:
        token_store.save(expired_tokens)
        refresh_route = respx.post(TOKEN_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "access_token": "access-new-111",
                    "refresh_token": "refresh-rotated-222",
                    "expires_in": 3600,
                    "scope": "read:recovery offline",
                    "token_type": "Bearer",
                },
            )
        )
        api_route = respx.get(f"{API_BASE_URL}/v2/recovery").mock(
            return_value=httpx.Response(200, json={"records": [], "next_token": None})
        )

        async with WhoopClient(
            client_id="cid",
            client_secret="csecret",
            token_store=token_store,
            sleep_fn=_noop_sleep,
        ) as client:
            await client.list_recoveries()

        assert refresh_route.call_count == 1
        assert api_route.call_count == 1
        assert api_route.calls[0].request.headers["Authorization"] == "Bearer access-new-111"

        saved = token_store.load()
        assert saved is not None
        assert saved.access_token == "access-new-111"
        assert saved.refresh_token == "refresh-rotated-222"
        mode = stat.S_IMODE(token_store.path.stat().st_mode)
        assert mode == 0o600

    @respx.mock
    async def test_concurrent_requests_trigger_only_one_refresh(
        self, token_store: TokenStore, expired_tokens: TokenData
    ) -> None:
        token_store.save(expired_tokens)
        refresh_count = 0

        async def _slow_refresh(_request: httpx.Request) -> httpx.Response:
            nonlocal refresh_count
            refresh_count += 1
            await asyncio.sleep(0.05)
            return httpx.Response(
                200,
                json={
                    "access_token": "access-concurrent-ok",
                    "refresh_token": "refresh-concurrent-rotated",
                    "expires_in": 3600,
                    "scope": "read:recovery offline",
                    "token_type": "Bearer",
                },
            )

        respx.post(TOKEN_URL).mock(side_effect=_slow_refresh)
        respx.get(f"{API_BASE_URL}/v2/recovery").mock(
            return_value=httpx.Response(200, json={"records": [], "next_token": None})
        )

        async with WhoopClient(
            client_id="cid",
            client_secret="csecret",
            token_store=token_store,
            sleep_fn=_noop_sleep,
        ) as client:
            await asyncio.gather(*(client.list_recoveries() for _ in range(5)))

        assert refresh_count == 1

    @respx.mock
    async def test_401_refreshes_once_and_retries_once(
        self, token_store: TokenStore, valid_tokens: TokenData
    ) -> None:
        token_store.save(valid_tokens)
        refresh_route = respx.post(TOKEN_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "access_token": "access-after-401",
                    "refresh_token": "refresh-after-401",
                    "expires_in": 3600,
                    "scope": "read:recovery offline",
                    "token_type": "Bearer",
                },
            )
        )
        api_route = respx.get(f"{API_BASE_URL}/v2/user/measurement/body").mock(
            side_effect=[
                httpx.Response(401, json={"error": "invalid_token"}),
                httpx.Response(200, json={"height_meter": 1.8, "weight_kilogram": 75.0}),
            ]
        )

        async with WhoopClient(
            client_id="cid",
            client_secret="csecret",
            token_store=token_store,
            sleep_fn=_noop_sleep,
        ) as client:
            body = await client.get_body_measurements()

        assert refresh_route.call_count == 1
        assert api_route.call_count == 2
        assert body["height_meter"] == 1.8


class TestRetriesAndErrors:
    @respx.mock
    async def test_429_honors_retry_after(
        self, token_store: TokenStore, valid_tokens: TokenData
    ) -> None:
        token_store.save(valid_tokens)
        slept: list[float] = []

        async def _record_sleep(seconds: float) -> None:
            slept.append(seconds)

        respx.get(f"{API_BASE_URL}/v2/cycle").mock(
            side_effect=[
                httpx.Response(429, headers={"Retry-After": "3"}),
                httpx.Response(200, json={"records": [{"id": 99}], "next_token": None}),
            ]
        )

        async with WhoopClient(
            token_store=token_store,
            max_retries=3,
            sleep_fn=_record_sleep,
        ) as client:
            res = await client.list_cycles()

        assert slept == [3.0]
        assert res["count"] == 1

    @respx.mock
    async def test_404_returns_graceful_not_found(
        self, token_store: TokenStore, valid_tokens: TokenData
    ) -> None:
        token_store.save(valid_tokens)
        respx.get(f"{API_BASE_URL}/v2/cycle/999").mock(return_value=httpx.Response(404))
        respx.get(f"{API_BASE_URL}/v2/activity/sleep/abc").mock(return_value=httpx.Response(404))
        respx.get(f"{API_BASE_URL}/v2/activity/workout/xyz").mock(return_value=httpx.Response(404))
        respx.get(f"{API_BASE_URL}/v2/cycle/999/sleep").mock(return_value=httpx.Response(404))
        respx.get(f"{API_BASE_URL}/v2/cycle/999/recovery").mock(return_value=httpx.Response(404))

        async with WhoopClient(token_store=token_store, sleep_fn=_noop_sleep) as client:
            assert (await client.get_cycle("999"))["found"] is False
            assert (await client.get_sleep("abc"))["found"] is False
            assert (await client.get_workout("xyz"))["found"] is False
            assert (await client.get_cycle_sleep("999"))["found"] is False
            assert (await client.get_cycle_recovery("999"))["found"] is False

    @respx.mock
    async def test_get_latest_recovery_picks_first_scored(
        self, token_store: TokenStore, valid_tokens: TokenData
    ) -> None:
        token_store.save(valid_tokens)
        respx.get(f"{API_BASE_URL}/v2/recovery").mock(
            return_value=httpx.Response(
                200,
                json={
                    "records": [
                        {"cycle_id": 2, "score_state": "PENDING_SCORE", "score": None},
                        {
                            "cycle_id": 1,
                            "sleep_id": "s1",
                            "score_state": "SCORED",
                            "score": {
                                "recovery_score": 82.0,
                                "hrv_rmssd_milli": 74.5,
                                "resting_heart_rate": 51.0,
                                "spo2_percentage": 97.5,
                                "skin_temp_celsius": 33.4,
                                "user_calibrating": False,
                            },
                        },
                    ],
                    "next_token": None,
                },
            )
        )
        async with WhoopClient(token_store=token_store, sleep_fn=_noop_sleep) as client:
            latest = await client.get_latest_recovery()

        assert latest["found"] is True
        assert latest["recovery_score"] == 82.0
        assert latest["hrv_rmssd_milli"] == 74.5
        assert latest["resting_heart_rate"] == 51.0

    @respx.mock
    async def test_get_latest_recovery_when_none_scored(
        self, token_store: TokenStore, valid_tokens: TokenData
    ) -> None:
        token_store.save(valid_tokens)
        respx.get(f"{API_BASE_URL}/v2/recovery").mock(
            return_value=httpx.Response(
                200,
                json={
                    "records": [{"cycle_id": 2, "score_state": "UNSCORABLE"}],
                    "next_token": None,
                },
            )
        )
        async with WhoopClient(token_store=token_store, sleep_fn=_noop_sleep) as client:
            latest = await client.get_latest_recovery()

        assert latest["found"] is False
        assert latest["recovery_score"] is None
        assert "note" in latest

    def test_auth_status_never_exposes_tokens(
        self, token_store: TokenStore, valid_tokens: TokenData
    ) -> None:
        token_store.save(valid_tokens)
        client = WhoopClient(token_store=token_store)
        status = client.auth_status()
        assert status["authenticated"] is True
        assert "read:recovery" in status["scopes"]
        assert valid_tokens.access_token not in str(status)
        assert valid_tokens.refresh_token not in str(status)
        assert status["expired"] is False
        assert time.time() < valid_tokens.expires_at
