"""Async WHOOP Developer API v2 client with token refresh, locking, and retries."""

from __future__ import annotations

import asyncio
import email.utils
import logging
import os
import random
import re
import time
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx

from whoop_mcp import __version__
from whoop_mcp.metrics import get_metrics
from whoop_mcp.redact import redact_secrets
from whoop_mcp.tokens import TokenData, TokenStore

logger = logging.getLogger("whoop_mcp")

API_BASE_URL = "https://api.prod.whoop.com/developer"
AUTH_URL = "https://api.prod.whoop.com/oauth/oauth2/auth"
TOKEN_URL = "https://api.prod.whoop.com/oauth/oauth2/token"

DEFAULT_SCOPES = (
    "read:recovery",
    "read:cycles",
    "read:sleep",
    "read:workout",
    "read:profile",
    "read:body_measurement",
    "offline",
)

USER_AGENT = f"whoop-mcp/{__version__} (+https://github.com/pfrederiksen/whoop-mcp)"

DEFAULT_MAX_RETRIES = 5
DEFAULT_TIMEOUT = 30.0
REFRESH_LEEWAY_SECONDS = 60.0
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})

MIN_LIMIT = 1
DEFAULT_LIMIT = 10
MAX_LIMIT = 25

DEFAULT_MAX_PAGES = 40
HARD_MAX_PAGES = 200
DEFAULT_MAX_RECORDS = 1000
HARD_MAX_RECORDS = 10000

_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_INT_ID_RE = re.compile(r"^-?\d{1,20}$")

_INT32_SPAN = 2**32
_INT32_MIN = -(2**31)
_UINT32_MAX = 2**32 - 1

# Shared per-path asyncio locks so concurrent requests in the same process
# coordinate token refreshes even across separate WhoopClient instances.
_PROCESS_REFRESH_LOCKS: dict[Path, asyncio.Lock] = {}


def _get_refresh_lock(token_path: Path) -> asyncio.Lock:
    resolved = token_path.resolve()
    lock = _PROCESS_REFRESH_LOCKS.get(resolved)
    if lock is None:
        lock = asyncio.Lock()
        _PROCESS_REFRESH_LOCKS[resolved] = lock
    return lock


class WhoopError(Exception):
    """User-facing WHOOP API or input validation error."""


class WhoopAuthError(WhoopError):
    """Authentication or token refresh error."""


def parse_iso_timestamp(value: str, *, field_name: str = "timestamp") -> str:
    """Parse an ISO 8601 date (YYYY-MM-DD) or datetime into UTC ISO 8601 (Z).

    Date-only values are interpreted as start of day UTC (``T00:00:00Z``).
    Naive datetimes are assumed to be UTC.
    """
    text = str(value).strip()
    if not text:
        raise WhoopError(f"{field_name} must not be empty")
    if _DATE_ONLY_RE.match(text):
        try:
            d = date.fromisoformat(text)
        except ValueError as exc:
            raise WhoopError(
                f"Invalid {field_name} '{value}'. Use ISO date (YYYY-MM-DD) or datetime."
            ) from exc
        return f"{d.isoformat()}T00:00:00Z"
    normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise WhoopError(
            f"Invalid {field_name} '{value}'. Use ISO date (YYYY-MM-DD) or datetime."
        ) from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    else:
        dt = dt.astimezone(UTC)
    return dt.isoformat().replace("+00:00", "Z")


def validate_time_range(
    start: str | None,
    end: str | None,
) -> tuple[str | None, str | None]:
    """Normalize optional ``start`` and ``end`` timestamps and validate ``start < end``."""
    start_iso = parse_iso_timestamp(start, field_name="start") if start is not None else None
    end_iso = parse_iso_timestamp(end, field_name="end") if end is not None else None
    if start_iso is not None and end_iso is not None:
        s_dt = datetime.fromisoformat(start_iso.replace("Z", "+00:00"))
        e_dt = datetime.fromisoformat(end_iso.replace("Z", "+00:00"))
        if s_dt >= e_dt:
            raise WhoopError(f"start ({start_iso}) must be strictly before end ({end_iso})")
    return start_iso, end_iso


