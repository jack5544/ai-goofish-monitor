"""
选品桥接 BFF 路由（selection-bridge.v1）。

浏览器只与本路由同源交互：
- 读操作要求真实服务端会话；
- 写操作额外校验同源 Origin 与会话绑定 CSRF；
- 自研服务令牌、固定后端地址只存在于服务端配置。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from src.api import dependencies as deps
from src.api.dependencies import require_web_session
from src.infrastructure.config.settings import selection_bridge_settings
from src.services.selection_bridge_service import (
    ConfirmRequest,
    PreviewRequest,
    SelectionBridgeError,
    SelectionBridgeService,
    StatusQueryRequest,
)


router = APIRouter(prefix="/api/selection-bridge", tags=["selection-bridge"])


def get_selection_bridge_service() -> SelectionBridgeService:
    """按当前配置构造桥接服务（默认关闭）。"""
    return SelectionBridgeService(selection_bridge_settings)


def require_bridge_enabled(
    service: SelectionBridgeService = Depends(get_selection_bridge_service),
) -> SelectionBridgeService:
    try:
        service.ensure_enabled()
    except SelectionBridgeError as exc:
        raise exc.to_http_exception()
    return service


def _raise_bridge_error(exc: SelectionBridgeError) -> None:
    raise exc.to_http_exception()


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


@router.get("/targets")
async def list_targets(
    session=Depends(require_web_session),
    service: SelectionBridgeService = Depends(require_bridge_enabled),
):
    """代理自研系统的目标空间/方案/关键词，并过滤到允许范围。"""
    try:
        return await service.targets()
    except SelectionBridgeError as exc:
        _raise_bridge_error(exc)


@router.post("/previews", status_code=201)
async def create_preview(
    payload: PreviewRequest,
    request: Request,
    session=Depends(deps.require_csrf),
    service: SelectionBridgeService = Depends(require_bridge_enabled),
):
    """服务端重验选择后，向自研系统提交冻结预览。"""
    _require_same_origin(request)
    try:
        return await service.create_preview(payload)
    except SelectionBridgeError as exc:
        _raise_bridge_error(exc)


@router.post("/previews/{preview_id}/confirm")
async def confirm_preview(
    preview_id: str,
    payload: ConfirmRequest,
    request: Request,
    session=Depends(deps.require_csrf),
    service: SelectionBridgeService = Depends(require_bridge_enabled),
):
    """确认预览；事务提交后返回权威回执。"""
    _require_same_origin(request)
    try:
        return await service.confirm_preview(preview_id, payload)
    except SelectionBridgeError as exc:
        _raise_bridge_error(exc)


@router.get("/receipts/{action_id}")
async def get_receipt(
    action_id: str,
    session=Depends(require_web_session),
    service: SelectionBridgeService = Depends(require_bridge_enabled),
):
    """核对已提交动作的回执（刷新/重试恢复用）。"""
    try:
        return await service.get_receipt(action_id)
    except SelectionBridgeError as exc:
        _raise_bridge_error(exc)


@router.post("/status-query")
async def status_query(
    payload: StatusQueryRequest,
    request: Request,
    session=Depends(deps.require_csrf),
    service: SelectionBridgeService = Depends(require_bridge_enabled),
):
    """按目标空间批量读取业务状态（每页最多 100 条）。"""
    _require_same_origin(request)
    try:
        return await service.status_query(payload)
    except SelectionBridgeError as exc:
        _raise_bridge_error(exc)
