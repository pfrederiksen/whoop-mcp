"""Minimal Prometheus text exposition for whoop-mcp (no extra dependencies).

All series are process-local and reset when the process restarts. Labels carry
only tool names (from the registered tool set, or ``unknown``), fixed outcome
strings, and HTTP status codes: never user IDs, health values, or tokens.
"""

from __future__ import annotations

import math
import re
import threading
import time
from collections import defaultdict

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"

DEFAULT_BUCKETS: tuple[float, ...] = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
    30.0,
    60.0,
)

OUTCOME_SUCCESS = "success"
OUTCOME_ERROR = "error"
OUTCOME_INVALID_ARGUMENTS = "invalid_arguments"
UNKNOWN_TOOL = "unknown"

_STATUS_RE = re.compile(r"^[1-5][0-9]{2}$")


def _escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _fmt_labels(labels: tuple[tuple[str, str], ...]) -> str:
    if not labels:
        return ""
    inner = ",".join(f'{k}="{_escape_label(v)}"' for k, v in labels)
    return "{" + inner + "}"


def _fmt_value(value: float) -> str:
    if math.isinf(value):
        return "+Inf" if value > 0 else "-Inf"
    if float(value).is_integer():
        return str(int(value))
    return repr(float(value))


def normalize_status(status: int | str) -> str:
    """Return a bounded HTTP status label (3-digit code), or ``network``/``other``."""
    text = str(status).strip()
    if _STATUS_RE.match(text):
        return text
    if text in {"network", "timeout"}:
        return text
    return "other"


class _Counter:
    def __init__(self, name: str, help_text: str, labelnames: tuple[str, ...] = ()) -> None:
        self.name = name
        self.help_text = help_text
        self.labelnames = labelnames
        self.values: dict[tuple[str, ...], float] = {}
        if not labelnames:
            self.values[()] = 0.0

    def inc(self, *label_values: str, amount: float = 1.0) -> None:
        key = tuple(label_values)
        self.values[key] = self.values.get(key, 0.0) + amount

    def render(self) -> list[str]:
        lines = [f"# HELP {self.name} {self.help_text}", f"# TYPE {self.name} counter"]
        for key in sorted(self.values):
            labels = tuple(zip(self.labelnames, key, strict=True))
            lines.append(f"{self.name}{_fmt_labels(labels)} {_fmt_value(self.values[key])}")
        return lines


class _Gauge(_Counter):
    def set(self, value: float, *label_values: str) -> None:
        self.values[tuple(label_values)] = float(value)

    def render(self) -> list[str]:
        lines = super().render()
        lines[1] = f"# TYPE {self.name} gauge"
        return lines


class _Histogram:
    def __init__(
        self,
        name: str,
        help_text: str,
        labelnames: tuple[str, ...] = (),
        buckets: tuple[float, ...] = DEFAULT_BUCKETS,
    ) -> None:
        self.name = name
        self.help_text = help_text
        self.labelnames = labelnames
        self.buckets = tuple(sorted(buckets))
        self.bucket_counts: dict[tuple[str, ...], list[int]] = defaultdict(
            lambda: [0] * len(self.buckets)
        )
        self.sums: dict[tuple[str, ...], float] = defaultdict(float)
        self.counts: dict[tuple[str, ...], int] = defaultdict(int)

    def observe(self, value: float, *label_values: str) -> None:
        key = tuple(label_values)
        for i, bound in enumerate(self.buckets):
            if value <= bound:
                self.bucket_counts[key][i] += 1
        self.sums[key] += value
        self.counts[key] += 1

    def render(self) -> list[str]:
        lines = [f"# HELP {self.name} {self.help_text}", f"# TYPE {self.name} histogram"]
        for key in sorted(self.counts):
            base = list(zip(self.labelnames, key, strict=True))
            for bound, count in zip(self.buckets, self.bucket_counts[key], strict=True):
                cumulative = count
                le = "+Inf" if math.isinf(bound) else _fmt_value(bound)
                lines.append(
                    f"{self.name}_bucket{_fmt_labels(tuple(base + [('le', le)]))} {cumulative}"
                )
            lines.append(
                f"{self.name}_bucket{_fmt_labels(tuple(base + [('le', '+Inf')]))} "
                f"{self.counts[key]}"
            )
            lines.append(f"{self.name}_sum{_fmt_labels(tuple(base))} {_fmt_value(self.sums[key])}")
            lines.append(
                f"{self.name}_count{_fmt_labels(tuple(base))} {self.counts[key]}"
            )
        return lines


