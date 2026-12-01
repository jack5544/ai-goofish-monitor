"""
Web 管理界面认证路由。

登录成功后由服务端下发 HttpOnly 会话 cookie 与可读 CSRF cookie；
新增的 selection-bridge 代理接口只认服务端会话，不认 localStorage 标记。
"""
from __future__ import annotations

import hmac
import time
from collections import deque

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from src.api.dependencies import get_web_session_service, require_web_session
from src.infrastructure.config.settings import settings as app_settings
from src.services.web_session_service import (
    CSRF_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    CreatedWebSession,
    WebSessionRecord,
    WebSessionService,
)


router = APIRouter(prefix="/auth", tags=["auth"])

# 登录失败限流：同一来源在窗口内最多失败 5 次。
LOGIN_FAILURE_WINDOW_SECONDS = 300
LOGIN_FAILURE_LIMIT = 5
_login_failures: dict[str, deque[float]] = {}


def reset_login_rate_limiter() -> None:
    """清空限流状态（测试与运维使用）。"""
    _login_failures.clear()


def _client_key(request: Request) -> str:
    # Docker/反向代理下 client.host 可能都相同；这里不信任 X-Forwarded-For，
    # 避免伪造头部绕过或命中他人限流。
    client = request.client
    return client.host if client and client.host else "unknown"


def _recent_failures(key: str, now: float) -> deque[float]:
    failures = _login_failures.setdefault(key, deque())
    cutoff = now - LOGIN_FAILURE_WINDOW_SECONDS
    while failures and failures[0] < cutoff:
        failures.popleft()
    return failures


def _record_failure(key: str, now: float) -> None:
    _recent_failures(key, now).append(now)


def _credentials_valid(username: str, password: str) -> bool:
    # 两个比较都执行完再合并结果，避免按用户名命中与否泄露时序差异。
    username_ok = hmac.compare_digest(
        username.encode("utf-8"), app_settings.web_username.encode("utf-8")
    )
    password_ok = hmac.compare_digest(
        password.encode("utf-8"), app_settings.web_password.encode("utf-8")
    )
    return username_ok and password_ok


def _is_secure_request(request: Request) -> bool:
    if request.url.scheme == "https":
        return True
    forwarded = request.headers.get("x-forwarded-proto", "")
    return forwarded.split(",")[0].strip().lower() == "https"


def _apply_session_cookies(
    response: Response, session: CreatedWebSession, *, secure: bool
) -> None:
    max_age = max(int((session.expires_at - session.created_at).total_seconds()), 1)
    response.set_cookie(
        SESSION_COOKIE_NAME,
        session.session_id,
        max_age=max_age,
        path="/",
        secure=secure,
        httponly=True,
        samesite="lax",
    )
    # CSRF cookie 需要被前端读取后放入请求头，因此不能 HttpOnly。
    response.set_cookie(
        CSRF_COOKIE_NAME,
        session.csrf_token,
        max_age=max_age,
        path="/",
        secure=secure,
        httponly=False,
        samesite="lax",
    )


class LoginRequest(BaseModel):
    username: str
    password: str


@router.post("/status")
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    session_service: WebSessionService = Depends(get_web_session_service),
):
    """校验账号密码并建立服务端会话。"""
    key = _client_key(request)
    now = time.monotonic()
    failures = _recent_failures(key, now)
    if len(failures) >= LOGIN_FAILURE_LIMIT:
        raise HTTPException(
            status_code=429,
            detail={"code": "too_many_attempts", "message": "登录尝试过于频繁，请稍后再试"},
        )

    if not _credentials_valid(payload.username, payload.password):
        _record_failure(key, now)
        raise HTTPException(
            status_code=401,
            detail={"code": "invalid_credentials", "message": "认证失败"},
        )

    _login_failures.pop(key, None)
    session = session_service.create_session(
        app_settings.web_username,
        ttl_seconds=app_settings.web_session_ttl_hours * 3600,
    )
    _apply_session_cookies(response, session, secure=_is_secure_request(request))
    return {
        "authenticated": True,
        "username": session.username,
        "csrf_token": session.csrf_token,
    }


@router.get("/session")
def session_info(
    session: WebSessionRecord = Depends(require_web_session),
):
    """返回当前服务端会话；localStorage 登录标记无法通过这里。"""
    return {"authenticated": True, "username": session.username}


@router.post("/logout", status_code=204)
def logout(
    request: Request,
    session_service: WebSessionService = Depends(get_web_session_service),
):
    """注销当前会话并清除 cookie。"""
    session_service.revoke_session(request.cookies.get(SESSION_COOKIE_NAME))
    response = Response(status_code=204)
    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    response.delete_cookie(CSRF_COOKIE_NAME, path="/")
    return response