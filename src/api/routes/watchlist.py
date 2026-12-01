"""
按商品跟踪（S1a）的本地运行入口。

- 状态与观测读取要求服务端会话；
- 手动触发要求会话绑定 CSRF 与同源 Origin；
- 功能开关默认关闭，关闭时不产生任何抓取。
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from src.api import dependencies as deps
from src.api.dependencies import require_web_session
from src.infrastructure.config.settings import selection_bridge_settings, watchlist_settings
from src.infrastructure.persistence.sqlite_watch_target_repository import (
    SqliteWatchTargetRepository,
)
from src.services.selection_bridge_service import SelectionBridgeService
from src.services.watch_target_service import (
    SelectionBridgeIdentityResolver,
    WatchTargetError,
    WatchTargetService,
)
from src.services.watchlist_service import WatchlistError, WatchlistService


router = APIRouter(prefix="/api/watchlist", tags=["watchlist"])

_service_instance = None
_target_service_instance = None


class AddWatchTargetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    result_set: str = Field(min_length=1, max_length=255)
    item_id: str = Field(min_length=1, max_length=32)


class WatchTargetStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_ids: list[str] = Field(min_length=1, max_length=100)


class UpdateWatchTargetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["tracking", "paused"]


def set_watchlist_service(service: WatchlistService | None) -> None:
    """设置全局实例（测试可覆盖）。"""
    global _service_instance
    _service_instance = service


def get_watchlist_service() -> WatchlistService:
    """按当前配置构造跟踪服务（默认关闭）并保持进程内单例。"""
    global _service_instance
    if _service_instance is None:
        _service_instance = WatchlistService(watchlist_settings)
    return _service_instance


def set_watch_target_service(service: WatchTargetService | None) -> None:
    global _target_service_instance
    _target_service_instance = service


def get_watch_target_service() -> WatchTargetService:
    global _target_service_instance
    if _target_service_instance is None:
        bridge_settings = selection_bridge_settings
        bridge = SelectionBridgeService(bridge_settings)
        _target_service_instance = WatchTargetService(
            repository=SqliteWatchTargetRepository(),
            identity_resolver=SelectionBridgeIdentityResolver(bridge_settings, bridge),
        )
    return _target_service_instance


def _raise_watchlist_error(exc: WatchlistError) -> None:
    raise HTTPException(
        status_code=exc.status_code,
        detail={"code": exc.code, "message": exc.message},
    )


def _raise_target_error(exc: WatchTargetError) -> None:
    raise HTTPException(
        status_code=exc.status_code,
        detail={"code": exc.code, "message": exc.message},
    )


def _require_same_origin(request: Request) -> None:
    """写操作要求浏览器同源 Origin；缺失或不一致一律拒绝。"""
    origin = request.headers.get("origin")
    if not origin:
        raise HTTPException(
            status_code=403,
            detail={"code": "origin_required", "message": "缺少 Origin 请求头"},
        )
    forwarded = request.headers.get("x-forwarded-proto", "")
    scheme = forwarded.split(",")[0].strip().lower() or request.url.scheme
    host = request.headers.get("host") or request.url.netloc
    expected = f"{scheme}://{host}"
    if origin.rstrip("/") != expected.rstrip("/"):
        raise HTTPException(
            status_code=403,
            detail={"code": "origin_mismatch", "message": "请求来源不匹配"},
        )


@router.get("/status")
async def get_status(
    session=Depends(require_web_session),
    service: WatchlistService = Depends(get_watchlist_service),
):
    """读取开关、限速配置与最近一次运行结果。"""
    return service.status()


@router.post("/run")
async def trigger_run(
    request: Request,
    session=Depends(deps.require_csrf),
    service: WatchlistService = Depends(get_watchlist_service),
):
    """手动触发一次串行抓取；重复触发返回 409。"""
    _require_same_origin(request)
    try:
        return await service.run_once()
    except WatchlistError as exc:
        _raise_watchlist_error(exc)


@router.get("/observations")
async def list_observations(
    limit: int = Query(50, ge=1, le=200),
    session=Depends(require_web_session),
    service: WatchlistService = Depends(get_watchlist_service),
):
    """读取本地暂存观测，最新在前。"""
    return {"items": service.observations(limit=limit)}


@router.post("/targets", status_code=201)
async def add_watch_target(
    payload: AddWatchTargetRequest,
    request: Request,
    session=Depends(deps.require_csrf),
    service: WatchTargetService = Depends(get_watch_target_service),
):
    """Add one server-verified result idempotently; browser product fields are ignored."""
    _require_same_origin(request)
    try:
        result = await service.add_from_result(payload.result_set, payload.item_id)
    except WatchTargetError as exc:
        _raise_target_error(exc)
    if not result["created"]:
        return result
    return result


@router.post("/targets/status")
async def watch_target_statuses(
    payload: WatchTargetStatusRequest,
    request: Request,
    session=Depends(deps.require_csrf),
    service: WatchTargetService = Depends(get_watch_target_service),
):
    """Read local target state for the current result page."""
    _require_same_origin(request)
    try:
        return service.statuses(payload.item_ids)
    except WatchTargetError as exc:
        _raise_target_error(exc)


@router.patch("/targets/{target_id}")
async def update_watch_target(
    target_id: int,
    payload: UpdateWatchTargetRequest,
    request: Request,
    session=Depends(deps.require_csrf),
    service: WatchTargetService = Depends(get_watch_target_service),
):
    """Pause or resume without deleting results or observation history."""
    _require_same_origin(request)
    if target_id <= 0:
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_target_id", "message": "持续跟踪目标 ID 无效"},
        )
    try:
        return service.set_status(target_id, payload.status)
    except WatchTargetError as exc:
        _raise_target_error(exc)


@router.get("/media/{asset_id}")
async def get_media_asset(
    asset_id: int,
    session=Depends(require_web_session),
    service: WatchlistService = Depends(get_watchlist_service),
):
    """按自研资产 ID 读取展示副本；令牌只留在服务端，不把 URL 交给浏览器。"""
    try:
        asset = await service.media_asset(asset_id)
    except WatchlistError as exc:
        _raise_watchlist_error(exc)
    return Response(
        content=asset["data"],
        media_type=asset["mime_type"],
        headers={
            "ETag": asset["etag"],
            "Cache-Control": "private, max-age=60",
            "Content-Security-Policy": "default-src 'none'",
            "X-Content-Type-Options": "nosniff",
        },
    )
