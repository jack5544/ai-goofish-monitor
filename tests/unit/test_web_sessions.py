from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from src.services.web_session_service import (
    WebSessionService,
    hash_secret,
)


@pytest.fixture()
def service(tmp_path):
    return WebSessionService(db_path=str(tmp_path / "sessions.sqlite3"))


def test_create_and_validate_session(service):
    created = service.create_session("admin", ttl_seconds=3600)

    assert created.session_id
    assert created.csrf_token
    assert created.username == "admin"
    assert created.expires_at > created.created_at

    record = service.validate_session(created.session_id)
    assert record is not None
    assert record.username == "admin"
    assert record.revoked_at is None


def test_session_secrets_are_not_stored_in_plaintext(service, tmp_path):
    created = service.create_session("admin", ttl_seconds=3600)

    with sqlite3.connect(tmp_path / "sessions.sqlite3") as conn:
        dump = "\n".join(conn.iterdump())

    assert created.session_id not in dump
    assert created.csrf_token not in dump
    assert hash_secret(created.session_id) in dump


def test_expired_session_is_rejected(service):
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    created = service.create_session("admin", ttl_seconds=60, now=now)

    assert service.validate_session(created.session_id, now=now + timedelta(seconds=59))
    assert service.validate_session(created.session_id, now=now + timedelta(seconds=61)) is None


def test_revoked_session_is_rejected(service):
    created = service.create_session("admin", ttl_seconds=3600)

    assert service.revoke_session(created.session_id) is True
    assert service.validate_session(created.session_id) is None
    assert service.revoke_session(created.session_id) is False


def test_unknown_session_is_rejected(service):
    assert service.validate_session("not-a-real-session") is None


def test_csrf_token_must_match(service):
    created = service.create_session("admin", ttl_seconds=3600)
    record = service.validate_session(created.session_id)

    assert record is not None
    assert service.verify_csrf(record, created.csrf_token) is True
    assert service.verify_csrf(record, "wrong-token") is False
    assert service.verify_csrf(record, "") is False


def test_session_survives_new_service_instance(tmp_path):
    db_path = str(tmp_path / "sessions.sqlite3")
    created = WebSessionService(db_path=db_path).create_session("admin", ttl_seconds=3600)

    reopened = WebSessionService(db_path=db_path)
    record = reopened.validate_session(created.session_id)
    assert record is not None
    assert record.username == "admin"


def test_purge_expired_sessions(service):
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    expired = service.create_session("old", ttl_seconds=10, now=now)
    alive = service.create_session("new", ttl_seconds=3600, now=now)

    removed = service.purge_expired(now=now + timedelta(seconds=30))

    assert removed == 1
    assert service.validate_session(expired.session_id, now=now + timedelta(seconds=30)) is None
    assert service.validate_session(alive.session_id, now=now + timedelta(seconds=30)) is not None