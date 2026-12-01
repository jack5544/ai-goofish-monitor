
"""Verified console identities. The configured administrator remains a separate credential."""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import smtplib
import ssl
import time
from datetime import datetime, timezone
from email.message import EmailMessage
from uuid import uuid4

from src.infrastructure.persistence.sqlite_connection import init_schema, sqlite_connection
from src.services.web_session_service import hash_secret
from src.services.wallet_service import grant_registration


_EMAIL = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_+{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_PASSWORD_ITERATIONS = 600_000
_VERIFICATION_SECONDS = 15 * 60
_RESEND_SECONDS = 60


class InvalidVerification(ValueError):
    pass


def normalize_email(email: str) -> str:
    email = email.strip().lower()
    if len(email) > 254 or not _EMAIL.fullmatch(email):
        raise ValueError("Invalid email address")
    return email


def _derive_password(password: str, salt: bytes) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PASSWORD_ITERATIONS).hex()


def registration_available() -> bool:
    return os.environ.get("WEB_REGISTRATION_ENABLED") == "1" and all(
        os.environ.get(key) for key in ("WEB_SMTP_HOST", "WEB_SMTP_FROM")
    )


def send_registration_email(email: str, token: str) -> None:
    message = EmailMessage()
    message["From"] = os.environ["WEB_SMTP_FROM"]
    message["To"] = email
    message["Subject"] = "闲鱼监控台邮箱验证码"
    message.set_content(f"请将以下验证码粘贴到注册页面，15 分钟内有效：\n\n{token}")
    with smtplib.SMTP(os.environ["WEB_SMTP_HOST"], int(os.environ.get("WEB_SMTP_PORT", "587")), timeout=10) as smtp:
        smtp.starttls(context=ssl.create_default_context())
        username = os.environ.get("WEB_SMTP_USERNAME")
        if username:
            smtp.login(username, os.environ["WEB_SMTP_PASSWORD"])
        smtp.send_message(message)


class UserService:
    def __init__(self, db_path: str | None = None):
        self._db_path = db_path

    def issue_verification(self, email: str) -> str | None:
        now = int(time.time())
        token = secrets.token_urlsafe(24)
        with sqlite_connection(self._db_path) as conn:
            init_schema(conn)
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute("SELECT 1 FROM platform_users WHERE email = ?", (email,)).fetchone():
                return None
            conn.execute("DELETE FROM email_verifications WHERE expires_at <= ?", (now,))
            issued = conn.execute(
                "SELECT issued_at FROM email_verifications WHERE email = ?", (email,)
            ).fetchone()
            if issued and now - issued["issued_at"] < _RESEND_SECONDS:
                return None
            conn.execute(
                """INSERT INTO email_verifications (email, token_hash, issued_at, expires_at)
                   VALUES (?, ?, ?, ?) ON CONFLICT(email) DO UPDATE SET
                   token_hash=excluded.token_hash, issued_at=excluded.issued_at, expires_at=excluded.expires_at""",
                (email, hash_secret(token), now, now + _VERIFICATION_SECONDS),
            )
            conn.commit()
        return token

    def revoke_verification(self, email: str, token: str) -> None:
        with sqlite_connection(self._db_path) as conn:
            conn.execute(
                "DELETE FROM email_verifications WHERE email = ? AND token_hash = ?",
                (email, hash_secret(token)),
            )
            conn.commit()

    def verify_registration(self, email: str, token: str, password: str) -> int:
        now = int(time.time())
        token_hash = hash_secret(token)
        # The password is chosen with the redemption. Requesting an email does not set it.
        with sqlite_connection(self._db_path) as conn:
            init_schema(conn)
            match = conn.execute(
                "SELECT 1 FROM email_verifications WHERE email = ? AND token_hash = ? AND expires_at > ?",
                (email, token_hash, now),
            ).fetchone()
        if not match:
            raise InvalidVerification()
        salt = secrets.token_bytes(16)
        password_hash = f"{salt.hex()}:{_derive_password(password, salt)}"
        user_id = uuid4().hex
        with sqlite_connection(self._db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            consumed = conn.execute(
                "DELETE FROM email_verifications WHERE email = ? AND token_hash = ? AND expires_at > ?",
                (email, token_hash, int(time.time())),
            )
            if consumed.rowcount != 1:
                raise InvalidVerification()
            conn.execute(
                "INSERT INTO platform_users (id, email, password_hash, verified_at) VALUES (?, ?, ?, ?)",
                (user_id, email, password_hash, datetime.now(timezone.utc).isoformat()),
            )
            grant = grant_registration(conn, user_id, email)
            conn.commit()
        return grant

    def authenticate(self, email: str, password: str) -> str | None:
        with sqlite_connection(self._db_path) as conn:
            init_schema(conn)
            row = conn.execute(
                "SELECT id, password_hash FROM platform_users WHERE email = ?", (email,)
            ).fetchone()
        salt, known = row["password_hash"].split(":") if row else ("00" * 16, "00" * 32)
        valid = hmac.compare_digest(_derive_password(password, bytes.fromhex(salt)), known)
        return str(row["id"]) if row and valid else None
