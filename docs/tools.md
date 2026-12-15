# Tools Reference

All 13 MCP tools in `whoop-mcp` are **read-only** and annotated with `readOnlyHint=True` and `openWorldHint=True`.

## Common collection parameters

`list_recoveries`, `list_cycles`, `list_sleeps`, and `list_workouts` share the same pagination and date-range parameters:

| Parameter | Type | Default | Notes |
|---|---|---|---|
| `start` | `string \| null` | `null` | Inclusive ISO date (`YYYY-MM-DD`, start of day UTC) or ISO datetime |
| `end` | `string \| null` | `null` | Exclusive ISO date or ISO datetime (must be strictly after `start`) |
| `limit` | `int` | `10` | Records per page (`1`–`25`) |
| `next_token` | `string \| null` | `null` | Resume cursor from a previous call |
| `all_pages` | `bool` | `false` | Follow `next_token` until exhausted or a cap is reached |
| `max_pages` | `int` | `40` | Page cap when `all_pages=true` (hard cap `200`) |
| `max_records` | `int` | `1000` | Record cap when `all_pages=true` (hard cap `10000`) |

Records are sorted newest first. Empty results return `records: []` with a friendly `note` (never an error).

---

## Collection tools

### `list_recoveries`

Returns recovery records (`recovery_score`, `resting_heart_rate`, `hrv_rmssd_milli`, `spo2_percentage`, `skin_temp_celsius`, `user_calibrating`, `score_state`).

```json
{
  "records": [
    {
      "cycle_id": 100001,
      "sleep_id": "11111111-2222-3333-4444-555555555555",
      "score_state": "SCORED",
      "score": {
        "user_calibrating": false,
        "recovery_score": 81.0,
        "resting_heart_rate": 52.0,
        "hrv_rmssd_milli": 76.4,
        "spo2_percentage": 97.2,
        "skin_temp_celsius": 33.5
      }
    }
  ],
  "count": 1,
  "next_token": null,
  "truncated": false,
  "pages_fetched": 1
}
```

### `list_cycles`

Returns physiological cycles (`strain`, `kilojoule`, `average_heart_rate`, `max_heart_rate`).

### `list_sleeps`

Returns sleep records (sleep stages, efficiency, respiratory rate, sleep performance).

### `list_workouts`

Returns workouts (`sport_name`, `score.strain`, `score.zone_durations`, `average_heart_rate`, `max_heart_rate`).

---

## Single-resource tools

Each returns the WHOOP v2 object, or `{"found": false, ..., "note": "..."}` on `404`.
ID arguments accept a string or an integer of any size; they are handled as strings
internally and are never narrowed to 32 bits. In API v2, sleep and workout IDs are
UUID strings; cycle IDs are integers.

- **`get_cycle(cycle_id)`** — `GET /v2/cycle/{cycleId}`
- **`get_sleep(sleep_id)`** — `GET /v2/activity/sleep/{sleepId}`
- **`get_workout(workout_id)`** — `GET /v2/activity/workout/{workoutId}`
- **`get_cycle_sleep(cycle_id)`** — `GET /v2/cycle/{cycleId}/sleep`
- **`get_cycle_recovery(cycle_id)`** — `GET /v2/cycle/{cycleId}/recovery`

### Cycle IDs above 2^31 (negative cycle IDs)

WHOOP serializes cycle IDs as **signed 32-bit integers**. The ID sequence passed
2^31 in December 2026, so new cycles come back from WHOOP itself with a negative
`id` / `cycle_id` (for example `-2145071481`, which is the wrapped form of
`2149895815` = `-2145071481 + 2^32`). `whoop-mcp` passes these values through
unchanged; it does not cast or rewrite IDs.

- Pass the ID exactly as a list tool returned it (negative values are valid).
- If you pass the other spelling, `get_cycle`, `get_cycle_sleep`, and
  `get_cycle_recovery` retry once with the 32-bit alias when the first request
  returns `404` (WHOOP's recovery endpoint only accepts the negative form).
- Sort records by `start` or `created_at`, not by numeric ID: new negative IDs
  sort below older positive ones (WHOOP's `/v2/recovery` listing does this too).

---

## Summary & user tools

### `get_latest_recovery`

Fetches recent recoveries and returns a compact summary of the most recent `SCORED` recovery (or null fields with a `note` if none is scored).

```json
{
  "found": true,
  "cycle_id": 100001,
  "sleep_id": "11111111-2222-3333-4444-555555555555",
  "score_state": "SCORED",
  "recovery_score": 81.0,
  "hrv_rmssd_milli": 76.4,
  "resting_heart_rate": 52.0,
  "spo2_percentage": 97.2,
  "skin_temp_celsius": 33.5,
  "user_calibrating": false
}
```

### `get_profile`

Returns basic user profile (`user_id`, `first_name`, `last_name`, `email`) from `GET /v2/user/profile/basic`. Returned to the caller only; never logged.

### `get_body_measurements`

Returns `height_meter`, `weight_kilogram`, and `max_heart_rate` from `GET /v2/user/measurement/body`.

### `auth_status`

Returns whether tokens exist, granted scopes, and the access-token expiry — never token values.

| Parameter | Type | Default | Notes |
|---|---|---|---|
| `refresh_if_expired` | `bool` | `true` | Refresh an expired access token first, through the same locked refresh path as data calls, so `expires_at` is the real current expiry. `false` reports the stored file with no network call. |

WHOOP access tokens last about an hour. Between requests the stored access token
can be expired; that is normal, because every data call refreshes it first and
saves the new expiry and rotated refresh token. With the default
`refresh_if_expired=true`, a dead refresh token shows up here as `refresh_error`
(re-run `whoop-mcp auth login`) instead of on the next data call.

| Field | Meaning |
|---|---|
| `expires_at` | Access-token expiry (UTC) |
| `expires_in_seconds` | Seconds until expiry (negative if expired) |
| `expired` | Access token is past `expires_at` |
| `obtained_at` | When the current access token was issued (`null` for token files written before 0.2.1) |
| `auto_refresh` | A refresh token is stored, so expired access tokens refresh automatically |
| `refreshed` | This call refreshed the token |
| `refresh_error` | Present only if the refresh attempt failed (redacted) |

```json
{
  "authenticated": true,
  "token_file": "/data/tokens.json",
  "scopes": [
    "read:recovery",
    "read:cycles",
    "read:sleep",
    "read:workout",
    "read:profile",
    "read:body_measurement",
    "offline"
  ],
  "expires_at": "2026-12-09T23:00:00Z",
  "expires_in_seconds": 3542,
  "expired": false,
  "obtained_at": "2026-12-09T22:00:00Z",
  "auto_refresh": true,
  "refreshed": true
}
```
