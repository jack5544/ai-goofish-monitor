"""S4：控制台选品库与成色报告的只读 BFF 服务。

浏览器只与同源控制台路由交互；自研地址与服务令牌只存在于服务端。
所有路径固定、只拼接已验证的整数 ID，不跟随重定向，不返回令牌或原始
来源图片地址。后端不可用时抛出可映射的 `SelectionBridgeError`，由前端
显示“未知/不可用”，不得伪装成“未入库”。
"""
from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Mapping
from typing import Any, Callable
from urllib.parse import urlencode, urlparse

import httpx

from src.infrastructure.config.settings import SelectionBridgeSettings
from src.services.selection_bridge_service import SelectionBridgeError
from src.services.watchlist_media import SelfBuiltMediaReader

LIBRARY_SCHEMA_VERSION = "library.v2"
SPACES_SCHEMA_VERSION = "spaces.v2"
CONDITION_SCHEMA_VERSION = "condition-report.v2"
CONSOLE_LIBRARY_SCHEMA = "console-library.v1"
CONSOLE_SELECTION_SCHEMA = "console-selection.v1"
CONSOLE_CONDITION_SCHEMA = "console-condition-report.v1"

MAX_PAGE_SIZE = 100
MAX_MEDIA_ITEMS = 30
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
BACKEND_PATH_PREFIX = "/api/v2"

DISPOSITIONS = {"candidate", "tracking", "paused", "ignored"}
SORT_FIELDS = {"last_seen_at", "price_amount", "id"}
SORT_ORDERS = {"asc", "desc"}
_ITEM_FIELDS = (
    "product_id",
    "source_item_id",
    "link",
    "title",
    "price_raw",
    "price_amount",
    "currency",
    "source_status",
    "disposition",
    "version",
    "last_seen_at",
    "last_success_at",
    "observation_count",
    "latest_observed_at",
    "media_status",
    "media_cached_count",
    "media_total_count",
    "cover_status",
    "cover_asset_id",
)
_POSITIVE_INT = re.compile(r"^[1-9][0-9]{0,15}$")


def _positive_int(value: Any, *, code: str, message: str) -> int:
    text = str(value if value is not None else "").strip()
    if not _POSITIVE_INT.fullmatch(text):
        raise SelectionBridgeError(422, code, message)
    return int(text)


def _bounded_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value


def _optional_text(value: Any, limit: int) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text[:limit] if text else None


def build_deep_link(origin: str | None, space_id: int, product_id: int | None = None) -> str | None:
    """自研 Web 深链；不带令牌，只拼整数 ID。"""
    if not origin:
        return None
    parsed = urlparse(str(origin).strip().rstrip("/"))
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        return None
    base = f"{parsed.scheme}://{parsed.netloc}"
    if product_id is None:
        return f"{base}/#/?space={space_id}"
    return f"{base}/#/spaces/{space_id}/products/{product_id}"