def validate_resource_id(value: str | int, *, name: str = "id") -> str:
    """Normalize a WHOOP resource ID to a string without any integer narrowing.

    Accepts integers of any size (Python ints are arbitrary precision) or strings
    such as UUIDs. IDs are always handled as strings internally so values above
    2**31 (or 2**53) are never truncated or rounded.
    """
    if isinstance(value, bool):
        raise WhoopError(f"Invalid {name}: must be a string or integer, not a boolean")
    text = str(value).strip()
    if not text or not _ID_RE.fullmatch(text):
        raise WhoopError(f"Invalid {name}: must be 1-128 alphanumeric, '-', or '_' characters")
    return text


def int32_alias(resource_id: str) -> str | None:
    """Return the other 32-bit spelling of a numeric ID, or ``None``.

    WHOOP serializes cycle IDs as signed 32-bit integers, so once the sequence
    passed 2**31 new IDs come back negative (for example ``-2145071481`` is the
    wrapped form of ``2149895815``). Some endpoints only accept one spelling, so
    single-resource lookups retry with the alias after a ``404``.
    """
    if not _INT_ID_RE.fullmatch(resource_id):
        return None
    number = int(resource_id)
    if 2**31 <= number <= _UINT32_MAX:
        return str(number - _INT32_SPAN)
    if _INT32_MIN <= number < 0:
        return str(number + _INT32_SPAN)
    return None


def _parse_retry_after(header_value: str | None) -> float | None:
    if not header_value:
        return None
    text = header_value.strip()
    if not text:
        return None
    try:
        seconds = float(text)
        return max(0.0, seconds)
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return max(0.0, dt.timestamp() - time.time())
    except (TypeError, ValueError):
        return None


def _env_int(name: str, default: int, *, minimum: int = 0) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return max(minimum, int(raw.strip()))
    except ValueError:
        return default


def _env_float(name: str, default: float, *, minimum: float = 0.1) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return max(minimum, float(raw.strip()))
    except ValueError:
        return default


