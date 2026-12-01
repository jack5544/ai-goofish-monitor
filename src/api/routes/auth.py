"""
Web 管理界面认证路由。

登录成功后由服务端下发 HttpOnly 会话 cookie 与可读 CSRF cookie；
新增的 selection-bridge 代理接口只认服务端会话，不认 localStorage 标记。
"""
from __future__ import annotations

import hmac
import smtplib
import time
from collections import deque

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from src.api.dependencies import get_web_session_service, require_web_session
from src.infrastructure.config.settings import settings as app_settings
from src.services.wallet_service import format_rmb
from src.services.user_service import (
    InvalidVerification,
    UserService,
    normalize_email,
    registration_available,
    send_registration_email,
)
from src.services.web_session_service import (
    ADMIN_USER_ID,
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
_registration_attempts: dict[str, deque[float]] = {}


def get_user_service() -> UserService:
    return UserService()


def _limit_registration(request: Request) -> None:
    now = time.monotonic()
    for key, attempts in tuple(_registration_attempts.items()):
        if attempts[-1] < now - LOGIN_FAILURE_WINDOW_SECONDS:
            del _registration_attempts[key]
    attempts = _registration_attempts.setdefault(_client_key(request), deque())
    while attempts and attempts[0] < now - LOGIN_FAILURE_WINDOW_SECONDS:
        attempts.popleft()
    if len(attempts) >= 10:
        raise HTTPException(status_code=429, detail={"code": "too_many_attempts"})
    attempts.append(now)


def _registration_email(request: Request, email: str) -> str:
    if not registration_available():
        raise HTTPException(status_code=404, detail={"code": "registration_unavailable"})
    _limit_registration(request)
    try:
        normalized = normalize_email(email)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={"code": "invalid_email"}) from exc
    if normalized == app_settings.web_username.strip().lower():
        raise HTTPException(status_code=422, detail={"code": "invalid_email"})
    return normalized


def reset_login_rate_limiter() -> None:
    """清空限流状态（测试与运维使用）。"""
    _login_failures.clear()
    _registration_attempts.clear()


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
    username: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=256)


class RegistrationRequest(BaseModel):
    email: str = Field(max_length=254)


class VerificationRequest(RegistrationRequest):
    code: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=12, max_length=256)


@router.get("/registration")
def registration_status():
    return {"enabled": registration_available()}


@router.post("/register", status_code=202)
def register(
    payload: RegistrationRequest, request: Request,
    users: UserService = Depends(get_user_service),
):
    email = _registration_email(request, payload.email)
    token = users.issue_verification(email)
    if token:
        try:
            send_registration_email(email, token)
        except (OSError, smtplib.SMTPException, KeyError, ValueError):
            users.revoke_verification(email, token)
            raise HTTPException(status_code=503, detail={"code": "verification_unavailable"}) from None
    return {"accepted": True}


@router.post("/register/verify", status_code=201)
def verify_registration(
    payload: VerificationRequest, request: Request,
    users: UserService = Depends(get_user_service),
):
    email = _registration_email(request, payload.email)
    try:
        amount = users.verify_registration(email, payload.code, payload.password)
    except InvalidVerification:
        raise HTTPException(status_code=400, detail={"code": "invalid_verification"}) from None
    return {"verified": True, "registration_gift": "granted" if amount else "exhausted", "amount": format_rmb(amount)}


@router.post("/status")
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    session_service: WebSessionService = Depends(get_web_session_service),
    users: UserService = Depends(get_user_service),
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

    username = payload.username
    user_id = None
    if _credentials_valid(username, payload.password):
        user_id = ADMIN_USER_ID
    elif username.strip().lower() != app_settings.web_username.strip().lower():
        try:
            username = normalize_email(username)
        except ValueError:
            pass
        else:
            user_id = users.authenticate(username, payload.password)
    if user_id is None:
        _record_failure(key, now)
        raise HTTPException(
            status_code=401,
            detail={"code": "invalid_credentials", "message": "认证失败"},
        )

    _login_failures.pop(key, None)
    session = session_service.create_session(
        username,
        user_id=user_id,
        ttl_seconds=app_settings.web_session_ttl_hours * 3600,
    )
    _apply_session_cookies(response, session, secure=_is_secure_request(request))
    return {
        "authenticated": True,
        "username": session.username,
        "user_id": session.user_id,
        "role": "admin" if session.user_id == ADMIN_USER_ID else "user",
        "csrf_token": session.csrf_token,
    }


@router.get("/session")
def session_info(
    session: WebSessionRecord = Depends(require_web_session),
):
    """返回当前服务端会话；localStorage 登录标记无法通过这里。"""
    return {
        "authenticated": True, "username": session.username, "user_id": session.user_id,
        "role": "admin" if session.is_admin else "user",
    }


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