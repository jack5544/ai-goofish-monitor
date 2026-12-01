"""
selection-bridge.v1 —— 8010 监控台到自研选品系统的受限桥接服务。

职责：
- 用监控台自己的结果服务重新核对“用户选中的商品仍在本页且内容未漂移”；
- 把可见记录规范化为受限快照，提交给服务端固定配置的自研 API；
- 透传预览、确认、回执、业务状态查询，并做响应形状校验。

安全边界：
- 自研 base URL、来源实例、服务令牌只存在于服务端配置，绝不返回浏览器；
- 只拼接固定路径，不接受浏览器传入的 URL/path；
- 不跟随重定向，3 秒连接 / 10 秒读取 / 15 秒总截止，响应体上限 2 MiB；
- 记录 1—100 条，单条上限 64 KiB，超限整次拒绝；
- 不写入任何自研业务表，业务事实仍由自研持久化。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Literal
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field, field_validator

from src.infrastructure.config.settings import SelectionBridgeSettings
from src.services.result_file_service import validate_legacy_result_filename
from src.services.result_storage_service import query_result_records


BRIDGE_SCHEMA_VERSION = "selection-bridge.v1"
ADAPTER_SCHEMA_VERSION = "goofish-console-v1"
BACKEND_PATH_PREFIX = "/api/v1/monitor-import"

MAX_ROWS = 100
MAX_RECORD_BYTES = 64 * 1024
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_ITEM_IDS = 100

STATUS_STATES = {"candidate", "tracking", "paused", "ignored", "none", "unknown"}
SORT_FIELDS = {"crawl_time", "publish_time", "price", "keyword_hit_count"}
SORT_ORDERS = {"asc", "desc"}

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._~-]{0,127}$")
_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_NUMERIC_ID = re.compile(r"^[0-9]{1,32}$")
_PRICE_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


class SelectionBridgeError(Exception):
    """桥接层可映射为 HTTP 错误的失败。"""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = dict(details) if details else None

    def to_http_exception(self) -> HTTPException:
        detail: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details:
            detail.update(self.details)
        return HTTPException(status_code=self.status_code, detail=detail)


# ---------------------------------------------------------------------------
# 规范 JSON / 哈希
# ---------------------------------------------------------------------------

def canonical_json(payload: Any) -> str:
    """合同约定的规范 JSON：UTF-8、排序 key、紧凑分隔、拒绝 NaN/Infinity。"""
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def display_fingerprint(
    item_id: str,
    title: str,
    price_display: str,
    link: str,
) -> str:
    """浏览器显示内容指纹；前后端必须使用同一算法。"""
    return sha256_hex(
        canonical_json(
            {
                "item_id": str(item_id or ""),
                "title": str(title or ""),
                "price_display": str(price_display or ""),
                "link": str(link or ""),
            }
        )
    )


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# 价格 / 时间 / 链接规范化
# ---------------------------------------------------------------------------

def parse_price(raw: Any) -> tuple[str, str | None]:
    """返回 (price_kind, Decimal-string|None)。未知金额绝不填 0。"""
    if raw is None:
        return "unknown", None
    text = str(raw).strip()
    if not text:
        return "unknown", None
    matches = _PRICE_NUMBER.findall(text)
    if not matches:
        return "unknown", None
    looks_like_range = len(matches) >= 2 or any(
        token in text for token in ("-", "~", "至", "到")
    )
    if looks_like_range:
        return "range", None
    number = matches[0].replace(",", "")
    try:
        amount = Decimal(number)
    except InvalidOperation:
        return "unknown", None
    if "万" in text:
        amount *= 10000
    normalized = format(amount.normalize(), "f")
    return "single", normalized


def normalize_observed_at(
    raw: Any, source_timezone: str
) -> tuple[str | None, str | None, str | None]:
    """返回 (UTC ISO, 原字符串, 时区依据)。无 offset 时按配置时区解释。"""
    if raw is None:
        return None, None, None
    raw_text = str(raw).strip()
    if not raw_text:
        return None, None, None
    try:
        parsed = datetime.fromisoformat(raw_text)
    except ValueError:
        return None, raw_text, None
    if parsed.tzinfo is None:
        try:
            zone = ZoneInfo(source_timezone)
        except (ZoneInfoNotFoundError, ValueError):
            return None, raw_text, source_timezone
        parsed = parsed.replace(tzinfo=zone)
        basis = source_timezone
    else:
        basis = "embedded_offset"
    return _iso_utc(parsed), raw_text, basis


def canonical_item_link(raw: Any, item_id: str) -> tuple[str | None, str | None]:
    """返回 (规范链接|None, 问题码|None)。只接受闲鱼 item 链接。"""
    if raw is None:
        return None, "missing_link"
    text = str(raw).strip()
    if not text:
        return None, "missing_link"
    parsed = urlparse(text)
    if parsed.scheme not in {"http", "https"}:
        return None, "invalid_link"
    if parsed.username or parsed.password:
        return None, "invalid_link"
    host = (parsed.hostname or "").lower()
    if host not in {"www.goofish.com", "goofish.com", "m.goofish.com"}:
        return None, "invalid_link"
    if parsed.path.rstrip("/") not in {"/item", "/item.htm"}:
        return None, "invalid_link"
    link_id = (parse_qs(parsed.query).get("id") or [""])[0].strip()
    if not _NUMERIC_ID.match(link_id):
        return None, "invalid_link"
    if item_id and link_id != item_id:
        return None, "item_link_mismatch"
    return f"https://www.goofish.com/item?id={link_id}", None


def normalize_image_refs(raw: Any, limit: int) -> list[str]:
    if limit <= 0 or not isinstance(raw, (list, tuple)):
        return []
    refs: list[str] = []
    for entry in raw:
        text = str(entry or "").strip()
        if not text or len(text) > 2048:
            continue
        if not text.startswith(("http://", "https://")):
            continue
        if text not in refs:
            refs.append(text)
        if len(refs) >= limit:
            break
    return refs


def compute_fact_hash(record: Mapping[str, Any]) -> str:
    """对来源事实做哈希；派生字段（AI 建议/隐藏/排名）不参与。"""
    facts = {
        "adapter_schema_version": record["adapter_schema_version"],
        "item_id": record.get("item_id"),
        "link": record.get("link"),
        "title": record.get("title"),
        "price_raw": record.get("price_raw"),
        "price_kind": record.get("price_kind"),
        "price_amount": record.get("price_amount"),
        "currency": record.get("currency"),
        "source_observed_at": record.get("source_observed_at"),
        "source_observed_at_raw": record.get("source_observed_at_raw"),
        "source_timezone_basis": record.get("source_timezone_basis"),
        "source_keyword": record.get("source_keyword"),
        "source_task": record.get("source_task"),
        "result_set": record.get("result_set"),
        "image_refs": list(record.get("image_refs") or []),
    }
    return sha256_hex(canonical_json(facts))


def compute_row_key(
    *,
    source_instance_id: str,
    result_set: str,
    item_id: str,
    source_observed_at: str | None,
    fact_hash: str,
) -> str:
    return sha256_hex(
        canonical_json(
            {
                "source_instance_id": source_instance_id,
                "result_set": result_set,
                "item_id": item_id,
                "source_observed_at": source_observed_at,
                "fact_hash": fact_hash,
            }
        )
    )


def build_bridge_record(
    record: Mapping[str, Any],
    *,
    result_set: str,
    source_instance_id: str,
    source_timezone: str,
    image_ref_limit: int,
) -> dict[str, Any]:
    """把 result_storage_service 返回的记录转成受限规范记录。"""
    product = record.get("商品信息") or {}
    item_id = str(product.get("商品ID") or "").strip()
    if not item_id:
        raise SelectionBridgeError(
            422, "record_missing_item_id", "记录缺少商品ID"
        )

    title = str(product.get("商品标题") or "")
    price_raw_value = product.get("当前售价")
    price_kind, price_amount = parse_price(price_raw_value)
    link, link_issue = canonical_item_link(product.get("商品链接"), item_id)
    observed_at, observed_raw, time_basis = normalize_observed_at(
        record.get("爬取时间"), source_timezone
    )
    image_refs = normalize_image_refs(product.get("商品图片列表"), image_ref_limit)
    analysis = record.get("ai_analysis") or {}

    external_analysis = None
    if isinstance(analysis, Mapping) and analysis:
        try:
            hit_count = int(analysis.get("keyword_hit_count") or 0)
        except (TypeError, ValueError):
            hit_count = 0
        external_analysis = {
            "recommended": bool(analysis.get("is_recommended")),
            "analysis_source": analysis.get("analysis_source"),
            "keyword_hit_count": hit_count,
            "reason": str(analysis.get("reason") or "")[:2000],
        }

    record_fields: dict[str, Any] = {
        "adapter_schema_version": ADAPTER_SCHEMA_VERSION,
        "item_id": item_id,
        "link": link,
        "link_issue": link_issue,
        "title": title,
        "price_raw": None if price_raw_value is None else str(price_raw_value),
        "price_kind": price_kind,
        "price_amount": price_amount,
        "currency": "CNY",
        "source_observed_at": observed_at,
        "source_observed_at_raw": observed_raw,
        "source_timezone_basis": time_basis,
        "source_keyword": str(record.get("搜索关键字") or ""),
        "source_task": str(record.get("任务名称") or ""),
        "result_set": result_set,
        "image_refs": image_refs,
    }
    fact_hash = compute_fact_hash(record_fields)
    row_key = compute_row_key(
        source_instance_id=source_instance_id,
        result_set=result_set,
        item_id=item_id,
        source_observed_at=observed_at,
        fact_hash=fact_hash,
    )
    return {
        **record_fields,
        "row_key": row_key,
        "fact_hash": fact_hash,
        "external_analysis": external_analysis,
    }


# ---------------------------------------------------------------------------
# 请求 DTO
# ---------------------------------------------------------------------------

class SelectionTarget(BaseModel):
    space_id: str = Field(min_length=1, max_length=128)
    profile_id: str = Field(min_length=1, max_length=128)
    keyword_id: str = Field(min_length=1, max_length=128)
    expected_profile_version: int = Field(ge=1)

    @field_validator("space_id", "profile_id", "keyword_id")
    @classmethod
    def _safe_identifier(cls, value: str) -> str:
        if not _SAFE_ID.match(value):
            raise ValueError("identifier contains unsupported characters")
        return value


class SourceQuery(BaseModel):
    ai_recommended_only: bool = False
    keyword_recommended_only: bool = False
    exact_title_only: bool = False
    sort_by: Literal["crawl_time", "publish_time", "price", "keyword_hit_count"] = "crawl_time"
    sort_order: Literal["asc", "desc"] = "desc"
    page: int = Field(default=1, ge=1)
    limit: int = Field(default=20, ge=1, le=MAX_ROWS)


class SelectedItem(BaseModel):
    item_id: str = Field(min_length=1, max_length=64)
    display_fingerprint: str = Field(min_length=64, max_length=64)

    @field_validator("item_id")
    @classmethod
    def _safe_item_id(cls, value: str) -> str:
        if not re.match(r"^[0-9A-Za-z._:-]{1,64}$", value):
            raise ValueError("item_id contains unsupported characters")
        return value

    @field_validator("display_fingerprint")
    @classmethod
    def _lower_hex(cls, value: str) -> str:
        lowered = value.lower()
        if not _SHA256_HEX.match(lowered):
            raise ValueError("display_fingerprint must be sha256 hex")
        return lowered


class PreviewRequest(BaseModel):
    result_set: str = Field(min_length=1, max_length=255)
    query: SourceQuery = Field(default_factory=SourceQuery)
    selected: list[SelectedItem] = Field(min_length=1, max_length=MAX_ROWS)
    target: SelectionTarget
    request_id: str = Field(min_length=1, max_length=128)

    @field_validator("request_id")
    @classmethod
    def _safe_request_id(cls, value: str) -> str:
        if not _SAFE_ID.match(value):
            raise ValueError("request_id contains unsupported characters")
        return value


class ConfirmRequest(BaseModel):
    client_action_id: str = Field(min_length=1, max_length=128)
    preview_hash: str = Field(min_length=64, max_length=64)
    row_keys: list[str] = Field(min_length=1, max_length=MAX_ROWS)
    target: SelectionTarget

    @field_validator("client_action_id")
    @classmethod
    def _safe_action_id(cls, value: str) -> str:
        if not _SAFE_ID.match(value):
            raise ValueError("client_action_id contains unsupported characters")
        return value

    @field_validator("preview_hash")
    @classmethod
    def _preview_hash_hex(cls, value: str) -> str:
        lowered = value.lower()
        if not _SHA256_HEX.match(lowered):
            raise ValueError("preview_hash must be sha256 hex")
        return lowered

    @field_validator("row_keys")
    @classmethod
    def _unique_row_keys(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("row_keys must be unique")
        for row_key in value:
            if not _SHA256_HEX.match(row_key):
                raise ValueError("row_key must be sha256 hex")
        return value


class StatusQueryRequest(BaseModel):
    space_id: str = Field(min_length=1, max_length=128)
    item_ids: list[str] = Field(min_length=1, max_length=MAX_ITEM_IDS)

    @field_validator("space_id")
    @classmethod
    def _safe_space_id(cls, value: str) -> str:
        if not _SAFE_ID.match(value):
            raise ValueError("space_id contains unsupported characters")
        return value

    @field_validator("item_ids")
    @classmethod
    def _unique_item_ids(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item_id in value:
            text = str(item_id).strip()
            if not text or len(text) > 64 or not re.match(r"^[0-9A-Za-z._:-]+$", text):
                raise ValueError("invalid item_id")
            if text not in cleaned:
                cleaned.append(text)
        if len(cleaned) > MAX_ITEM_IDS:
            raise ValueError("too many item_ids")
        return cleaned


# ---------------------------------------------------------------------------
# 服务
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class BackendReply:
    status_code: int
    payload: dict[str, Any]


class SelectionBridgeService:
    def __init__(
        self,
        config: SelectionBridgeSettings | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], datetime] | None = None,
        result_query: Callable[..., Any] | None = None,
    ) -> None:
        self._config = config or SelectionBridgeSettings()
        self._transport = transport
        self._clock = clock or _utc_now
        self._query = result_query or query_result_records

    # -- 配置校验 ----------------------------------------------------------
    def ensure_enabled(self) -> None:
        if not self._config.enabled:
            raise SelectionBridgeError(503, "bridge_disabled", "选品桥接功能未启用")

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
        if not base:
            raise SelectionBridgeError(
                503, "backend_not_configured", "选品后端地址未配置"
            )
        parsed = urlparse(base)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise SelectionBridgeError(
                503, "backend_not_configured", "选品后端地址无效"
            )
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise SelectionBridgeError(
                503, "backend_not_configured", "选品后端地址不允许携带凭据或参数"
            )
        return base.rstrip("/")

    def _deep_link_origin(self) -> str | None:
        """固定允许的自研 Web origin；无效时不下发深链。"""
        origin = (self._config.deep_link_origin or "").strip().rstrip("/")
        if not origin:
            return None
        parsed = urlparse(origin)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return None
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            return None
        return origin

    def _headers(self) -> dict[str, str]:
        source_instance_id = (self._config.source_instance_id or "").strip()
        if not source_instance_id:
            raise SelectionBridgeError(
                503, "source_instance_not_configured", "来源实例未配置"
            )
        token = (self._config.service_token or "").strip()
        if not token:
            raise SelectionBridgeError(
                503, "service_token_missing", "服务令牌未配置"
            )
        return {
            "Accept": "application/json",
            "Authorization": f"Bearer {token}",
            "X-Source-Instance-Id": source_instance_id,
        }

    # -- HTTP 转发 ---------------------------------------------------------
    async def _call(
        self,
        method: str,
        suffix: str,
        *,
        body: Mapping[str, Any] | None = None,
        expected_status: int,
        not_found_code: str = "not_found",
    ) -> BackendReply:
        url = f"{self._base_url()}{BACKEND_PATH_PREFIX}{suffix}"
        headers = self._headers()
        timeout = httpx.Timeout(
            self._config.total_timeout_seconds,
            connect=self._config.connect_timeout_seconds,
            read=self._config.read_timeout_seconds,
            write=self._config.read_timeout_seconds,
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
                    async with client.stream(method, url, json=body, headers=headers) as reply:
                        status = reply.status_code
                        payload = await self._read_body(reply)
        except (TimeoutError, httpx.TimeoutException):
            raise SelectionBridgeError(504, "backend_timeout", "选品后端响应超时")
        except httpx.HTTPError:
            raise SelectionBridgeError(502, "backend_unreachable", "无法连接选品后端")

        if 300 <= status < 400:
            raise SelectionBridgeError(502, "backend_redirect", "选品后端返回了重定向")
        if status in (401, 403):
            raise SelectionBridgeError(
                502, "backend_auth_rejected", "选品后端拒绝了服务身份"
            )
        if status == 404:
            raise SelectionBridgeError(404, not_found_code, "目标不存在或已被清理")
        if status == 409:
            raise SelectionBridgeError(409, "backend_conflict", "目标或动作发生冲突")
        if status == 413:
            raise SelectionBridgeError(413, "backend_payload_rejected", "选品后端拒绝了超限数据")
        if status == 422:
            raise SelectionBridgeError(422, "backend_validation_failed", "选品后端拒绝了非法输入")
        if status == 400:
            raise SelectionBridgeError(422, "backend_validation_failed", "选品后端拒绝了非法输入")
        if status in (502, 503, 504):
            raise SelectionBridgeError(status, "backend_unavailable", "选品后端不可用")
        if not 200 <= status < 300:
            raise SelectionBridgeError(502, "backend_error", "选品后端返回异常状态")

        parsed = self._decode_json(payload)
        if status != expected_status:
            raise SelectionBridgeError(
                502, "backend_unexpected_status", "选品后端返回了未预期的状态码"
            )
        return BackendReply(status_code=status, payload=parsed)

    async def _read_body(self, reply: httpx.Response) -> bytes:
        limit = min(
            int(self._config.response_body_limit_bytes or MAX_RESPONSE_BYTES),
            MAX_RESPONSE_BYTES,
        )
        declared = reply.headers.get("content-length")
        if declared is not None:
            try:
                if int(declared) > limit:
                    raise SelectionBridgeError(413, "backend_response_too_large", "选品后端响应超限")
            except ValueError:
                pass
        chunks: list[bytes] = []
        total = 0
        async for chunk in reply.aiter_bytes():
            total += len(chunk)
            if total > limit:
                raise SelectionBridgeError(413, "backend_response_too_large", "选品后端响应超限")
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
        if parsed.get("error") and "schema_version" not in parsed:
            raise SelectionBridgeError(502, "backend_response_invalid", "选品后端返回了错误对象")
        return parsed

    # -- 响应校验 ---------------------------------------------------------
    @staticmethod
    def _check_schema(payload: Mapping[str, Any]) -> None:
        version = payload.get("schema_version")
        if version != BRIDGE_SCHEMA_VERSION:
            raise SelectionBridgeError(
                502, "contract_mismatch", "选品后端协议版本不兼容"
            )

    def _validate_preview_reply(
        self,
        payload: Mapping[str, Any],
        *,
        request: PreviewRequest,
        records: Sequence[Mapping[str, Any]],
    ) -> dict[str, Any]:
        self._check_schema(payload)
        preview_id = payload.get("preview_id")
        preview_hash = payload.get("preview_hash")
        expires_at = payload.get("expires_at")
        if not isinstance(preview_id, str) or not _SAFE_ID.match(preview_id):
            raise SelectionBridgeError(502, "backend_response_invalid", "预览缺少有效 preview_id")
        if not isinstance(preview_hash, str) or not _SHA256_HEX.match(preview_hash.lower()):
            raise SelectionBridgeError(502, "backend_response_invalid", "预览缺少有效 preview_hash")
        if not isinstance(expires_at, str):
            raise SelectionBridgeError(502, "backend_response_invalid", "预览缺少有效期")
        try:
            datetime.fromisoformat(expires_at)
        except ValueError:
            raise SelectionBridgeError(502, "backend_response_invalid", "预览有效期格式无效")

        target = payload.get("target")
        if not isinstance(target, Mapping):
            raise SelectionBridgeError(502, "backend_response_invalid", "预览缺少目标信息")
        expected_target = request.target.model_dump()
        for key, expected_value in expected_target.items():
            if target.get(key) != expected_value:
                raise SelectionBridgeError(
                    502, "contract_mismatch", "预览目标与请求不一致"
                )

        rows = payload.get("rows")
        if not isinstance(rows, list) or len(rows) != len(records):
            raise SelectionBridgeError(502, "backend_response_invalid", "预览行数与选择不一致")
        expected_by_row_key = {record["row_key"]: record for record in records}
        normalized_rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in rows:
            if not isinstance(row, Mapping):
                raise SelectionBridgeError(502, "backend_response_invalid", "预览行格式无效")
            row_key = row.get("row_key")
            if not isinstance(row_key, str) or row_key not in expected_by_row_key:
                raise SelectionBridgeError(502, "contract_mismatch", "预览返回了未知行键")
            if row_key in seen:
                raise SelectionBridgeError(502, "backend_response_invalid", "预览行重复")
            seen.add(row_key)
            valid = row.get("valid")
            if not isinstance(valid, bool):
                raise SelectionBridgeError(502, "backend_response_invalid", "预览行缺少有效标记")
            reason = row.get("reason")
            normalized_rows.append(
                {
                    "row_key": row_key,
                    "item_id": expected_by_row_key[row_key]["item_id"],
                    "valid": valid,
                    "reason": reason[:500] if isinstance(reason, str) else None,
                }
            )
        if seen != set(expected_by_row_key):
            raise SelectionBridgeError(502, "backend_response_invalid", "预览行不完整")

        counts = payload.get("counts")
        if not isinstance(counts, Mapping):
            raise SelectionBridgeError(502, "backend_response_invalid", "预览缺少计数")
        try:
            total_count = int(counts.get("total", -1))
            valid_count = int(counts.get("valid", -1))
            invalid_count = int(counts.get("invalid", -1))
        except (TypeError, ValueError):
            raise SelectionBridgeError(502, "backend_response_invalid", "预览计数无效")
        if total_count != len(records) or valid_count + invalid_count != total_count:
            raise SelectionBridgeError(502, "backend_response_invalid", "预览计数不一致")
        if valid_count != sum(1 for row in normalized_rows if row["valid"]):
            raise SelectionBridgeError(502, "backend_response_invalid", "预览有效行计数不一致")

        return {
            "schema_version": BRIDGE_SCHEMA_VERSION,
            "preview_id": preview_id,
            "preview_hash": preview_hash.lower(),
            "expires_at": expires_at,
            "target": expected_target,
            "counts": {
                "total": total_count,
                "valid": valid_count,
                "invalid": invalid_count,
            },
            "rows": normalized_rows,
        }

    def _validate_receipt(
        self,
        payload: Mapping[str, Any],
        *,
        expected_action_id: str | None = None,
        expected_target: SelectionTarget | None = None,
    ) -> dict[str, Any]:
        self._check_schema(payload)
        action_id = payload.get("action_id")
        preview_id = payload.get("preview_id")
        committed_at = payload.get("committed_at")
        target = payload.get("target")
        counts = payload.get("counts")
        items = payload.get("items")
        if not isinstance(action_id, str) or not _SAFE_ID.match(action_id):
            raise SelectionBridgeError(502, "backend_response_invalid", "回执缺少 action_id")
        if expected_action_id is not None and action_id != expected_action_id:
            raise SelectionBridgeError(502, "contract_mismatch", "回执 action_id 与请求不一致")
        if not isinstance(preview_id, str) or not _SAFE_ID.match(preview_id):
            raise SelectionBridgeError(502, "backend_response_invalid", "回执缺少 preview_id")
        if not isinstance(committed_at, str):
            raise SelectionBridgeError(502, "backend_response_invalid", "回执缺少提交时间")
        try:
            datetime.fromisoformat(committed_at)
        except ValueError:
            raise SelectionBridgeError(502, "backend_response_invalid", "回执提交时间格式无效")
        if not isinstance(target, Mapping) or not isinstance(target.get("space_id"), str):
            raise SelectionBridgeError(502, "backend_response_invalid", "回执缺少目标")
        if expected_target is not None and target.get("space_id") != expected_target.space_id:
            raise SelectionBridgeError(502, "contract_mismatch", "回执目标与请求不一致")
        if not isinstance(counts, Mapping) or not counts:
            raise SelectionBridgeError(502, "backend_response_invalid", "回执缺少计数")
        for value in counts.values():
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise SelectionBridgeError(502, "backend_response_invalid", "回执计数无效")
        if not isinstance(items, list) or len(items) > MAX_ROWS:
            raise SelectionBridgeError(502, "backend_response_invalid", "回执条目无效")
        for item in items:
            if not isinstance(item, Mapping):
                raise SelectionBridgeError(502, "backend_response_invalid", "回执条目格式无效")
            if not isinstance(item.get("row_key"), str) or not isinstance(
                item.get("source_item_id"), str
            ):
                raise SelectionBridgeError(502, "backend_response_invalid", "回执条目缺少行键")
        return {
            "schema_version": BRIDGE_SCHEMA_VERSION,
            "action_id": action_id,
            "preview_id": preview_id,
            "committed_at": committed_at,
            "target": dict(target),
            "counts": dict(counts),
            "items": [dict(item) for item in items],
        }

    # -- 对外操作 ---------------------------------------------------------
    async def targets(self) -> dict[str, Any]:
        self.ensure_enabled()
        allowed = self._allowed_spaces()
        if not allowed:
            raise SelectionBridgeError(
                503, "space_scope_not_configured", "未配置允许的选品空间"
            )
        reply = await self._call(
            "GET", "/targets", expected_status=200, not_found_code="targets_not_found"
        )
        payload = reply.payload
        self._check_schema(payload)
        spaces = payload.get("spaces")
        if not isinstance(spaces, list):
            raise SelectionBridgeError(502, "backend_response_invalid", "targets 缺少空间列表")
        filtered = [
            dict(space)
            for space in spaces
            if isinstance(space, Mapping) and str(space.get("space_id") or "") in allowed
        ]
        return {
            "schema_version": BRIDGE_SCHEMA_VERSION,
            "spaces": filtered,
            "deep_link_origin": self._deep_link_origin(),
        }

    async def create_preview(self, request: PreviewRequest) -> dict[str, Any]:
        self.ensure_enabled()
        self._ensure_space_allowed(request.target.space_id)
        if len(request.selected) > MAX_ROWS:
            raise SelectionBridgeError(413, "too_many_rows", "一次最多选择 100 条")
        item_ids = [selected.item_id for selected in request.selected]
        if len(set(item_ids)) != len(item_ids):
            raise SelectionBridgeError(422, "duplicate_selection", "选择中包含重复商品")

        try:
            validate_legacy_result_filename(request.result_set)
        except ValueError as exc:
            raise SelectionBridgeError(422, "invalid_result_set", str(exc))

        query = request.query
        try:
            _total, page_records = await self._query(
                request.result_set,
                ai_recommended_only=query.ai_recommended_only,
                keyword_recommended_only=query.keyword_recommended_only,
                **({"exact_title_only": True} if query.exact_title_only else {}),
                sort_by=query.sort_by,
                sort_order=query.sort_order,
                page=query.page,
                limit=query.limit,
                include_hidden=False,
            )
        except SelectionBridgeError:
            raise
        except Exception:
            raise SelectionBridgeError(500, "result_query_failed", "读取监控结果失败")

        by_item_id: dict[str, Mapping[str, Any]] = {}
        for record in page_records:
            product = record.get("商品信息") or {}
            key = str(product.get("商品ID") or "").strip()
            if key and key not in by_item_id:
                by_item_id[key] = record

        conflicts: list[dict[str, str]] = []
        chosen: list[Mapping[str, Any]] = []
        for selected in request.selected:
            record = by_item_id.get(selected.item_id)
            if record is None:
                conflicts.append({"item_id": selected.item_id, "reason": "not_visible_in_page"})
                continue
            product = record.get("商品信息") or {}
            fingerprint = display_fingerprint(
                selected.item_id,
                str(product.get("商品标题") or ""),
                str(product.get("当前售价") or ""),
                str(product.get("商品链接") or ""),
            )
            if fingerprint != selected.display_fingerprint:
                conflicts.append({"item_id": selected.item_id, "reason": "content_drift"})
                continue
            chosen.append(record)
        if conflicts:
            raise SelectionBridgeError(
                409,
                "selection_stale",
                "选择已与当前结果不一致，请查看新的预览",
                details={"conflicts": conflicts[:MAX_ROWS]},
            )

        group_keys = {
            str(record.get("任务名称") or record.get("搜索关键字") or "")
            for record in chosen
        }
        if len(group_keys) > 1:
            raise SelectionBridgeError(
                422, "mixed_task_group", "当前页只能选择一个来源任务组"
            )

        source_instance_id = (self._config.source_instance_id or "").strip()
        records = [
            build_bridge_record(
                record,
                result_set=request.result_set,
                source_instance_id=source_instance_id,
                source_timezone=self._config.source_timezone or "Asia/Shanghai",
                image_ref_limit=int(self._config.image_ref_limit),
            )
            for record in chosen
        ]
        for record in records:
            if len(canonical_json(record).encode("utf-8")) > MAX_RECORD_BYTES:
                raise SelectionBridgeError(413, "record_too_large", "单条记录超过 64 KiB")

        first = chosen[0]
        payload = {
            "schema_version": BRIDGE_SCHEMA_VERSION,
            "source_instance_id": source_instance_id,
            "request_id": request.request_id,
            "source_query": {
                "result_set": request.result_set,
                "ai_recommended_only": query.ai_recommended_only,
                "keyword_recommended_only": query.keyword_recommended_only,
                **({"exact_title_only": True} if query.exact_title_only else {}),
                "sort_by": query.sort_by,
                "sort_order": query.sort_order,
                "page": query.page,
                "limit": query.limit,
            },
            "source_task_group": {
                "task_name": str(first.get("任务名称") or ""),
                "keyword": str(first.get("搜索关键字") or ""),
                "result_set": request.result_set,
            },
            "fetched_at": _iso_utc(self._clock()),
            "target": request.target.model_dump(),
            "records": records,
        }
        if len(canonical_json(payload).encode("utf-8")) > MAX_RESPONSE_BYTES:
            raise SelectionBridgeError(413, "preview_too_large", "预览数据超过 2 MiB")

        reply = await self._call(
            "POST",
            "/previews",
            body=payload,
            expected_status=201,
            not_found_code="target_not_found",
        )
        return self._validate_preview_reply(
            reply.payload, request=request, records=records
        )

    async def confirm_preview(
        self, preview_id: str, request: ConfirmRequest
    ) -> dict[str, Any]:
        self.ensure_enabled()
        self._ensure_space_allowed(request.target.space_id)
        if not _SAFE_ID.match(preview_id):
            raise SelectionBridgeError(422, "invalid_preview_id", "预览标识无效")
        if len(request.row_keys) > MAX_ROWS:
            raise SelectionBridgeError(413, "too_many_rows", "一次最多确认 100 条")

        payload = {
            "schema_version": BRIDGE_SCHEMA_VERSION,
            "source_instance_id": (self._config.source_instance_id or "").strip(),
            "client_action_id": request.client_action_id,
            "preview_hash": request.preview_hash,
            "row_keys": request.row_keys,
            "target": request.target.model_dump(),
        }
        reply = await self._call(
            "POST",
            f"/previews/{preview_id}/confirm",
            body=payload,
            expected_status=200,
            not_found_code="preview_not_found",
        )
        return self._validate_receipt(
            reply.payload,
            expected_action_id=request.client_action_id,
            expected_target=request.target,
        )

    async def get_receipt(self, action_id: str) -> dict[str, Any]:
        self.ensure_enabled()
        if not _SAFE_ID.match(action_id):
            raise SelectionBridgeError(422, "invalid_action_id", "动作标识无效")
        reply = await self._call(
            "GET",
            f"/receipts/{action_id}",
            expected_status=200,
            not_found_code="receipt_not_found",
        )
        receipt = self._validate_receipt(reply.payload, expected_action_id=action_id)
        # 回执回放同样受允许空间约束：拿到响应后再校验，避免越权读回执。
        receipt_space_id = receipt["target"].get("space_id")
        if not isinstance(receipt_space_id, str):
            raise SelectionBridgeError(
                502, "backend_response_invalid", "回执缺少目标空间"
            )
        self._ensure_space_allowed(receipt_space_id)
        return receipt

    async def status_query(self, request: StatusQueryRequest) -> dict[str, Any]:
        self.ensure_enabled()
        self._ensure_space_allowed(request.space_id)
        payload = {
            "schema_version": BRIDGE_SCHEMA_VERSION,
            "source_instance_id": (self._config.source_instance_id or "").strip(),
            "space_id": request.space_id,
            "item_ids": request.item_ids,
        }
        reply = await self._call(
            "POST",
            "/status-query",
            body=payload,
            expected_status=200,
            not_found_code="space_not_found",
        )
        result = reply.payload
        self._check_schema(result)
        if result.get("space_id") != request.space_id:
            raise SelectionBridgeError(502, "contract_mismatch", "状态查询空间与请求不一致")
        checked_at = result.get("checked_at")
        if not isinstance(checked_at, str):
            raise SelectionBridgeError(502, "backend_response_invalid", "状态查询缺少时间")
        try:
            datetime.fromisoformat(checked_at)
        except ValueError:
            raise SelectionBridgeError(502, "backend_response_invalid", "状态查询时间格式无效")
        items = result.get("items")
        if not isinstance(items, list) or len(items) > MAX_ITEM_IDS:
            raise SelectionBridgeError(502, "backend_response_invalid", "状态查询条目无效")
        requested_ids = set(request.item_ids)
        normalized_items: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, Mapping):
                raise SelectionBridgeError(502, "backend_response_invalid", "状态查询条目格式无效")
            item_id = item.get("item_id")
            state = item.get("state")
            if not isinstance(item_id, str) or item_id not in requested_ids:
                raise SelectionBridgeError(502, "contract_mismatch", "状态查询返回了未请求的商品")
            if state not in STATUS_STATES:
                raise SelectionBridgeError(502, "backend_response_invalid", "业务状态取值无效")
            normalized_items.append(
                {
                    "item_id": item_id,
                    "state": state,
                    "product_id": item.get("product_id"),
                    "relation_version": item.get("relation_version"),
                }
            )
        return {
            "schema_version": BRIDGE_SCHEMA_VERSION,
            "space_id": request.space_id,
            "checked_at": checked_at,
            "items": normalized_items,
        }