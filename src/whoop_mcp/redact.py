"""Secret and PII redaction for logs and error messages."""

from __future__ import annotations

import logging
import os
import re
from urllib.parse import quote

_BEARER_RE = re.compile(r"(Bearer\s+)[^\s\"',;]+", re.IGNORECASE)
_KV_SECRET_RE = re.compile(
    r"(?P<key>(?:access_token|refresh_token|client_secret|code)"
    r"\s*(?:=|:)\s*[\"']?)(?P<val>[^\"'&\s,}]+)",
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def _redact_literal(message: str, secret: str | None) -> str:
    if not secret:
        return message
    out = message.replace(secret, "<redacted>")
    for encoded in {quote(secret), quote(secret, safe="")}:
        if encoded and encoded != secret:
            out = out.replace(encoded, "<redacted>")
    return out


def secrets_from_env() -> list[str]:
    """Secrets currently present in the environment that must never be logged."""
    secrets: list[str] = []
    for key in ("WHOOP_CLIENT_SECRET", "MCP_AUTH_TOKEN"):
        raw = os.environ.get(key)
        if raw is None:
            continue
        token = raw.strip()
        if token:
            secrets.append(token)
    return secrets


def redact_secrets(message: str, *extra_secrets: str | None) -> str:
    """Redact env secrets, extra secrets, bearer tokens, OAuth params, and emails."""
    out = message
    for secret in secrets_from_env():
        out = _redact_literal(out, secret)
    for secret in extra_secrets:
        out = _redact_literal(out, secret)
    out = _BEARER_RE.sub(r"\1<redacted>", out)
    out = _KV_SECRET_RE.sub(r"\g<key><redacted>", out)
    out = _EMAIL_RE.sub("<redacted-email>", out)
    return out


class TokenRedactFilter(logging.Filter):
    """Logging filter that scrubs secrets, tokens, auth codes, and emails."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001
            return True
        redacted = redact_secrets(message)
        if redacted != message:
            record.msg = redacted
            record.args = ()
        return True


def install_token_redact_filter() -> None:
    """Install the redacting filter on the root logger and its current handlers."""
    filt = TokenRedactFilter()
    root = logging.getLogger()
    root.addFilter(filt)
    for handler in root.handlers:
        handler.addFilter(filt)
