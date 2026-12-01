"""
S4：控制台选品库/成色报告/媒体只读路由。

浏览器只与本路由同源交互：所有读取都要求真实服务端会话；自研地址与
服务令牌只存在于服务端，响应里不出现令牌、原始来源图片地址或后端
内部错误。后端不可用返回可区分的错误码，前端据此显示“未知/不可用”，
不得伪装成“未入库”。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from src.api.dependencies import require_web_session
from src.infrastructure.config.settings import selection_bridge_settings
from src.services.selection_bridge_service import SelectionBridgeError
from src.services.selection_library import SelectionLibraryService
from src.services.watchlist_media import MediaReadError


router = APIRouter(prefix="/api/selection-library", tags=["selection-library"])


def get_selection_library_service() -> SelectionLibraryService:
    """按当前配置构造选品库只读服务（默认关闭）。"""
    return SelectionLibraryService(selection_bridge_settings)


def _raise_http_error(exc: SelectionBridgeError | MediaReadError) -> None:
    raise HTTPException(
        status_code=exc.status_code,
        detail={"code": exc.code, "message": exc.message},
    )


@router.get("/config")
async def get_config(
    session=Depends(require_web_session),
    service: SelectionLibraryService = Depends(get_selection_library_service),
):
    """允许的空间与自研深链前缀（不含令牌）。"""
    try:
        return await service.config()
    except SelectionBridgeError as exc:
        _raise_http_error(exc)


@router.get("/library")
async def list_library(
    space_id: str = Query(..., min_length=1, max_length=32),
    disposition: str | None = Query(None),
    q: str | None = Query(None),
    min_price: str | None = Query(None),
    max_price: str | None = Query(None),
    sort_by: str = Query("last_seen_at"),
    sort_order: str = Query("desc"),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    session=Depends(require_web_session),
    service: SelectionLibraryService = Depends(get_selection_library_service),
):
    """分页读取选品库；过滤与排序参数在服务层再次校验。"""
    try:
        return await service.library(
            space_id,
            disposition=disposition,
            q=q,
            min_price=min_price,
            max_price=max_price,
            sort_by=sort_by,
            sort_order=sort_order,
            limit=limit,
            offset=offset,
        )
    except SelectionBridgeError as exc:
        _raise_http_error(exc)


@router.get("/products/{product_id}/condition-report")
async def get_condition_report(
    product_id: str,
    space_id: str = Query(..., min_length=1, max_length=32),
    session=Depends(require_web_session),
    service: SelectionLibraryService = Depends(get_selection_library_service),
):
    """读取成色报告；未生成时如实返回 not_generated。"""
    try:
        return await service.condition_report(space_id, product_id)
    except SelectionBridgeError as exc:
        _raise_http_error(exc)


@router.get("/media/{asset_id}")
async def get_media_asset(
    asset_id: int,
    session=Depends(require_web_session),
    service: SelectionLibraryService = Depends(get_selection_library_service),
):
    """按自研资产 ID 读取展示副本；令牌只留在服务端。"""
    try:
        asset = await service.media(asset_id)
    except (SelectionBridgeError, MediaReadError) as exc:
        _raise_http_error(exc)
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