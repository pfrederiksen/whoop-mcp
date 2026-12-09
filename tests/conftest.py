"""Shared pytest fixtures for whoop-mcp tests."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from whoop_mcp.tokens import TokenData, TokenStore


@pytest.fixture()
def token_store(tmp_path: Path) -> TokenStore:
    return TokenStore(tmp_path / "tokens.json")


@pytest.fixture()
def valid_tokens() -> TokenData:
    return TokenData(
        access_token="access-token-valid-123",
        refresh_token="refresh-token-valid-456",
        expires_at=time.time() + 3600,
        scope=(
            "read:recovery read:cycles read:sleep read:workout "
            "read:profile read:body_measurement offline"
        ),
        token_type="Bearer",
    )


@pytest.fixture()
def expired_tokens() -> TokenData:
    return TokenData(
        access_token="access-token-expired-old",
        refresh_token="refresh-token-old-789",
        expires_at=time.time() - 10,
        scope="read:recovery offline",
        token_type="Bearer",
    )