class Metrics:
    """Registry of whoop-mcp metrics with thread-safe updates."""

    def __init__(self, version: str) -> None:
        self._lock = threading.Lock()
        self.tool_calls = _Counter(
            "whoop_mcp_tool_calls_total",
            "MCP tool calls by tool name and outcome (success, error, invalid_arguments).",
            ("tool", "outcome"),
        )
        self.tool_duration = _Histogram(
            "whoop_mcp_tool_call_duration_seconds",
            "MCP tool call duration in seconds by tool name.",
            ("tool",),
        )
        self.api_errors = _Counter(
            "whoop_mcp_api_errors_total",
            "WHOOP API responses with an error status by HTTP status "
            "(network = timeout or connection error). Includes retried attempts.",
            ("status",),
        )
        self.rate_limited = _Counter(
            "whoop_mcp_api_rate_limited_total",
            "WHOOP API responses with HTTP 429 (rate limited). Also counted in "
            "whoop_mcp_api_errors_total{status=\"429\"}.",
        )
        self.token_refreshes = _Counter(
            "whoop_mcp_token_refreshes_total",
            "Successful OAuth2 refresh-token exchanges with WHOOP.",
        )
        self.token_refresh_failures = _Counter(
            "whoop_mcp_token_refresh_failures_total",
            "Failed OAuth2 refresh-token exchanges with WHOOP.",
        )
        self.last_success = _Gauge(
            "whoop_mcp_last_successful_fetch_timestamp_seconds",
            "Unix timestamp of the last successful WHOOP API data fetch (0 if none yet).",
        )
        self.last_success.set(0.0)
        self.build_info = _Gauge(
            "whoop_mcp_build_info",
            "Build information; value is always 1.",
            ("version",),
        )
        self.build_info.set(1.0, version)

    # --- recorders -----------------------------------------------------
    def record_tool_call(self, tool: str, outcome: str, duration_seconds: float) -> None:
        with self._lock:
            self.tool_calls.inc(tool, outcome)
            self.tool_duration.observe(max(0.0, duration_seconds), tool)

    def record_api_error(self, status: int | str) -> None:
        label = normalize_status(status)
        with self._lock:
            self.api_errors.inc(label)
            if label == "429":
                self.rate_limited.inc()

    def record_token_refresh(self, *, success: bool) -> None:
        with self._lock:
            if success:
                self.token_refreshes.inc()
            else:
                self.token_refresh_failures.inc()

    def record_successful_fetch(self, now: float | None = None) -> None:
        with self._lock:
            self.last_success.set(time.time() if now is None else now)

    def render(self) -> str:
        with self._lock:
            lines: list[str] = []
            for metric in (
                self.tool_calls,
                self.tool_duration,
                self.api_errors,
                self.rate_limited,
                self.token_refreshes,
                self.token_refresh_failures,
                self.last_success,
                self.build_info,
            ):
                lines.extend(metric.render())
        return "\n".join(lines) + "\n"


_metrics: Metrics | None = None
_metrics_lock = threading.Lock()


def get_metrics() -> Metrics:
    global _metrics
    with _metrics_lock:
        if _metrics is None:
            from whoop_mcp import __version__

            _metrics = Metrics(__version__)
        return _metrics


def classify_tool_result(result: object) -> str:
    """Map a tools/call result to an outcome label.

    - ``invalid_arguments``: rejected by argument validation (unknown keys).
    - ``error``: MCP ``isError`` true, or a JSON body with a top-level ``error`` key
      (tools return handled errors such as upstream failures as ``{"error": ...}``).
    - ``success``: anything else.
    """
    import json

    if getattr(result, "is_error", False):
        text = _first_text(result)
        if text and "Unknown argument" in text:
            return OUTCOME_INVALID_ARGUMENTS
        return OUTCOME_ERROR
    text = _first_text(result)
    if text:
        try:
            payload = json.loads(text)
        except ValueError:
            return OUTCOME_SUCCESS
        if isinstance(payload, dict) and "error" in payload:
            return OUTCOME_ERROR
    return OUTCOME_SUCCESS


def _first_text(result: object) -> str | None:
    content = getattr(result, "content", None)
    if not content:
        return None
    first = content[0]
    text = getattr(first, "text", None)
    return text if isinstance(text, str) else None
