"""Tests for secret and PII redaction."""

from __future__ import annotations

import logging

import pytest

from whoop_mcp.redact import TokenRedactFilter, redact_secrets


def test_redacts_env_secrets_raw_and_url_encoded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WHOOP_CLIENT_SECRET", "s3cr3t/with+chars")
    monkeypatch.setenv("MCP_AUTH_TOKEN", "mcp-bearer-999")

    msg = (
        "secret=s3cr3t/with+chars encoded=s3cr3t%2Fwith%2Bchars "
        "auth=mcp-bearer-999"
    )
    redacted = redact_secrets(msg)
    assert "s3cr3t" not in redacted
    assert "mcp-bearer-999" not in redacted
    assert "<redacted>" in redacted


def test_redacts_bearer_oauth_params_and_emails() -> None:
    msg = (
        "Authorization: Bearer eyJabc.def.ghi "
        "access_token=tok1 refresh_token=tok2 code=auth3 "
        "email=user@example.local"
    )
    redacted = redact_secrets(msg)
    assert "eyJabc.def.ghi" not in redacted
    assert "tok1" not in redacted
    assert "tok2" not in redacted
    assert "auth3" not in redacted
    assert "user@example.local" not in redacted
    assert "<redacted-email>" in redacted


def test_token_redact_filter_scrubs_log_records(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WHOOP_CLIENT_SECRET", "super-secret-val")
    filt = TokenRedactFilter()
    record = logging.LogRecord(
        name="whoop_mcp",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Failed with %s and Bearer live-token-xyz",
        args=("super-secret-val",),
        exc_info=None,
    )
    assert filt.filter(record) is True
    rendered = record.getMessage()
    assert "super-secret-val" not in rendered
    assert "live-token-xyz" not in rendered
