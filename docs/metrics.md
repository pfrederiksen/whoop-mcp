# Metrics (`GET /metrics`)

`whoop-mcp` exposes Prometheus-format metrics at **`GET /metrics`** on the same
port as `/mcp` (container port `8000`, host port `8001` in the default
`docker-compose.yml`). The exposition is served as
`text/plain; version=0.0.4` and works with Prometheus, VictoriaMetrics, and any
other scraper that reads the Prometheus text format.

Metrics are **process-local**: counters and histograms reset to zero when the
container restarts. Use `rate()` / `increase()` in queries so resets are handled
correctly.

## Endpoint security

| Check | `/mcp` | `/health` | `/metrics` |
| --- | --- | --- | --- |
| `MCP_AUTH_TOKEN` bearer auth | required when set | bypassed | **bypassed** |
| `MCP_ALLOWED_HOSTS` DNS-rebinding check | enforced | not applied | **not applied** |

- `/metrics` is listed in the same public-path set as `/health` in the optional
  bearer middleware, so scrapers do not need `MCP_AUTH_TOKEN`.
- The DNS-rebinding `Host` check in the MCP SDK only wraps the streamable-HTTP
  transport route (`/mcp`). Custom routes such as `/health` and `/metrics` are
  served directly by the Starlette app, so a scraper that sends an IP address in
  the `Host` header is not rejected with `421`. You do **not** need to add the
  scraper to `MCP_ALLOWED_HOSTS`.
- Because `/metrics` is unauthenticated, bind the port to loopback, a LAN, or
  your tailnet only. Never expose it to the public internet. Labels and values
  are limited to counts and timings (see below), but the endpoint still reveals
  usage volume.

## Metrics reference

| Metric | Type | Labels | Meaning |
| --- | --- | --- | --- |
| `whoop_mcp_tool_calls_total` | counter | `tool`, `outcome` | MCP tool calls. `outcome` is `success`, `error`, or `invalid_arguments` (unknown argument keys rejected before dispatch). |
| `whoop_mcp_tool_call_duration_seconds` | histogram | `tool` | Tool call duration, including pagination and any token refresh done during the call. Buckets: 5 ms … 60 s. |
| `whoop_mcp_api_errors_total` | counter | `status` | WHOOP API responses with an HTTP error status, labeled by the status code. `network` = connection error, `timeout` = request timeout. Every attempt is counted, including attempts that were retried. `404` returned as a graceful "not found" by single-record tools is not counted. |
| `whoop_mcp_api_rate_limited_total` | counter | — | WHOOP API responses with HTTP `429`. Also counted in `whoop_mcp_api_errors_total{status="429"}`. |
| `whoop_mcp_token_refreshes_total` | counter | — | Successful OAuth2 refresh-token exchanges (token rotated and saved). |
| `whoop_mcp_token_refresh_failures_total` | counter | — | Failed refresh-token exchanges (network error, HTTP error such as `invalid_grant`, or an invalid token response). |
| `whoop_mcp_last_successful_fetch_timestamp_seconds` | gauge | — | Unix timestamp of the last successful WHOOP API data fetch; `0` until the first success. |
| `whoop_mcp_build_info` | gauge | `version` | Always `1`; the label carries the running version. |

### Tool outcomes

- `success`: the tool returned a normal result (including empty `records: []`).
- `error`: the tool returned a JSON body with a top-level `error` key (for
  example an upstream WHOOP error or invalid date), or the MCP result had
  `isError: true`.
- `invalid_arguments`: the call used argument names the tool does not accept.
- The `tool` label only ever contains registered tool names. Calls to unknown
  tool names are recorded as `tool="unknown"` so arbitrary client input cannot
  create unbounded series.

### Label hygiene

Labels contain only tool names, fixed outcome strings, HTTP status codes, and
the build version. They never contain user IDs, profile data, health values,
tokens, client credentials, or request URLs/paths. This is covered by a unit
test.

## Sample output

```text
# HELP whoop_mcp_tool_calls_total MCP tool calls by tool name and outcome (success, error, invalid_arguments).
# TYPE whoop_mcp_tool_calls_total counter
whoop_mcp_tool_calls_total{tool="list_recoveries",outcome="success"} 12
# HELP whoop_mcp_api_errors_total WHOOP API responses with an error status by HTTP status (network = timeout or connection error). Includes retried attempts.
# TYPE whoop_mcp_api_errors_total counter
whoop_mcp_api_errors_total{status="429"} 1
# HELP whoop_mcp_last_successful_fetch_timestamp_seconds Unix timestamp of the last successful WHOOP API data fetch (0 if none yet).
# TYPE whoop_mcp_last_successful_fetch_timestamp_seconds gauge
whoop_mcp_last_successful_fetch_timestamp_seconds 1797000000
# HELP whoop_mcp_build_info Build information; value is always 1.
# TYPE whoop_mcp_build_info gauge
whoop_mcp_build_info{version="0.2.1"} 1
```

## Quick check

```bash
curl -s http://127.0.0.1:8001/metrics | grep '^whoop_mcp_'
```

## Sample scrape configuration

Prometheus (`prometheus.yml`):

```yaml
scrape_configs:
  - job_name: whoop-mcp
    scrape_interval: 60s
    metrics_path: /metrics
    static_configs:
      - targets: ["whoop.example.local:8001"]
```

VictoriaMetrics (`-promscrape.config`, same syntax):

```yaml
scrape_configs:
  - job_name: whoop-mcp
    scrape_interval: 60s
    static_configs:
      - targets: ["whoop.example.local:8001"]
```

If the scrape target sits on another host, make sure the published port is
reachable from the scraper (for example bind to the tailnet interface instead
of `127.0.0.1` in `docker-compose.yml`).

## Useful queries

```promql
# Tool call rate by tool
sum by (tool) (rate(whoop_mcp_tool_calls_total[5m]))

# Tool error ratio over 1h
sum(increase(whoop_mcp_tool_calls_total{outcome!="success"}[1h]))
  / sum(increase(whoop_mcp_tool_calls_total[1h]))

# p95 tool latency
histogram_quantile(0.95, sum by (le, tool) (rate(whoop_mcp_tool_call_duration_seconds_bucket[15m])))

# WHOOP API errors by status
sum by (status) (increase(whoop_mcp_api_errors_total[1h]))

# Seconds since the last successful WHOOP fetch
time() - whoop_mcp_last_successful_fetch_timestamp_seconds
```

Suggested alerts: `increase(whoop_mcp_token_refresh_failures_total[15m]) > 0`
(re-run `whoop-mcp auth login` if it persists) and
`increase(whoop_mcp_api_rate_limited_total[15m]) > 5`. Avoid alerting on
"seconds since last successful fetch" alone if the device is not worn and no
client is querying.

## stdio mode

`/metrics` is only available on the HTTP transports (`streamable-http`, `sse`).
In stdio mode no HTTP server is started.
