"""
Web 管理界面的服务端会话。

会话 ID 与 CSRF token 只以 SHA-256 摘要落库；原始值仅返回给调用方一次。
未通过服务端校验的会话不能访问新增的 selection-bridge 代理接口。
"""
from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from src.infrastructure.persistence.sqlite_connection import init_schema, sqlite_connection


ADMIN_USER_ID = "administrator"
DEFAULT_SESSION_TTL_SECONDS = 12 * 60 * 60
SESSION_COOKIE_NAME = "xy_web_session"
CSRF_COOKIE_NAME = "xy_csrf"
CSRF_HEADER_NAME = "X-CSRF-Token"


def hash_secret(value: str) -> str:
    """返回不可逆摘要，用于存储会话/CSRF 凭据。"""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


@dataclass(frozen=True)
class CreatedWebSession:
    session_id: str
    user_id: str
    csrf_token: str
    username: str
    created_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class WebSessionRecord:
    user_id: str
    username: str
    csrf_hash: str
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None

    @property
    def is_admin(self) -> bool:
        return self.user_id == ADMIN_USER_ID


class WebSessionService:
    """SQLite 支撑的服务端会话存储。"""

    def __init__(
        self,
        db_path: str | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._db_path = db_path
        self._clock = clock or _utcnow

    def _ensure_schema(self) -> None:
        with sqlite_connection(self._db_path) as conn:
            init_schema(conn)

    def create_session(
        self,
        username: str,
        *,
        user_id: str = ADMIN_USER_ID,
        ttl_seconds: int = DEFAULT_SESSION_TTL_SECONDS,
        now: datetime | None = None,
    ) -> CreatedWebSession:
        self._ensure_schema()
        session_id = secrets.token_urlsafe(32)
        csrf_token = secrets.token_urlsafe(32)
        created_at = _as_utc(now or self._clock())
        expires_at = created_at + timedelta(seconds=max(int(ttl_seconds), 1))

        with sqlite_connection(self._db_path) as conn:
            conn.execute(
                """
                INSERT INTO web_sessions (
                    session_hash, user_id, username, csrf_hash, created_at, expires_at, revoked_at
                ) VALUES (?, ?, ?, ?, ?, ?, NULL)
                """,
                (
                    hash_secret(session_id),
                    user_id,
                    username,
                    hash_secret(csrf_token),
                    created_at.isoformat(),
                    expires_at.isoformat(),
                ),
            )
            conn.commit()

        return CreatedWebSession(
            session_id=session_id,
            user_id=user_id,
            csrf_token=csrf_token,
            username=username,
            created_at=created_at,
            expires_at=expires_at,
        )

    def validate_session(
        self,
        session_id: str | None,
        *,
        now: datetime | None = None,
    ) -> WebSessionRecord | None:
        if not session_id:
            return None
        self._ensure_schema()
        current = _as_utc(now or self._clock())
        with sqlite_connection(self._db_path) as conn:
            row = conn.execute(
                """
                SELECT user_id, username, csrf_hash, created_at, expires_at, revoked_at
                FROM web_sessions
                WHERE session_hash = ? AND (
                    user_id = ? OR user_id IN (SELECT id FROM platform_users)
                )
                """,
                (hash_secret(session_id), ADMIN_USER_ID),
            ).fetchone()
        if row is None:
            return None

        expires_at = datetime.fromisoformat(str(row["expires_at"]))
        revoked_at = (
            datetime.fromisoformat(str(row["revoked_at"]))
            if row["revoked_at"]
            else None
        )
        if revoked_at is not None or expires_at <= current:
            return None
        return WebSessionRecord(
            user_id=str(row["user_id"]),
            username=str(row["username"]),
            csrf_hash=str(row["csrf_hash"]),
            created_at=datetime.fromisoformat(str(row["created_at"])),
            expires_at=expires_at,
            revoked_at=revoked_at,
        )

    def verify_csrf(self, record: WebSessionRecord, token: str | None) -> bool:
        if not token:
            return False
        return secrets.compare_digest(record.csrf_hash, hash_secret(token))

    def revoke_session(self, session_id: str | None, *, now: datetime | None = None) -> bool:
        if not session_id:
            return False
        self._ensure_schema()
        revoked_at = _as_utc(now or self._clock()).isoformat()
        with sqlite_connection(self._db_path) as conn:
            cursor = conn.execute(
                """
                UPDATE web_sessions
                SET revoked_at = ?
                WHERE session_hash = ? AND revoked_at IS NULL
                """,
                (revoked_at, hash_secret(session_id)),
            )
            conn.commit()
        return cursor.rowcount > 0

    def purge_expired(self, *, now: datetime | None = None) -> int:
        self._ensure_schema()
        current = _as_utc(now or self._clock()).isoformat()
        with sqlite_connection(self._db_path) as conn:
            cursor = conn.execute(
                "DELETE FROM web_sessions WHERE expires_at <= ?",
                (current,),
            )
            conn.commit()
        return int(cursor.rowcount or 0)