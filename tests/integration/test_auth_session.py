from __future__ import annotations

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from src.api import dependencies as deps
from src.api.routes import auth
from src.services.web_session_service import (
    CSRF_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    WebSessionService,
)


@pytest.fixture()
def auth_context(tmp_path):
    service = WebSessionService(db_path=str(tmp_path / "sessions.sqlite3"))
    application = FastAPI()
    application.include_router(auth.router)

    @application.post("/protected")
    def protected(session=Depends(deps.require_csrf)):
        return {"username": session.username}

    application.dependency_overrides[deps.get_web_session_service] = lambda: service
    auth.reset_login_rate_limiter()
    client = TestClient(application)
    yield client, service
    auth.reset_login_rate_limiter()


def login(client: TestClient, password: str = "admin123"):
    return client.post(
        "/auth/status",
        json={"username": "admin", "password": password},
    )


def test_login_issues_http_only_session_and_csrf_cookies(auth_context):
    client, _ = auth_context

    response = login(client)

    assert response.status_code == 200
    assert response.json()["authenticated"] is True
    assert response.json()["username"] == "admin"
    assert response.json()["csrf_token"]

    set_cookie = response.headers.get_list("set-cookie")
    session_cookie = next(item for item in set_cookie if item.startswith(SESSION_COOKIE_NAME))
    csrf_cookie = next(item for item in set_cookie if item.startswith(CSRF_COOKIE_NAME))
    assert "HttpOnly" in session_cookie
    assert "SameSite=lax" in session_cookie
    assert "HttpOnly" not in csrf_cookie
    assert client.cookies.get(SESSION_COOKIE_NAME)
    assert client.cookies.get(CSRF_COOKIE_NAME)


def test_login_rejects_wrong_password(auth_context):
    client, _ = auth_context

    response = login(client, password="wrong")

    assert response.status_code == 401
    assert SESSION_COOKIE_NAME not in client.cookies


def test_session_endpoint_requires_server_side_session(auth_context):
    client, _ = auth_context

    assert client.get("/auth/session").status_code == 401

    login(client)
    response = client.get("/auth/session")

    assert response.status_code == 200
    assert response.json() == {
        "authenticated": True, "username": "admin", "user_id": "administrator", "role": "admin",
    }


def test_logout_revokes_session(auth_context):
    client, service = auth_context
    login(client)
    session_id = client.cookies.get(SESSION_COOKIE_NAME)
    assert service.validate_session(session_id) is not None

    response = client.post("/auth/logout")

    assert response.status_code == 204
    assert service.validate_session(session_id) is None
    assert client.get("/auth/session").status_code == 401


def test_write_requires_matching_csrf_header(auth_context):
    client, _ = auth_context
    login(client)

    assert client.post("/protected").status_code == 403
    assert client.post("/protected", headers={"X-CSRF-Token": "wrong"}).status_code == 403

    csrf = client.cookies.get(CSRF_COOKIE_NAME)
    response = client.post("/protected", headers={"X-CSRF-Token": csrf})

    assert response.status_code == 200
    assert response.json() == {"username": "admin"}


def test_prefixed_csrf_cookie_alone_is_not_enough(auth_context):
    client, service = auth_context
    login(client)
    session_id = client.cookies.get(SESSION_COOKIE_NAME)
    # 仅发送伪造值，避免 httpx 保留原有域名下的同名登录 cookie。
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE_NAME, "forged-session")
    client.cookies.set(CSRF_COOKIE_NAME, "forged-csrf")

    response = client.post("/protected", headers={"X-CSRF-Token": "forged-csrf"})

    assert response.status_code == 401
    assert service.validate_session(session_id) is not None


def test_login_rate_limit_blocks_repeated_failures(auth_context):
    client, _ = auth_context

    for _ in range(5):
        assert login(client, password="wrong").status_code == 401

    assert login(client, password="wrong").status_code == 429


def test_secure_cookie_behind_https_proxy(auth_context):
    client, _ = auth_context

    response = client.post(
        "/auth/status",
        json={"username": "admin", "password": "admin123"},
        headers={"X-Forwarded-Proto": "https"},
    )

    assert response.status_code == 200
    session_cookie = next(
        item
        for item in response.headers.get_list("set-cookie")
        if item.startswith(SESSION_COOKIE_NAME)
    )
    assert "Secure" in session_cookie