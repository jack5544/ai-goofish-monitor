"""S2a：控制台把本地 watchlist 观测回写到自研 v2 账本。

本模块只负责构造合同请求、通过服务端 Bearer 发送并校验响应；
默认不启用（`WATCHLIST_WRITEBACK_ENABLED=false`），不自动重试，
不把令牌、原始抓取 JSON 或本地路径写入任何错误消息。
"""
from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx

from src.services.watchlist_service import WatchlistError

SCHEMA_VERSION = "observations.v2"
MAX_BATCH_SIZE = 50
_FACT_HASH = re.compile(r"^[0-9a-f]{64}$")
_NUMERIC_ID = re.compile(r"^[0-9]{1,32}$")


class ObservationWritebackError(WatchlistError):
    def __init__(
        self,
        message: str = "观测回写失败",
        *,
        status_code: int = 502,
        code: str = "observation_writeback_failed",
    ) -> None:
        super().__init__(status_code, code, message)


def _positive_int(value: Any, label: str) -> int:
    if isinstance(value, bool):
        raise ObservationWritebackError(f"{label} 必须是正整数")
    text = str(value or "").strip()
    if not _NUMERIC_ID.fullmatch(text) or int(text) <= 0:
        raise ObservationWritebackError(f"{label} 必须是正整数")
    return int(text)


def _required_text(value: Any, label: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ObservationWritebackError(f"{label} 不能为空")
    return text


def _link_matches_source_item(link: str, source_item_id: str) -> bool:
    try:
        parsed = urlparse(link)
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return False
    values = parse_qs(parsed.query).get("id")
    return bool(values) and str(values[0]).strip() == source_item_id


def _observed_at(value: Any) -> str:
    text = _required_text(value, "observed_at")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ObservationWritebackError("observed_at 必须是 ISO-8601") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ObservationWritebackError("observed_at 必须包含时区偏移")
    return text


def _image_urls(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple)) or any(
        not isinstance(url, str) or not url.strip() for url in value
    ):
        raise ObservationWritebackError("image_urls 必须是图片 URL 列表")
    return [url.strip() for url in value]