class WhoopClient:
    """Async client for WHOOP Developer API v2."""

    def __init__(
        self,
        *,
        client_id: str | None = None,
        client_secret: str | None = None,
        token_store: TokenStore | None = None,
        max_retries: int | None = None,
        timeout: float | None = None,
        base_url: str = API_BASE_URL,
        token_url: str = TOKEN_URL,
        sleep_fn: Any | None = None,
    ) -> None:
        self.client_id = (
            client_id if client_id is not None else os.environ.get("WHOOP_CLIENT_ID", "")
        ).strip()
        self.client_secret = (
            client_secret
            if client_secret is not None
            else os.environ.get("WHOOP_CLIENT_SECRET", "")
        ).strip()
        self.token_store = token_store or TokenStore()
        self.max_retries = (
            max_retries
            if max_retries is not None
            else _env_int("WHOOP_MAX_RETRIES", DEFAULT_MAX_RETRIES, minimum=0)
        )
        self.timeout = (
            timeout
            if timeout is not None
            else _env_float("WHOOP_TIMEOUT", DEFAULT_TIMEOUT, minimum=1.0)
        )
        self.base_url = base_url.rstrip("/")
        self.token_url = token_url
        self._sleep = sleep_fn or asyncio.sleep
        self._http: httpx.AsyncClient | None = None

    async def __aenter__(self) -> WhoopClient:
        self._http = httpx.AsyncClient(
            timeout=self.timeout,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    def _get_http(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(
                timeout=self.timeout,
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            )
        return self._http

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    def _require_client_credentials(self) -> tuple[str, str]:
        if not self.client_id or not self.client_secret:
            raise WhoopAuthError(
                "WHOOP_CLIENT_ID and WHOOP_CLIENT_SECRET must be set to refresh tokens."
            )
        return self.client_id, self.client_secret

    async def _get_valid_tokens(self) -> TokenData:
        tokens = self.token_store.load()
        if tokens is None:
            raise WhoopAuthError(
                f"No WHOOP tokens found at {self.token_store.path}. "
                "Run `whoop-mcp auth login` to authenticate."
            )
        if tokens.is_expired(leeway_seconds=REFRESH_LEEWAY_SECONDS):
            return await self.refresh_tokens(failed_access_token=tokens.access_token)
        return tokens

    async def refresh_tokens(
        self,
        *,
        force: bool = False,
        failed_access_token: str | None = None,
    ) -> TokenData:
        """Refresh the OAuth2 access token under both asyncio and fcntl file locks.

        WHOOP rotates refresh tokens on every refresh and invalidates the previous
        one. Re-checking disk state after acquiring locks prevents double-refreshing
        under concurrent requests.
        """
        async_lock = _get_refresh_lock(self.token_store.path)
        async with async_lock:
            with self.token_store.file_lock():
                current = self.token_store.load()
                if current is None:
                    raise WhoopAuthError(
                        f"No WHOOP tokens found at {self.token_store.path}. "
                        "Run `whoop-mcp auth login` to authenticate."
                    )

                # If another task/process already rotated the token, reuse it.
                if (
                    not force
                    and failed_access_token is not None
                    and current.access_token != failed_access_token
                    and not current.is_expired(leeway_seconds=REFRESH_LEEWAY_SECONDS)
                ):
                    return current

                if (
                    not force
                    and failed_access_token is None
                    and not current.is_expired(leeway_seconds=REFRESH_LEEWAY_SECONDS)
                ):
                    return current

                client_id, client_secret = self._require_client_credentials()
                http = self._get_http()
                try:
                    resp = await http.post(
                        self.token_url,
                        data={
                            "grant_type": "refresh_token",
                            "refresh_token": current.refresh_token,
                            "client_id": client_id,
                            "client_secret": client_secret,
                            "scope": "offline",
                        },
                        headers={"Content-Type": "application/x-www-form-urlencoded"},
                    )
                except httpx.HTTPError as exc:
                    get_metrics().record_token_refresh(success=False)
                    raise WhoopAuthError(
                        f"Token refresh network error: {redact_secrets(str(exc))}"
                    ) from exc

                if resp.status_code >= 400:
                    get_metrics().record_token_refresh(success=False)
                    detail = ""
                    try:
                        err_json = resp.json()
                        detail = str(
                            err_json.get("error_description")
                            or err_json.get("error")
                            or ""
                        )
                    except ValueError:
                        detail = resp.text[:200]
                    safe_detail = redact_secrets(detail, client_secret, current.refresh_token)
                    raise WhoopAuthError(
                        f"Token refresh failed (HTTP {resp.status_code}): {safe_detail}. "
                        "Re-authenticate with `whoop-mcp auth login`."
                    )

                try:
                    payload = resp.json()
                    new_tokens = TokenData.from_token_response(payload, previous=current)
                except (ValueError, KeyError) as exc:
                    get_metrics().record_token_refresh(success=False)
                    raise WhoopAuthError(
                        f"Invalid token refresh response: {exc}"
                    ) from exc

                self.token_store.save(new_tokens)
                get_metrics().record_token_refresh(success=True)
                logger.info(
                    "Refreshed WHOOP access token (expires at %s; refresh token %s)",
                    new_tokens.expires_at_iso(),
                    "rotated"
                    if new_tokens.refresh_token != current.refresh_token
                    else "unchanged",
                )
                return new_tokens

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        allow_404: bool = False,
    ) -> dict[str, Any] | None:
        """Perform an authenticated WHOOP API request with retry and 401 refresh."""
        url = f"{self.base_url}{path}"
        http = self._get_http()
        tokens = await self._get_valid_tokens()
        refreshed_on_401 = False

        for attempt in range(self.max_retries + 1):
            headers = {"Authorization": f"Bearer {tokens.access_token}"}
            try:
                resp = await http.request(method, url, params=params, headers=headers)
            except (httpx.TimeoutException, httpx.NetworkError) as exc:
                get_metrics().record_api_error(
                    "timeout" if isinstance(exc, httpx.TimeoutException) else "network"
                )
                if attempt < self.max_retries:
                    delay = self._backoff_delay(attempt)
                    logger.warning(
                        "WHOOP request %s %s failed (%s); retrying in %.2fs (%d/%d)",
                        method,
                        path,
                        type(exc).__name__,
                        delay,
                        attempt + 1,
                        self.max_retries,
                    )
                    await self._sleep(delay)
                    continue
                raise WhoopError(
                    f"WHOOP API request failed after {self.max_retries + 1} attempts: "
                    f"{redact_secrets(str(exc))}"
                ) from exc

            if resp.status_code >= 400 and not (
                resp.status_code == 404 and allow_404
            ):
                get_metrics().record_api_error(resp.status_code)

            if resp.status_code == 401 and not refreshed_on_401:
                refreshed_on_401 = True
                logger.info("Received 401 from WHOOP API; refreshing token and retrying once")
                tokens = await self.refresh_tokens(failed_access_token=tokens.access_token)
                continue

            if resp.status_code == 404 and allow_404:
                return None

            if resp.status_code in RETRYABLE_STATUS and attempt < self.max_retries:
                retry_after = (
                    _parse_retry_after(resp.headers.get("Retry-After"))
                    if resp.status_code == 429
                    else None
                )
                delay = retry_after if retry_after is not None else self._backoff_delay(attempt)
                logger.warning(
                    "WHOOP API returned HTTP %d for %s; retrying in %.2fs (%d/%d)",
                    resp.status_code,
                    path,
                    delay,
                    attempt + 1,
                    self.max_retries,
                )
                await self._sleep(delay)
                continue

            if resp.status_code == 401:
                raise WhoopAuthError(
                    "WHOOP API returned HTTP 401 Unauthorized after token refresh. "
                    "Re-authenticate with `whoop-mcp auth login`."
                )

            if resp.status_code >= 400:
                detail = redact_secrets(resp.text[:300], tokens.access_token)
                raise WhoopError(f"WHOOP API error (HTTP {resp.status_code}): {detail}")

            if resp.status_code == 204 or not resp.content:
                get_metrics().record_successful_fetch()
                return {}
            try:
                data = resp.json()
            except ValueError as exc:
                raise WhoopError(f"WHOOP API returned invalid JSON: {exc}") from exc
            get_metrics().record_successful_fetch()
            return data if isinstance(data, dict) else {"data": data}

        raise WhoopError(f"WHOOP API request exhausted retries for {path}")

    @staticmethod
    def _backoff_delay(attempt: int) -> float:
        base = min(30.0, 0.5 * (2**attempt))
        return base + random.uniform(0.0, min(1.0, base * 0.25))

    async def list_collection(
        self,
        path: str,
        *,
        start: str | None = None,
        end: str | None = None,
        limit: int = DEFAULT_LIMIT,
        next_token: str | None = None,
        all_pages: bool = False,
        max_pages: int = DEFAULT_MAX_PAGES,
        max_records: int = DEFAULT_MAX_RECORDS,
    ) -> dict[str, Any]:
        """Fetch a paginated WHOOP v2 collection with optional auto-pagination."""
        if not isinstance(limit, int) or isinstance(limit, bool) or not (
            MIN_LIMIT <= limit <= MAX_LIMIT
        ):
            raise WhoopError(f"limit must be an integer between {MIN_LIMIT} and {MAX_LIMIT}")
        if not isinstance(max_pages, int) or isinstance(max_pages, bool) or max_pages < 1:
            raise WhoopError("max_pages must be a positive integer")
        if not isinstance(max_records, int) or isinstance(max_records, bool) or max_records < 1:
            raise WhoopError("max_records must be a positive integer")

        effective_max_pages = min(max_pages, HARD_MAX_PAGES)
        effective_max_records = min(max_records, HARD_MAX_RECORDS)
        start_iso, end_iso = validate_time_range(start, end)

        records: list[Any] = []
        cursor = next_token
        pages_fetched = 0
        truncated = False

        while True:
            params: dict[str, Any] = {"limit": limit}
            if start_iso is not None:
                params["start"] = start_iso
            if end_iso is not None:
                params["end"] = end_iso
            if cursor:
                params["nextToken"] = cursor

            page = await self._request("GET", path, params=params)
            assert page is not None
            pages_fetched += 1
            page_records = page.get("records") or []
            cursor = page.get("next_token") or None

            records.extend(page_records)

            if len(records) >= effective_max_records:
                if len(records) > effective_max_records:
                    records = records[:effective_max_records]
                    truncated = True
                elif cursor is not None:
                    truncated = True
                break

            if not all_pages:
                truncated = cursor is not None
                break

            if cursor is None:
                break

            if pages_fetched >= effective_max_pages:
                truncated = True
                break

        result: dict[str, Any] = {
            "records": records,
            "count": len(records),
            "next_token": cursor,
            "truncated": truncated,
            "pages_fetched": pages_fetched,
        }
        if not records:
            result["note"] = (
                "No data found in the requested range "
                "(the WHOOP device may not have been worn or no records were scored yet)."
            )
        return result

    # --- Collection endpoints ---

    async def list_recoveries(self, **kwargs: Any) -> dict[str, Any]:
        return await self.list_collection("/v2/recovery", **kwargs)

    async def list_cycles(self, **kwargs: Any) -> dict[str, Any]:
        return await self.list_collection("/v2/cycle", **kwargs)

    async def list_sleeps(self, **kwargs: Any) -> dict[str, Any]:
        return await self.list_collection("/v2/activity/sleep", **kwargs)

    async def list_workouts(self, **kwargs: Any) -> dict[str, Any]:
        return await self.list_collection("/v2/activity/workout", **kwargs)

    # --- Single-resource endpoints ---

    async def _get_cycle_resource(
        self, cycle_id: str | int, suffix: str = ""
    ) -> tuple[str, dict[str, Any] | None]:
        """GET ``/v2/cycle/{id}{suffix}``, retrying the 32-bit alias on ``404``."""
        cid = validate_resource_id(cycle_id, name="cycle_id")
        data = await self._request("GET", f"/v2/cycle/{cid}{suffix}", allow_404=True)
        if data is None:
            alias = int32_alias(cid)
            if alias is not None:
                data = await self._request("GET", f"/v2/cycle/{alias}{suffix}", allow_404=True)
        return cid, data

    async def get_cycle(self, cycle_id: str | int) -> dict[str, Any]:
        cid, data = await self._get_cycle_resource(cycle_id)
        if data is None:
            return {"found": False, "cycle_id": cid, "note": f"Cycle {cid} not found."}
        return data

    async def get_sleep(self, sleep_id: str | int) -> dict[str, Any]:
        sid = validate_resource_id(sleep_id, name="sleep_id")
        data = await self._request("GET", f"/v2/activity/sleep/{sid}", allow_404=True)
        if data is None:
            return {"found": False, "sleep_id": sid, "note": f"Sleep {sid} not found."}
        return data

    async def get_workout(self, workout_id: str | int) -> dict[str, Any]:
        wid = validate_resource_id(workout_id, name="workout_id")
        data = await self._request("GET", f"/v2/activity/workout/{wid}", allow_404=True)
        if data is None:
            return {"found": False, "workout_id": wid, "note": f"Workout {wid} not found."}
        return data

    async def get_cycle_sleep(self, cycle_id: str | int) -> dict[str, Any]:
        cid, data = await self._get_cycle_resource(cycle_id, "/sleep")
        if data is None:
            return {
                "found": False,
                "cycle_id": cid,
                "note": f"No sleep found for cycle {cid}.",
            }
        return data

    async def get_cycle_recovery(self, cycle_id: str | int) -> dict[str, Any]:
        cid, data = await self._get_cycle_resource(cycle_id, "/recovery")
        if data is None:
            return {
                "found": False,
                "cycle_id": cid,
                "note": f"No recovery found for cycle {cid}.",
            }
        return data

    # --- Compact summary ---

    async def get_latest_recovery(self) -> dict[str, Any]:
        page = await self.list_recoveries(limit=10)
        for rec in page.get("records", []):
            if rec.get("score_state") == "SCORED" and isinstance(rec.get("score"), dict):
                score = rec["score"]
                return {
                    "found": True,
                    "cycle_id": rec.get("cycle_id"),
                    "sleep_id": rec.get("sleep_id"),
                    "score_state": rec.get("score_state"),
                    "created_at": rec.get("created_at"),
                    "updated_at": rec.get("updated_at"),
                    "recovery_score": score.get("recovery_score"),
                    "hrv_rmssd_milli": score.get("hrv_rmssd_milli"),
                    "resting_heart_rate": score.get("resting_heart_rate"),
                    "spo2_percentage": score.get("spo2_percentage"),
                    "skin_temp_celsius": score.get("skin_temp_celsius"),
                    "user_calibrating": score.get("user_calibrating"),
                }
        return {
            "found": False,
            "recovery_score": None,
            "hrv_rmssd_milli": None,
            "resting_heart_rate": None,
            "spo2_percentage": None,
            "skin_temp_celsius": None,
            "note": (
                "No scored recovery found in recent records "
                "(device may not have been worn or recovery is still pending)."
            ),
        }

    # --- User endpoints ---

    async def get_profile(self) -> dict[str, Any]:
        data = await self._request("GET", "/v2/user/profile/basic")
        return data or {}

    async def get_body_measurements(self) -> dict[str, Any]:
        data = await self._request("GET", "/v2/user/measurement/body")
        return data or {}

    # --- Auth status & CLI-only revoke ---

    def auth_status(self) -> dict[str, Any]:
        """Return stored token metadata without network calls or token values.

        ``expires_at`` / ``expired`` describe the short-lived access token as
        stored on disk. An expired access token is normal between requests: the
        next API call refreshes it with the refresh token and persists the new
        expiry. Use :meth:`check_auth` to refresh first and report live state.
        """
        tokens = self.token_store.load()
        if tokens is None:
            return {
                "authenticated": False,
                "token_file": str(self.token_store.path),
                "scopes": [],
                "expires_at": None,
                "expires_in_seconds": None,
                "expired": None,
                "obtained_at": None,
                "auto_refresh": False,
            }
        return {
            "authenticated": True,
            "token_file": str(self.token_store.path),
            "scopes": tokens.scopes_list(),
            "expires_at": tokens.expires_at_iso(),
            "expires_in_seconds": tokens.expires_in_seconds(),
            "expired": tokens.is_expired(leeway_seconds=0.0),
            "obtained_at": tokens.obtained_at_iso(),
            "auto_refresh": bool(tokens.refresh_token),
        }

    async def check_auth(self, *, refresh_if_expired: bool = True) -> dict[str, Any]:
        """Report auth state, refreshing an expired access token first.

        Uses the same locked refresh path as API calls, so the reported
        ``expires_at`` is the real current expiry and a dead refresh token is
        detected (``refresh_error``) instead of surfacing on the next data call.
        Never raises for refresh failures and never returns token values.
        """
        status = self.auth_status()
        status["refreshed"] = False
        if not status["authenticated"] or not refresh_if_expired:
            return status
        tokens = self.token_store.load()
        if tokens is None or not tokens.is_expired(leeway_seconds=REFRESH_LEEWAY_SECONDS):
            return status
        try:
            await self.refresh_tokens()
        except WhoopError as exc:
            status["refresh_error"] = redact_secrets(str(exc))
            return status
        status = self.auth_status()
        status["refreshed"] = True
        return status

    async def revoke_access(self) -> None:
        """Revoke WHOOP OAuth access (CLI only — not exposed as an MCP tool)."""
        await self._request("DELETE", "/v2/user/access")
        self.token_store.delete()
