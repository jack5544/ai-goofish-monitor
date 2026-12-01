"""Manage local watch targets from server-verified result and selection identities."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol

from src.infrastructure.config.settings import SelectionBridgeSettings
from src.infrastructure.persistence.sqlite_watch_target_repository import (
    SqliteWatchTargetRepository,
)
from src.services.result_file_service import validate_legacy_result_filename
from src.services.result_storage_service import load_visible_result_item
from src.services.selection_bridge_service import (
    SelectionBridgeError,
    SelectionBridgeService,
    StatusQueryRequest,
)
from src.services.watchlist_service import parse_watch_target


_NUMERIC_ID = re.compile(r"^[0-9]{1,32}$")


class WatchTargetError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ResolvedSelectionIdentity:
    space_id: str
    product_id: str


class WatchTargetIdentityResolver(Protocol):
    async def resolve(self, source_item_id: str) -> ResolvedSelectionIdentity: ...


class SelectionBridgeIdentityResolver:
    """Resolve server-owned space/product identity without accepting it from browsers."""

    def __init__(
        self,
        settings: SelectionBridgeSettings,
        service: SelectionBridgeService | None = None,
    ) -> None:
        self.settings = settings
        self.service = service or SelectionBridgeService(settings)

    async def resolve(self, source_item_id: str) -> ResolvedSelectionIdentity:
        spaces = self.settings.parse_allowed_space_ids()
        if not self.settings.enabled or not spaces:
            raise WatchTargetError(
                503,
                "selection_identity_unavailable",
                "选品空间未启用，暂时不能建立持续跟踪",
            )
        matches: list[ResolvedSelectionIdentity] = []
        try:
            for space_id in spaces:
                response = await self.service.status_query(
                    StatusQueryRequest(space_id=space_id, item_ids=[source_item_id])
                )
                for item in response["items"]:
                    product_id = item.get("product_id")
                    if item.get("state") in {"candidate", "tracking", "paused"} and product_id is not None:
                        matches.append(
                            ResolvedSelectionIdentity(
                                space_id=str(space_id), product_id=str(product_id)
                            )
                        )
        except SelectionBridgeError as exc:
            raise WatchTargetError(
                exc.status_code,
                "selection_identity_lookup_failed",
                "读取选品身份失败，请稍后重试",
            ) from exc
        if not matches:
            raise WatchTargetError(
                409,
                "selection_required",
                "请先将该商品导入选品空间，再开启持续跟踪",
            )
        unique = {(item.space_id, item.product_id) for item in matches}
        if len(unique) != 1:
            raise WatchTargetError(
                409,
                "selection_identity_ambiguous",
                "该商品存在于多个选品空间，请先保留一个明确目标",
            )
        return matches[0]


class WatchTargetService:
    def __init__(
        self,
        repository: SqliteWatchTargetRepository | None = None,
        identity_resolver: WatchTargetIdentityResolver | None = None,
        result_loader=load_visible_result_item,
    ) -> None:
        self.repository = repository or SqliteWatchTargetRepository()
        self.identity_resolver = identity_resolver
        self.result_loader = result_loader

    async def add_from_result(self, result_set: str, item_id: str) -> dict:
        try:
            validate_legacy_result_filename(result_set)
        except ValueError as exc:
            raise WatchTargetError(422, "invalid_result_set", str(exc)) from exc
        item_id = str(item_id or "").strip()
        if not _NUMERIC_ID.fullmatch(item_id):
            raise WatchTargetError(422, "invalid_item_id", "商品 ID 无效")
        record = await self.result_loader(result_set, item_id)
        if record is None:
            raise WatchTargetError(
                404, "result_item_not_found", "当前可见结果中没有该商品"
            )
        product = record.get("商品信息") or {}
        server_item_id = str(product.get("商品ID") or "").strip()
        link = str(product.get("商品链接") or "").strip()
        if server_item_id != item_id:
            raise WatchTargetError(409, "result_identity_mismatch", "商品身份已变化，请刷新结果")
        if self.identity_resolver is None:
            raise WatchTargetError(503, "selection_identity_unavailable", "选品身份解析器未配置")
        identity = await self.identity_resolver.resolve(item_id)
        target = parse_watch_target(
            {
                "space_id": identity.space_id,
                "product_id": identity.product_id,
                "source_item_id": item_id,
                "link": link,
                "disposition": "tracking",
            }
        )
        row, created = self.repository.add_if_absent(
            space_id=target.space_id,
            product_id=target.product_id,
            source_item_id=target.source_item_id,
            link=target.link,
            source_result_filename=result_set,
        )
        return {"created": created, "target": row}

    def statuses(self, item_ids: list[str]) -> dict:
        normalized = list(dict.fromkeys(str(item_id).strip() for item_id in item_ids))
        if not normalized or len(normalized) > 100 or any(
            not _NUMERIC_ID.fullmatch(item_id) for item_id in normalized
        ):
            raise WatchTargetError(422, "invalid_item_ids", "商品 ID 列表无效")
        rows = self.repository.statuses(normalized)
        return {
            "items": [
                {
                    "item_id": item_id,
                    "target_id": rows[item_id]["id"] if item_id in rows else None,
                    "status": rows[item_id]["status"] if item_id in rows else "none",
                    "updated_at": rows[item_id]["updated_at"] if item_id in rows else None,
                }
                for item_id in normalized
            ]
        }

    def set_status(self, target_id: int, status: str) -> dict:
        if status not in {"tracking", "paused"}:
            raise WatchTargetError(422, "invalid_target_status", "跟踪状态无效")
        row = self.repository.set_status(target_id, status)
        if row is None:
            raise WatchTargetError(404, "watch_target_not_found", "持续跟踪目标不存在")
        return {"target": row}