def _seller(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ObservationWritebackError("seller 必须是对象")
    return dict(value)


def build_observation(row: Mapping[str, Any]) -> dict[str, Any]:
    """把本地 `watch_observations` 行映射为 v2 合同条目（allowlist）。"""
    if not isinstance(row, Mapping):
        raise ObservationWritebackError("本地观测必须是对象")
    product_id = _positive_int(row.get("product_id"), "product_id")
    source_item_id = _required_text(row.get("item_id"), "item_id")
    if not _NUMERIC_ID.fullmatch(source_item_id):
        raise ObservationWritebackError("item_id 必须是平台数字 ID")
    link = _required_text(row.get("link"), "link")
    if not _link_matches_source_item(link, source_item_id):
        raise ObservationWritebackError("link 与 item_id 不一致")
    fact_hash = _required_text(row.get("fact_hash"), "fact_hash")
    if not _FACT_HASH.fullmatch(fact_hash):
        raise ObservationWritebackError("fact_hash 必须是 64 位小写十六进制")
    return {
        "source": "console_watchlist",
        "product_id": product_id,
        "source_item_id": source_item_id,
        "link": link,
        "observed_at": _observed_at(row.get("observed_at")),
        "fact_hash": fact_hash,
        "payload": {
            "title": str(row.get("title") or ""),
            "price_raw": str(row.get("price_raw") or ""),
            "price_amount": row.get("price_amount"),
            "source_status": str(row.get("source_status") or "unknown"),
            "image_urls": _image_urls(row.get("image_urls") or []),
            "seller": _seller(row.get("seller") or {}),
            "description": str(row.get("description") or ""),
            "want_count": row.get("want_count"),
            "browse_count": row.get("browse_count"),
            "publish_time": row.get("publish_time"),
        },
        "quality": {},
        "complete": True,
    }


def _summary_value(payload: Mapping[str, Any], key: str) -> int:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ObservationWritebackError(f"观测回写响应 {key} 无效")
    return value


class SelfBuiltObservationWriter:
    """自研 `observations.v2` 的服务端客户端。"""

    MAX_RESPONSE_BYTES = 1_000_000

    def __init__(
        self,
        *,
        base_url: str,
        service_token: str | None,
        batch_size: int = 20,
        connect_timeout_seconds: float = 3.0,
        read_timeout_seconds: float = 10.0,
        total_timeout_seconds: float = 15.0,
        transport: Any | None = None,
    ) -> None:
        self.base_url = str(base_url or "").strip().rstrip("/")
        self._service_token = str(service_token or "").strip()
        self.batch_size = int(batch_size)
        self.connect_timeout_seconds = float(connect_timeout_seconds)
        self.read_timeout_seconds = float(read_timeout_seconds)
        self.total_timeout_seconds = float(total_timeout_seconds)
        self._transport = transport

    def _validate_configuration(self) -> None:
        parsed = urlparse(self.base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ObservationWritebackError("自研观测回写地址无效", status_code=503)
        if not self._service_token:
            raise ObservationWritebackError("自研观测回写令牌未配置", status_code=503)
        if not 1 <= self.batch_size <= MAX_BATCH_SIZE:
            raise ObservationWritebackError("观测回写批次大小无效", status_code=503)
        if min(
            self.connect_timeout_seconds,
            self.read_timeout_seconds,
            self.total_timeout_seconds,
        ) <= 0:
            raise ObservationWritebackError("观测回写超时配置无效", status_code=503)

    async def write(
        self, space_id: str | int, rows: Sequence[Mapping[str, Any]]
    ) -> dict[str, Any]:
        self._validate_configuration()
        space = _positive_int(space_id, "space_id")
        if isinstance(rows, (str, bytes)) or not isinstance(rows, Sequence):
            raise ObservationWritebackError("观测批次必须是数组")
        if not rows:
            raise ObservationWritebackError("观测批次不能为空")
        if len(rows) > self.batch_size:
            raise ObservationWritebackError(
                f"观测批次超过上限 {self.batch_size}"
            )
        observations = [build_observation(row) for row in rows]
        body = {"schema_version": SCHEMA_VERSION, "observations": observations}
        url = f"{self.base_url}/api/v2/spaces/{space}/observations"
        try:
            async with asyncio.timeout(self.total_timeout_seconds):
                async with httpx.AsyncClient(
                    headers={
                        "Authorization": f"Bearer {self._service_token}",
                        "Accept": "application/json",
                    },
                    timeout=httpx.Timeout(
                        self.read_timeout_seconds,
                        connect=self.connect_timeout_seconds,
                    ),
                    follow_redirects=False,
                    transport=self._transport,
                ) as client:
                    response = await client.post(url, json=body)
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise ObservationWritebackError("观测回写请求超时") from exc
        except httpx.HTTPError as exc:
            raise ObservationWritebackError(
                f"观测回写请求失败: {type(exc).__name__}"
            ) from exc

        if response.status_code != 200:
            raise ObservationWritebackError(
                f"观测回写返回 HTTP {response.status_code}"
            )
        if len(response.content) > self.MAX_RESPONSE_BYTES:
            raise ObservationWritebackError("观测回写响应过大")
        try:
            payload = response.json()
        except ValueError as exc:
            raise ObservationWritebackError("观测回写响应不是 JSON") from exc
        return self._validate_response(payload, space, observations)

    def _validate_response(
        self,
        payload: Any,
        space_id: int,
        observations: Sequence[Mapping[str, Any]],
    ) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise ObservationWritebackError("观测回写响应结构无效")
        if payload.get("schema_version") != SCHEMA_VERSION:
            raise ObservationWritebackError(
                f"观测回写 schema 版本不匹配: {payload.get('schema_version')!r}"
            )
        if _positive_int(payload.get("space_id"), "响应 space_id") != space_id:
            raise ObservationWritebackError(f"观测回写空间不匹配: {space_id}")
        accepted = _summary_value(payload, "accepted")
        created = _summary_value(payload, "created")
        replayed = _summary_value(payload, "replayed")
        results = payload.get("results")
        if accepted != len(observations) or created + replayed != accepted:
            raise ObservationWritebackError("观测回写计数与请求不一致")
        if not isinstance(results, list) or len(results) != accepted:
            raise ObservationWritebackError("观测回写结果不完整")

        normalized: list[dict[str, Any]] = []
        for index, (sent, result) in enumerate(zip(observations, results)):
            if not isinstance(result, Mapping):
                raise ObservationWritebackError("观测回写结果结构无效")
            observation_id = result.get("observation_id")
            if (
                result.get("index") != index
                or result.get("product_id") != sent["product_id"]
                or isinstance(observation_id, bool)
                or not isinstance(observation_id, int)
                or observation_id <= 0
                or not isinstance(result.get("created"), bool)
            ):
                raise ObservationWritebackError("观测回写结果与请求不一致")
            normalized.append(
                {
                    "index": index,
                    "product_id": sent["product_id"],
                    "observation_id": observation_id,
                    "created": result["created"],
                }
            )
        actual_created = sum(1 for result in normalized if result["created"])
        if actual_created != created or len(normalized) - actual_created != replayed:
            raise ObservationWritebackError("观测回写计数与结果不一致")
        return {
            "space_id": space_id,
            "accepted": accepted,
            "created": created,
            "replayed": replayed,
            "results": normalized,
        }