class SelectionLibraryService:
    def __init__(
        self,
        config: SelectionBridgeSettings | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        media_reader_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._config = config or SelectionBridgeSettings()
        self._transport = transport
        self._media_reader_factory = media_reader_factory

    # -- 配置校验 ----------------------------------------------------------
    def ensure_enabled(self) -> None:
        if not self._config.library_enabled:
            raise SelectionBridgeError(503, "library_disabled", "选品库功能未启用")

    def _allowed_spaces(self) -> list[str]:
        return self._config.parse_allowed_space_ids()

    def _ensure_space_allowed(self, space_id: str) -> None:
        allowed = self._allowed_spaces()
        if not allowed:
            raise SelectionBridgeError(
                503, "space_scope_not_configured", "未配置允许的选品空间"
            )
        if space_id not in allowed:
            raise SelectionBridgeError(403, "space_not_allowed", "目标空间不在允许范围内")

    def _base_url(self) -> str:
        base = (self._config.backend_base_url or "").strip()
        parsed = urlparse(base)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise SelectionBridgeError(503, "backend_not_configured", "选品后端地址未配置")
        return base.rstrip("/")

    def _deep_link_origin(self) -> str | None:
        origin = (self._config.deep_link_origin or "").strip().rstrip("/")
        if not origin:
            return None
        return origin if build_deep_link(origin, 1) else None

    def _headers(self) -> dict[str, str]:
        token = (self._config.service_token or "").strip()
        if not token:
            raise SelectionBridgeError(503, "service_token_missing", "服务令牌未配置")
        return {"Accept": "application/json", "Authorization": f"Bearer {token}"}

    # -- HTTP 转发 ---------------------------------------------------------
    async def _get(
        self, path: str, params: Mapping[str, Any] | None = None, *, not_found_code: str
    ) -> dict[str, Any]:
        query = {
            key: value
            for key, value in (params or {}).items()
            if value is not None
        }
        url = f"{self._base_url()}{BACKEND_PATH_PREFIX}{path}"
        if query:
            url = f"{url}?{urlencode(query)}"
        timeout = httpx.Timeout(
            self._config.total_timeout_seconds,
            connect=self._config.connect_timeout_seconds,
            read=self._config.read_timeout_seconds,
            pool=self._config.connect_timeout_seconds,
        )
        try:
            async with asyncio.timeout(self._config.total_timeout_seconds):
                async with httpx.AsyncClient(
                    timeout=timeout,
                    follow_redirects=False,
                    trust_env=False,
                    transport=self._transport,
                ) as client:
                    async with client.stream(
                        "GET", url, headers=self._headers()
                    ) as reply:
                        status = reply.status_code
                        payload = await self._read_body(reply)
        except (TimeoutError, httpx.TimeoutException):
            raise SelectionBridgeError(504, "backend_timeout", "选品后端响应超时")
        except httpx.HTTPError:
            raise SelectionBridgeError(502, "backend_unreachable", "无法连接选品后端")

        if 300 <= status < 400:
            raise SelectionBridgeError(502, "backend_redirect", "选品后端返回了重定向")
        if status in (401, 403):
            raise SelectionBridgeError(502, "backend_auth_rejected", "选品后端拒绝了服务身份")
        if status == 404:
            raise SelectionBridgeError(404, not_found_code, "目标不存在或已被清理")
        if status == 422:
            raise SelectionBridgeError(422, "backend_validation_failed", "选品后端拒绝了非法输入")
        if status in (502, 503, 504):
            raise SelectionBridgeError(status, "backend_unavailable", "选品后端不可用")
        if not 200 <= status < 300:
            raise SelectionBridgeError(502, "backend_error", "选品后端返回异常状态")
        return self._decode_json(payload)

    async def _read_body(self, reply: httpx.Response) -> bytes:
        limit = min(
            int(self._config.response_body_limit_bytes or MAX_RESPONSE_BYTES),
            MAX_RESPONSE_BYTES,
        )
        declared = reply.headers.get("content-length")
        if declared is not None:
            try:
                if int(declared) > limit:
                    raise SelectionBridgeError(
                        413, "backend_response_too_large", "选品后端响应超限"
                    )
            except ValueError:
                pass
        chunks: list[bytes] = []
        total = 0
        async for chunk in reply.aiter_bytes():
            total += len(chunk)
            if total > limit:
                raise SelectionBridgeError(
                    413, "backend_response_too_large", "选品后端响应超限"
                )
            chunks.append(chunk)
        return b"".join(chunks)

    @staticmethod
    def _decode_json(payload: bytes) -> dict[str, Any]:
        if not payload:
            raise SelectionBridgeError(502, "backend_response_invalid", "选品后端返回空响应")
        try:
            parsed = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise SelectionBridgeError(502, "backend_response_invalid", "选品后端响应不是有效 JSON")
        if not isinstance(parsed, dict):
            raise SelectionBridgeError(502, "backend_response_invalid", "选品后端响应不是对象")
        return parsed

    @staticmethod
    def _check_schema(payload: Mapping[str, Any], expected: str) -> None:
        if payload.get("schema_version") != expected:
            raise SelectionBridgeError(502, "contract_mismatch", "选品后端协议版本不兼容")

    # -- 投影 --------------------------------------------------------------
    def _space_entries(self, payload: Mapping[str, Any]) -> list[dict[str, Any]]:
        self._check_schema(payload, SPACES_SCHEMA_VERSION)
        allowed = set(self._allowed_spaces())
        items = payload.get("items")
        if not isinstance(items, list):
            raise SelectionBridgeError(502, "backend_response_invalid", "空间列表格式无效")
        spaces: list[dict[str, Any]] = []
        for entry in items:
            if not isinstance(entry, Mapping):
                continue
            space_id = entry.get("space_id")
            if isinstance(space_id, bool) or not isinstance(space_id, int) or space_id <= 0:
                continue
            if str(space_id) not in allowed:
                continue
            spaces.append(
                {"space_id": str(space_id), "name": str(entry.get("name") or "")[:100]}
            )
        return spaces

    def _library_item(
        self, raw: Any, *, space_id: int, origin: str | None
    ) -> dict[str, Any] | None:
        if not isinstance(raw, Mapping):
            return None
        product_id = raw.get("product_id")
        if isinstance(product_id, bool) or not isinstance(product_id, int) or product_id <= 0:
            return None
        media = []
        for entry in list(raw.get("media") or [])[:MAX_MEDIA_ITEMS]:
            if not isinstance(entry, Mapping):
                continue
            asset_id = entry.get("asset_id")
            position = entry.get("position")
            if isinstance(asset_id, bool):
                asset_id = None
            if not isinstance(asset_id, int) or asset_id <= 0:
                asset_id = None
            if isinstance(position, bool) or not isinstance(position, int) or not 0 <= position <= 29:
                continue
            media.append(
                {
                    "asset_id": asset_id,
                    "position": position,
                    "status": str(entry.get("status") or "unknown")[:30],
                }
            )
        item = {field: raw.get(field) for field in _ITEM_FIELDS}
        item["product_id"] = product_id
        item["source_item_id"] = _optional_text(raw.get("source_item_id"), 100)
        item["link"] = _optional_text(raw.get("link"), 2048)
        item["title"] = str(raw.get("title") or "")[:500]
        item["price_raw"] = _optional_text(raw.get("price_raw"), 100)
        item["price_amount"] = _optional_text(raw.get("price_amount"), 50)
        item["currency"] = str(raw.get("currency") or "CNY")[:10]
        item["source_status"] = str(raw.get("source_status") or "unknown")[:30]
        item["disposition"] = str(raw.get("disposition") or "unknown")[:30]
        item["version"] = _bounded_int(raw.get("version"))
        item["observation_count"] = max(
            0, _bounded_int(raw.get("observation_count"))
        )
        item["media_cached_count"] = max(
            0, _bounded_int(raw.get("media_cached_count"))
        )
        item["media_total_count"] = max(
            0, _bounded_int(raw.get("media_total_count"))
        )
        item["media_status"] = str(raw.get("media_status") or "unknown")[:30]
        item["cover_status"] = str(raw.get("cover_status") or "unknown")[:30]
        cover_asset_id = raw.get("cover_asset_id")
        if isinstance(cover_asset_id, bool) or not isinstance(cover_asset_id, int) or cover_asset_id <= 0:
            cover_asset_id = None
        item["cover_asset_id"] = cover_asset_id
        for field in ("last_seen_at", "last_success_at", "latest_observed_at"):
            item[field] = _optional_text(raw.get(field), 64)
        item["media"] = media
        item["deep_link"] = build_deep_link(origin, space_id, product_id)
        return item

    # -- 对外操作 ----------------------------------------------------------
    async def config(self) -> dict[str, Any]:
        self.ensure_enabled()
        if not self._allowed_spaces():
            raise SelectionBridgeError(
                503, "space_scope_not_configured", "未配置允许的选品空间"
            )
        payload = await self._get(
            "/spaces", not_found_code="spaces_not_found"
        )
        spaces = self._space_entries(payload)
        origin = self._deep_link_origin()
        return {
            "schema_version": CONSOLE_SELECTION_SCHEMA,
            "spaces": spaces,
            "deep_link_origin": origin,
            "workspace_deep_link": (
                build_deep_link(origin, int(spaces[0]["space_id"]))
                if spaces
                else None
            ),
        }

    async def library(
        self,
        space_id: str,
        *,
        disposition: str | None = None,
        q: str | None = None,
        min_price: str | None = None,
        max_price: str | None = None,
        sort_by: str = "last_seen_at",
        sort_order: str = "desc",
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        self.ensure_enabled()
        space = _positive_int(space_id, code="invalid_space_id", message="空间 ID 无效")
        self._ensure_space_allowed(str(space))
        if disposition is not None and disposition not in DISPOSITIONS:
            raise SelectionBridgeError(422, "invalid_disposition", "处置状态无效")
        if sort_by not in SORT_FIELDS:
            raise SelectionBridgeError(422, "invalid_sort", "排序字段无效")
        if sort_order not in SORT_ORDERS:
            raise SelectionBridgeError(422, "invalid_sort", "排序方向无效")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_PAGE_SIZE:
            raise SelectionBridgeError(422, "invalid_limit", "每页数量必须在 1-100 之间")
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            raise SelectionBridgeError(422, "invalid_offset", "偏移量必须是非负整数")
        text = None if q is None else str(q).strip()
        if text is not None and len(text) > 120:
            raise SelectionBridgeError(422, "invalid_query", "搜索词不能超过 120 个字符")
        if text == "":
            text = None
        payload = await self._get(
            f"/spaces/{space}/library",
            {
                "disposition": disposition,
                "q": text,
                "min_price": min_price,
                "max_price": max_price,
                "sort_by": sort_by,
                "sort_order": sort_order,
                "limit": limit,
                "offset": offset,
            },
            not_found_code="library_not_found",
        )
        self._check_schema(payload, LIBRARY_SCHEMA_VERSION)
        if payload.get("space_id") != space:
            raise SelectionBridgeError(502, "contract_mismatch", "选品库空间与请求不一致")
        raw_items = payload.get("items")
        if not isinstance(raw_items, list):
            raise SelectionBridgeError(502, "backend_response_invalid", "选品库条目格式无效")
        origin = self._deep_link_origin()
        items = [
            item
            for item in (
                self._library_item(raw, space_id=space, origin=origin)
                for raw in raw_items
            )
            if item is not None
        ]
        total = payload.get("total")
        return {
            "schema_version": CONSOLE_LIBRARY_SCHEMA,
            "space_id": str(space),
            "items": items,
            "total": max(0, _bounded_int(total)),
            "limit": limit,
            "offset": offset,
            "deep_link_origin": origin,
        }

    async def condition_report(self, space_id: str, product_id: str) -> dict[str, Any]:
        self.ensure_enabled()
        space = _positive_int(space_id, code="invalid_space_id", message="空间 ID 无效")
        self._ensure_space_allowed(str(space))
        product = _positive_int(
            product_id, code="invalid_product_id", message="商品 ID 无效"
        )
        payload = await self._get(
            f"/spaces/{space}/products/{product}/condition-report",
            not_found_code="condition_report_target_missing",
        )
        self._check_schema(payload, CONDITION_SCHEMA_VERSION)
        if payload.get("space_id") != space or payload.get("product_id") != product:
            raise SelectionBridgeError(502, "contract_mismatch", "成色报告目标与请求不一致")
        status = str(payload.get("status") or "not_generated")[:30]
        report = payload.get("report")
        evidence = []
        for entry in list(payload.get("evidence") or [])[:MAX_MEDIA_ITEMS]:
            if not isinstance(entry, Mapping):
                continue
            asset_id = entry.get("asset_id")
            position = entry.get("position")
            if isinstance(asset_id, bool) or not isinstance(asset_id, int) or asset_id <= 0:
                continue
            if isinstance(position, bool) or not isinstance(position, int) or not 0 <= position <= 29:
                continue
            evidence.append({"asset_id": asset_id, "position": position})
        return {
            "schema_version": CONSOLE_CONDITION_SCHEMA,
            "space_id": str(space),
            "product_id": product,
            "status": status,
            "generated_at": _optional_text(payload.get("generated_at"), 64),
            "report": report if isinstance(report, Mapping) else None,
            "evidence": evidence,
            "deep_link": build_deep_link(self._deep_link_origin(), space, product),
        }

    async def media(self, asset_id: Any) -> dict[str, Any]:
        self.ensure_enabled()
        if isinstance(asset_id, bool) or not isinstance(asset_id, int) or asset_id <= 0:
            raise SelectionBridgeError(422, "invalid_media_id", "资产 ID 必须是正整数")
        reader = (
            self._media_reader_factory()
            if self._media_reader_factory is not None
            else SelfBuiltMediaReader(
                base_url=self._base_url(),
                service_token=(self._config.service_token or "").strip(),
                connect_timeout_seconds=self._config.connect_timeout_seconds,
                read_timeout_seconds=self._config.read_timeout_seconds,
                total_timeout_seconds=self._config.total_timeout_seconds,
            )
        )
        return await reader.fetch(asset_id)