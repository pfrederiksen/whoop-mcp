"""Atomic OAuth token persistence with 0600 permissions and file locking."""

from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import os
import secrets
import stat
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger("whoop_mcp")

DEFAULT_LOCAL_TOKEN_PATH = Path.home() / ".config" / "whoop-mcp" / "tokens.json"


def default_token_file() -> Path:
    """Resolve token file path from ``WHOOP_TOKEN_FILE`` or local default."""
    env_path = (os.environ.get("WHOOP_TOKEN_FILE") or "").strip()
    if env_path:
        return Path(env_path).expanduser()
    return DEFAULT_LOCAL_TOKEN_PATH


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=UTC).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class TokenData:
    """OAuth2 token bundle persisted on disk."""

    access_token: str
    refresh_token: str
    expires_at: float
    scope: str = ""
    token_type: str = "Bearer"
    #: Unix time the access token was issued (set on login and every refresh).
    #: Optional so token files written by older versions still load.
    obtained_at: float | None = None

    @classmethod
    def from_token_response(
        cls,
        payload: dict[str, Any],
        *,
        now: float | None = None,
        previous: TokenData | None = None,
    ) -> TokenData:
        """Build a token bundle from an OAuth2 token endpoint response.

        ``previous`` is the bundle being refreshed. WHOOP normally rotates the
        refresh token on every refresh; if a response omits ``refresh_token``
        (or ``scope``), the previous value is kept instead of failing.
        """
        now_ts = time.time() if now is None else now
        access_token = str(payload.get("access_token") or "").strip()
        refresh_token = str(payload.get("refresh_token") or "").strip()
        if not refresh_token and previous is not None:
            refresh_token = previous.refresh_token
        if not access_token:
            raise ValueError("Token response missing access_token")
        if not refresh_token:
            raise ValueError(
                "Token response missing refresh_token (ensure 'offline' scope is requested)"
            )
        expires_in = float(payload.get("expires_in", 3600))
        scope = str(payload.get("scope") or "").strip()
        if not scope and previous is not None:
            scope = previous.scope
        token_type = str(payload.get("token_type") or "Bearer").strip()
        return cls(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=now_ts + expires_in,
            scope=scope,
            token_type=token_type,
            obtained_at=now_ts,
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TokenData:
        return cls(
            access_token=str(data["access_token"]),
            refresh_token=str(data["refresh_token"]),
            expires_at=float(data["expires_at"]),
            scope=str(data.get("scope") or ""),
            token_type=str(data.get("token_type") or "Bearer"),
            obtained_at=(
                float(data["obtained_at"]) if data.get("obtained_at") is not None else None
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "expires_at": self.expires_at,
            "scope": self.scope,
            "token_type": self.token_type,
        }
        if self.obtained_at is not None:
            data["obtained_at"] = self.obtained_at
        return data

    def is_expired(self, *, leeway_seconds: float = 60.0, now: float | None = None) -> bool:
        now_ts = time.time() if now is None else now
        return now_ts >= (self.expires_at - leeway_seconds)

    def expires_at_iso(self) -> str:
        return _iso(self.expires_at)

    def obtained_at_iso(self) -> str | None:
        return _iso(self.obtained_at) if self.obtained_at is not None else None

    def expires_in_seconds(self, *, now: float | None = None) -> int:
        now_ts = time.time() if now is None else now
        return int(self.expires_at - now_ts)

    def scopes_list(self) -> list[str]:
        return [s for s in self.scope.split() if s]


class TokenStore:
    """Atomic, 0600-enforced token file store with an adjacent fcntl lock."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path).expanduser() if path is not None else default_token_file()

    @property
    def lock_path(self) -> Path:
        return self.path.parent / f".{self.path.name}.lock"

    def _ensure_parent_dir(self) -> None:
        parent = self.path.parent
        parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(parent, 0o700)

    def load(self) -> TokenData | None:
        if not self.path.exists():
            return None
        raw = self.path.read_text(encoding="utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("Token file must contain a JSON object")
        return TokenData.from_dict(data)

    def save(self, tokens: TokenData) -> None:
        """Persist tokens atomically with mode 0600 (temp file -> fsync -> os.replace)."""
        self._ensure_parent_dir()
        payload = json.dumps(tokens.to_dict(), indent=2).encode("utf-8") + b"\n"
        tmp_name = f".{self.path.name}.{os.getpid()}.{secrets.token_hex(6)}.tmp"
        tmp_path = self.path.parent / tmp_name
        fd = os.open(
            str(tmp_path),
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
        )
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp_path)
            raise

    def delete(self) -> bool:
        if self.path.exists():
            self.path.unlink()
            return True
        return False

    def check_permissions(self) -> bool:
        """Warn if the token file has group or world permissions. Return True if safe."""
        if not self.path.exists():
            return True
        try:
            mode = stat.S_IMODE(self.path.stat().st_mode)
        except OSError:
            return True
        if mode & 0o077:
            logger.warning(
                "SECURITY: Token file %s has permissive mode %04o; expected 0600. "
                "Run: chmod 600 %s",
                self.path,
                mode,
                self.path,
            )
            return False
        return True

    @contextlib.contextmanager
    def file_lock(self) -> Iterator[None]:
        """Acquire an exclusive advisory fcntl lock for cross-process refresh safety."""
        self._ensure_parent_dir()
        fd = os.open(
            str(self.lock_path),
            os.O_RDWR | os.O_CREAT,
            0o600,
        )
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
