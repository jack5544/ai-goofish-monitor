"""S1a：控制台按商品跟踪的领域模型、解析与运行编排。

本模块只负责本地闭环：解析目标、解析详情、计算事实哈希、编排单次运行。
不访问自研业务表、不调用 AI/通知、不涉及图片外发。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
import re
import sqlite3
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Protocol
from urllib.parse import parse_qs, urlparse

import httpx
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from src.infrastructure.config.settings import WatchlistSettings
from src.infrastructure.persistence.sqlite_connection import init_schema, sqlite_connection
from src.infrastructure.persistence.sqlite_watch_target_repository import (
    SqliteWatchTargetRepository,
)

VALID_DISPOSITIONS = {"candidate", "tracking", "paused", "ignored"}
_NUMERIC_ID = re.compile(r"^[0-9]{1,32}$")
_PRICE_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
MEDIA_POSITION_LIMIT = 29


def _positive_int_list(values: Sequence[Any], message: str) -> list[int]:
    clean: list[int] = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(message)
        clean.append(value)
    return clean


def _validate_media_id(media_id: int) -> None:
    if isinstance(media_id, bool) or not isinstance(media_id, int) or media_id <= 0:
        raise ValueError("媒体行 ID 必须是正整数")


def _sanitize_error_code(code: Any, default: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_]", "_", str(code).lower())[:80]
    return cleaned or default


class WatchlistError(Exception):
    """watchlist 可映射为 HTTP 错误的失败。"""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


class WatchlistValidationError(WatchlistError):
    def __init__(self, message: str = "跟踪目标无效") -> None:
        super().__init__(422, "invalid_target", message)


class WatchlistBusyError(WatchlistError):
    def __init__(self, message: str = "跟踪任务正在运行") -> None:
        super().__init__(409, "watchlist_busy", message)


class WatchlistDisabledError(WatchlistError):
    def __init__(self, message: str = "跟踪功能未启用") -> None:
        super().__init__(503, "watchlist_disabled", message)


class DetailParseError(WatchlistError):
    def __init__(self, message: str = "详情无法解析") -> None:
        super().__init__(422, "detail_parse_error", message)


class WatchlistSourceError(WatchlistError):
    def __init__(self, message: str = "跟踪清单不可用") -> None:
        super().__init__(502, "watchlist_source_error", message)


class DetailFetchError(WatchlistError):
    def __init__(self, message: str = "详情抓取失败", code: str = "detail_fetch_failed") -> None:
        super().__init__(502, code, message)


@dataclass(frozen=True)
class WatchTarget:
    space_id: str
    product_id: str
    source_item_id: str
    link: str
    disposition: str = "tracking"
    next_due_at: str | None = None
    tracking_interval_hours: int = 2


@dataclass(frozen=True)
class NormalizedDetail:
    item_id: str
    title: str
    price_raw: str
    price_amount: float | None
    source_status: str
    image_urls: tuple[str, ...]
    seller: dict[str, Any]
    description: str
    observed_at: str
    want_count: int | None = None
    browse_count: int | None = None
    publish_time: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    def fact_payload(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "title": self.title,
            "price_raw": self.price_raw,
            "source_status": self.source_status,
            "image_urls": list(self.image_urls),
            "seller_id": self.seller.get("seller_id"),
            "description": self.description,
        }


def canonical_json(payload: Any) -> str:
    """规范 JSON：UTF-8、排序 key、紧凑分隔、拒绝 NaN/Infinity。"""
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def compute_fact_hash(facts: Mapping[str, Any] | NormalizedDetail) -> str:
    payload = facts.fact_payload() if isinstance(facts, NormalizedDetail) else dict(facts)
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def _clean_text(value: Any, *, limit: int = 0) -> str:
    text = str(value or "").strip()
    return text[:limit] if limit else text


def _parse_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _parse_price_amount(raw: str) -> float | None:
    match = _PRICE_NUMBER.search(raw or "")
    if not match:
        return None
    try:
        return float(match.group(0).replace(",", ""))
    except ValueError:
        return None


def _link_item_id(link: str) -> str | None:
    try:
        parsed = urlparse(link)
    except ValueError:
        return None
    values = parse_qs(parsed.query).get("id")
    if not values:
        return None
    return str(values[0]).strip() or None


def parse_watch_target(raw: Mapping[str, Any]) -> WatchTarget:
    space_id = _clean_text(raw.get("space_id"))
    product_id = _clean_text(raw.get("product_id"))
    source_item_id = _clean_text(raw.get("source_item_id"))
    link = _clean_text(raw.get("link"))
    if not space_id or not product_id or not source_item_id or not link:
        raise WatchlistValidationError("space_id、product_id、source_item_id、link 均为必填")
    if not _NUMERIC_ID.fullmatch(source_item_id):
        raise WatchlistValidationError("source_item_id 必须是平台数字 ID")
    if _link_item_id(link) != source_item_id:
        raise WatchlistValidationError("link 与 source_item_id 不一致")

    disposition = _clean_text(raw.get("disposition") or "tracking").lower()
    if disposition not in VALID_DISPOSITIONS:
        raise WatchlistValidationError("disposition 无效")

    interval = _parse_int(raw.get("tracking_interval_hours"))
    if interval is None:
        interval = 2
    if interval < 1:
        raise WatchlistValidationError("tracking_interval_hours 必须为正整数")

    return WatchTarget(
        space_id=space_id,
        product_id=product_id,
        source_item_id=source_item_id,
        link=link,
        disposition=disposition,
        next_due_at=_clean_text(raw.get("next_due_at")) or None,
        tracking_interval_hours=interval,
    )


def _map_source_status(item_do: Mapping[str, Any]) -> str:
    sold_out = item_do.get("soldOut")
    if sold_out is True:
        return "sold"
    raw_status = (
        item_do.get("itemStatus")
        or item_do.get("itemStatusStr")
        or item_do.get("status")
        or ""
    )
    text = str(raw_status).strip().lower()
    if text in {"sold", "soldout", "sold_out", "已售出", "已卖出"}:
        return "sold"
    if text in {"unavailable", "removed", "deleted", "offline", "下架", "已下架"}:
        return "unavailable"
    if text in {"active", "onsale", "on_sale", "在售", "在线"}:
        return "active"
    return "unknown"


def _extract_images(item_do: Mapping[str, Any]) -> tuple[str, ...]:
    raw_images = item_do.get("imageInfos")
    urls: list[str] = []
    if isinstance(raw_images, Sequence) and not isinstance(raw_images, (str, bytes)):
        for entry in raw_images:
            if isinstance(entry, Mapping):
                url = _clean_text(entry.get("url"))
            else:
                url = _clean_text(entry)
            if url.startswith("http") and url not in urls:
                urls.append(url)
    fallback = _clean_text(item_do.get("image_url") or item_do.get("imageUrl"))
    if fallback.startswith("http") and fallback not in urls:
        urls.append(fallback)
    return tuple(urls)


def _extract_seller(seller_do: Mapping[str, Any]) -> dict[str, Any]:
    zhima = seller_do.get("zhimaLevelInfo")
    level = zhima.get("levelName") if isinstance(zhima, Mapping) else None
    return {
        "seller_id": _clean_text(seller_do.get("sellerId")) or None,
        "nickname": _clean_text(seller_do.get("nick") or seller_do.get("nickname")) or None,
        "registration_days": _parse_int(seller_do.get("userRegDay")),
        "zhima_level": _clean_text(level) or None,
    }


def parse_detail_payload(
    payload: Mapping[str, Any],
    target: WatchTarget,
    *,
    observed_at: str,
) -> NormalizedDetail:
    data = payload.get("data") if isinstance(payload.get("data"), Mapping) else payload
    item_do = data.get("itemDO") if isinstance(data.get("itemDO"), Mapping) else {}
    seller_do = data.get("sellerDO") if isinstance(data.get("sellerDO"), Mapping) else {}

    item_id = _clean_text(item_do.get("itemId") or item_do.get("id"))
    if not item_do or not item_id:
        raise DetailParseError("详情缺少商品数据")
    if item_id != target.source_item_id:
        raise DetailParseError(
            f"详情商品 ID 不一致: 期望 {target.source_item_id}，实际 {item_id}"
        )

    title = _clean_text(item_do.get("title") or item_do.get("itemTitle"), limit=500)
    price_raw = _clean_text(
        item_do.get("soldPrice")
        or item_do.get("price")
        or item_do.get("reservePrice")
        or item_do.get("priceText"),
        limit=120,
    )
    description = _clean_text(item_do.get("desc") or item_do.get("description"), limit=4000)
    publish_time = _clean_text(item_do.get("publishTime") or item_do.get("gmtCreate")) or None

    return NormalizedDetail(
        item_id=target.source_item_id,
        title=title,
        price_raw=price_raw,
        price_amount=_parse_price_amount(price_raw),
        source_status=_map_source_status(item_do),
        image_urls=_extract_images(item_do),
        seller=_extract_seller(seller_do),
        description=description,
        observed_at=observed_at,
        want_count=_parse_int(item_do.get("wantCnt")),
        browse_count=_parse_int(item_do.get("browseCnt")),
        publish_time=publish_time,
        raw=dict(payload),
    )


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _looks_like_storage_state(path: Path) -> bool:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return isinstance(payload, dict) and isinstance(payload.get("cookies"), list)


def resolve_account_state_file(
    state_file: str = "", account_state_dir: str = ""
) -> str:
    """优先使用显式存在登录态；否则从账号目录挑选真正的 storage_state。"""
    if state_file and os.path.exists(state_file):
        return state_file
    directory = account_state_dir or os.getenv("ACCOUNT_STATE_DIR", "state")
    for candidate in sorted(Path(directory).glob("*.json")):
        if _looks_like_storage_state(candidate):
            return str(candidate)
    return state_file


DETAIL_API_PATTERN = "h5api.m.goofish.com/h5/mtop.taobao.idle.pc.detail"


def build_detail_url(item_id: str) -> str:
    value = _clean_text(item_id)
    if not _NUMERIC_ID.fullmatch(value):
        raise WatchlistValidationError("source_item_id 必须是平台数字 ID")
    return f"https://www.goofish.com/item?id={value}"


def ensure_not_risk_controlled(payload: Mapping[str, Any]) -> None:
    ret = payload.get("ret")
    text = ret if isinstance(ret, str) else canonical_json(ret or [])
    if "FAIL_SYS_USER_VALIDATE" in text:
        raise DetailFetchError("检测到闲鱼风控验证", code="risk_control")
    if "FAIL_SYS_SESSION_EXPIRED" in text:
        raise DetailFetchError("闲鱼登录状态已过期", code="login_state_expired")


class GoofishDetailFetcher:
    """按商品 ID 抓取详情接口 JSON。

    默认使用已登录的 Playwright storage_state；测试通过 loader 注入合成响应。
    """

    def __init__(
        self,
        *,
        state_file: str = "",
        headless: bool = True,
        timeout_ms: int = 30000,
        cleanup_timeout_ms: int = 5000,
        loader: Callable[[str], Awaitable[Mapping[str, Any]]] | None = None,
    ) -> None:
        self.state_file = state_file
        self.headless = headless
        self.timeout_ms = max(1000, int(timeout_ms))
        self.cleanup_timeout_ms = max(1, int(cleanup_timeout_ms))
        self.loader = loader

    async def fetch(self, target: WatchTarget) -> Mapping[str, Any]:
        url = build_detail_url(target.source_item_id)
        if self.loader is not None:
            payload = await self.loader(url)
        else:
            payload = await self._load_with_playwright(url)
        if not isinstance(payload, Mapping):
            raise DetailFetchError("详情接口返回非对象", code="invalid_payload")
        ensure_not_risk_controlled(payload)
        return payload

    async def _load_with_playwright(self, url: str) -> Mapping[str, Any]:
        if not self.state_file or not os.path.exists(self.state_file):
            raise DetailFetchError(
                f"登录状态文件不存在: {self.state_file or '(未配置)'}",
                code="state_missing",
            )
        try:
            from playwright.async_api import TimeoutError as PlaywrightTimeoutError
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise DetailFetchError("Playwright 未安装", code="playwright_missing") from exc

        browser: Any = None
        context: Any = None
        page: Any = None
        playwright: Any = None
        # 不使用 async with：manager 退出抛错会遮蔽主失败，改为在 finally 逐步有界清理。
        manager = async_playwright()
        try:
            playwright = await manager.start()
            browser = await playwright.chromium.launch(headless=self.headless)
            context = await browser.new_context(storage_state=self.state_file)
            page = await context.new_page()
            async with page.expect_response(
                lambda response: DETAIL_API_PATTERN in response.url,
                timeout=self.timeout_ms,
            ) as detail_info:
                await page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=self.timeout_ms,
                )
            response = await detail_info.value
            if not response.ok:
                raise DetailFetchError(
                    f"详情接口返回 HTTP {response.status}",
                    code="http_error",
                )
            return await response.json()
        except DetailFetchError:
            raise
        except (TimeoutError, asyncio.TimeoutError, PlaywrightTimeoutError) as exc:
            raise DetailFetchError(
                f"详情抓取超时: {exc}", code="detail_fetch_timeout"
            ) from exc
        except Exception as exc:  # noqa: BLE001 - 统一映射为可回滚的抓取失败
            raise DetailFetchError(f"详情抓取失败: {exc}") from exc
        finally:
            await self._close_quietly(page, "close")
            await self._close_quietly(context, "close")
            await self._close_quietly(browser, "close")
            await self._close_quietly(playwright, "stop")

    async def _close_quietly(self, resource: Any, method: str) -> None:
        """清理单个已创建资源：每步独立有界，失败不遮蔽主错误。"""
        if resource is None:
            return
        closer = getattr(resource, method, None)
        if closer is None:
            return
        try:
            await asyncio.wait_for(closer(), timeout=self.cleanup_timeout_ms / 1000)
        except Exception:  # noqa: BLE001 - 清理错误不得替换主失败
            return


@dataclass
class RunReport:
    run_id: str
    started_at: str
    finished_at: str
    targets_total: int = 0
    fetched: int = 0
    inserted: int = 0
    skipped: int = 0
    failed: int = 0
    stop_reason: str = "completed"
    errors: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "targets_total": self.targets_total,
            "fetched": self.fetched,
            "inserted": self.inserted,
            "skipped": self.skipped,
            "failed": self.failed,
            "stop_reason": self.stop_reason,
            "errors": list(self.errors),
        }


class WatchTargetSource(Protocol):
    async def load(self) -> list[WatchTarget]: ...


class DetailFetcher(Protocol):
    async def fetch(self, target: WatchTarget) -> Mapping[str, Any]: ...


class ObservationStore(Protocol):
    def record(
        self,
        target: WatchTarget,
        detail: NormalizedDetail,
        *,
        run_id: str,
        fetched_at: str,
    ) -> bool: ...


class LocalWatchlistSource:
    """从本地 JSON 读取跟踪清单；用于 S1a 与合成测试。"""

    def __init__(self, path: str) -> None:
        self.path = path

    async def load(self) -> list[WatchTarget]:
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except FileNotFoundError as exc:
            raise WatchlistSourceError(f"跟踪清单不存在: {self.path}") from exc
        except (OSError, json.JSONDecodeError) as exc:
            raise WatchlistSourceError(f"跟踪清单无法读取: {exc}") from exc

        rows = payload.get("targets") if isinstance(payload, Mapping) else payload
        if not isinstance(rows, list):
            raise WatchlistSourceError("跟踪清单必须是数组或 {\"targets\": []}")

        targets: list[WatchTarget] = []
        for row in rows:
            if not isinstance(row, Mapping):
                raise WatchlistSourceError("跟踪清单条目必须是对象")
            targets.append(parse_watch_target(row))
        return targets


class SqliteWatchTargetSource:
    """Reload the local SQLite authority each round; JSON is import-only compatibility."""

    def __init__(
        self,
        legacy_path: str | None = None,
        *,
        repository: SqliteWatchTargetRepository | None = None,
    ) -> None:
        self.legacy_path = legacy_path
        self.repository = repository or SqliteWatchTargetRepository()

    async def load(self) -> list[WatchTarget]:
        if self.repository.count() == 0 and self.legacy_path and Path(self.legacy_path).is_file():
            legacy = await LocalWatchlistSource(self.legacy_path).load()
            self.repository.import_legacy(
                {
                    "space_id": target.space_id,
                    "product_id": target.product_id,
                    "source_item_id": target.source_item_id,
                    "link": target.link,
                    "disposition": target.disposition,
                    "tracking_interval_hours": target.tracking_interval_hours,
                }
                for target in legacy
            )
        return [
            parse_watch_target(
                {
                    "space_id": row["space_id"],
                    "product_id": row["product_id"],
                    "source_item_id": row["source_item_id"],
                    "link": row["link"],
                    "disposition": row["status"],
                    "tracking_interval_hours": row["tracking_interval_hours"],
                }
            )
            for row in self.repository.list_all()
        ]


class SelfBuiltWatchTargetSource:
    """通过自研 v2 只读接口读取 tracking 清单。

    令牌只存在于服务端请求头；任何错误消息、状态输出都不包含令牌。
    一旦任何一页无法通过合同校验，整次读取失败，不降级为空清单。
    """

    SCHEMA_VERSION = "watch-targets.v2"
    MAX_RESPONSE_BYTES = 1_000_000

    def __init__(
        self,
        *,
        base_url: str,
        service_token: str | None,
        space_ids: Sequence[str],
        page_size: int = 20,
        max_targets: int = 100,
        connect_timeout_seconds: float = 3.0,
        read_timeout_seconds: float = 10.0,
        total_timeout_seconds: float = 15.0,
        transport: Any | None = None,
    ) -> None:
        self.base_url = str(base_url or "").strip().rstrip("/")
        self._service_token = str(service_token or "").strip()
        self.space_ids = tuple(str(space_id).strip() for space_id in space_ids)
        self.page_size = int(page_size)
        self.max_targets = int(max_targets)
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
            raise WatchlistSourceError("自研跟踪清单地址无效")
        if not self._service_token:
            raise WatchlistSourceError("自研跟踪清单令牌未配置")
        if not self.space_ids:
            raise WatchlistSourceError("自研跟踪清单空间未配置")
        if any(not space_id.isdigit() or int(space_id) <= 0 for space_id in self.space_ids):
            raise WatchlistSourceError("自研跟踪清单空间 ID 无效")
        if not 1 <= self.page_size <= 100:
            raise WatchlistSourceError("自研跟踪清单分页大小无效")
        if self.max_targets < 1:
            raise WatchlistSourceError("自研跟踪清单上限无效")
        if min(
            self.connect_timeout_seconds,
            self.read_timeout_seconds,
            self.total_timeout_seconds,
        ) <= 0:
            raise WatchlistSourceError("自研跟踪清单超时配置无效")

    async def load(self) -> list[WatchTarget]:
        self._validate_configuration()
        targets: list[WatchTarget] = []
        seen: set[tuple[str, str]] = set()
        deadline = time.monotonic() + self.total_timeout_seconds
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
                    for space_id in self.space_ids:
                        await self._load_space(client, space_id, targets, seen, deadline)
        except TimeoutError as exc:
            raise WatchlistSourceError("跟踪清单请求超时") from exc
        except httpx.TimeoutException as exc:
            raise WatchlistSourceError("跟踪清单请求超时") from exc
        except httpx.HTTPError as exc:
            raise WatchlistSourceError(
                f"跟踪清单请求失败: {type(exc).__name__}"
            ) from exc
        return targets

    async def _load_space(
        self,
        client: httpx.AsyncClient,
        space_id: str,
        targets: list[WatchTarget],
        seen: set[tuple[str, str]],
        deadline: float,
    ) -> None:
        cursor: int | None = None
        while len(targets) < self.max_targets:
            remaining = self.max_targets - len(targets)
            items, next_cursor = await self._fetch_page(
                client, space_id, cursor, min(self.page_size, remaining)
            )
            if time.monotonic() > deadline:
                raise WatchlistSourceError("跟踪清单请求超时")
            for index, raw in enumerate(items):
                target = self._parse_item(raw, space_id, index)
                key = (target.space_id, target.source_item_id)
                if key in seen:
                    continue
                seen.add(key)
                targets.append(target)
                if len(targets) >= self.max_targets:
                    break
            if len(targets) >= self.max_targets or next_cursor is None:
                return
            previous = cursor if cursor is not None else -1
            if next_cursor <= previous:
                raise WatchlistSourceError("跟踪清单游标未前进")
            cursor = next_cursor

    async def _fetch_page(
        self,
        client: httpx.AsyncClient,
        space_id: str,
        cursor: int | None,
        limit: int,
    ) -> tuple[list[Any], int | None]:
        params: dict[str, Any] = {"limit": limit}
        if cursor is not None:
            params["cursor"] = cursor
        url = f"{self.base_url}/api/v2/spaces/{space_id}/watch-targets"
        response = await client.get(url, params=params)
        if response.status_code != 200:
            raise WatchlistSourceError(
                f"跟踪清单返回 HTTP {response.status_code}"
            )
        if len(response.content) > self.MAX_RESPONSE_BYTES:
            raise WatchlistSourceError("跟踪清单响应过大")
        try:
            payload = response.json()
        except ValueError as exc:
            raise WatchlistSourceError("跟踪清单响应不是 JSON") from exc
        return self._validate_page(payload, space_id)

    def _validate_page(
        self, payload: Any, space_id: str
    ) -> tuple[list[Any], int | None]:
        if not isinstance(payload, Mapping):
            raise WatchlistSourceError("跟踪清单响应结构无效")
        if payload.get("schema_version") != self.SCHEMA_VERSION:
            raise WatchlistSourceError(
                f"跟踪清单 schema 版本不匹配: {payload.get('schema_version')!r}"
            )
        if _parse_int(payload.get("space_id")) != int(space_id):
            raise WatchlistSourceError(f"跟踪清单空间不匹配: {space_id}")
        items = payload.get("items")
        if not isinstance(items, list):
            raise WatchlistSourceError("跟踪清单 items 无效")
        next_cursor = payload.get("next_cursor")
        if next_cursor is not None and (
            isinstance(next_cursor, bool)
            or not isinstance(next_cursor, int)
            or next_cursor < 0
        ):
            raise WatchlistSourceError("跟踪清单 next_cursor 无效")
        return items, next_cursor

    def _parse_item(self, raw: Any, space_id: str, index: int) -> WatchTarget:
        if not isinstance(raw, Mapping):
            raise WatchlistSourceError(
                f"跟踪清单条目无效: space={space_id} index={index}"
            )
        try:
            target = parse_watch_target(raw)
        except WatchlistError as exc:
            raise WatchlistSourceError(
                f"跟踪清单条目无效: space={space_id} index={index}: {exc.message}"
            ) from exc
        if target.space_id != space_id:
            raise WatchlistSourceError(
                f"跟踪清单条目空间不匹配: space={space_id} index={index}"
            )
        if target.disposition != "tracking":
            raise WatchlistSourceError(
                f"跟踪清单条目状态不是 tracking: space={space_id} index={index}"
            )
        return target


class SqliteObservationStore:
    """本地观测暂存。唯一键 (space_id, item_id, fact_hash) 保证幂等。"""

    def __init__(self, db_path: str | None = None) -> None:
        self.db_path = db_path
        with sqlite_connection(self.db_path) as conn:
            init_schema(conn)

    def record(
        self,
        target: WatchTarget,
        detail: NormalizedDetail,
        *,
        run_id: str,
        fetched_at: str,
    ) -> bool:
        fact_hash = compute_fact_hash(detail)
        values = (
            run_id,
            target.space_id,
            target.product_id,
            detail.item_id,
            detail.observed_at,
            fetched_at,
            detail.source_status,
            detail.title,
            detail.price_raw,
            detail.price_amount,
            target.link,
            canonical_json(list(detail.image_urls)),
            canonical_json(detail.seller),
            detail.description,
            detail.want_count,
            detail.browse_count,
            detail.publish_time,
            fact_hash,
            canonical_json(detail.raw),
        )
        try:
            with sqlite_connection(self.db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO watch_observations (
                        run_id, space_id, product_id, item_id,
                        observed_at, fetched_at, source_status,
                        title, price_raw, price_amount, link,
                        image_urls_json, seller_json, description,
                        want_count, browse_count, publish_time,
                        fact_hash, raw_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    values,
                )
                conn.commit()
            return True
        except sqlite3.IntegrityError as exc:
            if "watch_observations" not in str(exc) and "UNIQUE" not in str(exc).upper():
                raise
            return False

    def list_recent(self, limit: int = 50) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 200))
        with sqlite_connection(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM watch_observations ORDER BY id DESC LIMIT ?",
                (safe_limit,),
            ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            payload = dict(row)
            payload.pop("raw_json", None)
            payload["image_urls"] = json.loads(payload.pop("image_urls_json") or "[]")
            payload["seller"] = json.loads(payload.pop("seller_json") or "{}")
            result.append(payload)
        return result

    def list_pending(self, limit: int = 500) -> list[dict[str, Any]]:
        """待回写观测（按插入序）；不返回 raw_json。"""
        safe_limit = max(1, min(int(limit), 1000))
        with sqlite_connection(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM watch_observations"
                " WHERE delivery_state = 'pending' ORDER BY id ASC LIMIT ?",
                (safe_limit,),
            ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            payload = dict(row)
            payload.pop("raw_json", None)
            payload["image_urls"] = json.loads(payload.pop("image_urls_json") or "[]")
            payload["seller"] = json.loads(payload.pop("seller_json") or "{}")
            result.append(payload)
        return result

    def mark_delivered(
        self,
        ids: Sequence[int],
        remote_observation_ids: Sequence[int] | None = None,
    ) -> int:
        if remote_observation_ids is None:
            return self._mark_delivery(ids, state="delivered", error_code=None)
        row_ids = _positive_int_list(ids, "观测行 ID 必须是正整数")
        remote_ids = _positive_int_list(
            remote_observation_ids, "自研观测 ID 必须是正整数"
        )
        if len(row_ids) != len(remote_ids):
            raise ValueError("自研观测 ID 数量与观测行不一致")
        updated = 0
        with sqlite_connection(self.db_path) as conn:
            for row_id, remote_id in zip(row_ids, remote_ids):
                cursor = conn.execute(
                    "UPDATE watch_observations SET delivery_state = 'delivered',"
                    " error_code = NULL, remote_observation_id = ?"
                    " WHERE id = ? AND delivery_state = 'pending'",
                    (remote_id, row_id),
                )
                updated += cursor.rowcount
            conn.commit()
        return updated

    def mark_error(self, ids: Sequence[int], code: str) -> int:
        return self._mark_delivery(ids, state="pending", error_code=code)

    def enqueue_media_ready(self, limit: int = 50) -> int:
        """把已回写并拿到自研观测 ID 的本地观测展开为媒体队列行。"""
        safe_limit = max(1, min(int(limit), 500))
        now = utc_now_iso()
        inserted = 0
        with sqlite_connection(self.db_path) as conn:
            rows = conn.execute(
                "SELECT id, space_id, product_id, image_urls_json,"
                " remote_observation_id FROM watch_observations"
                " WHERE delivery_state = 'delivered' AND media_enqueued = 0"
                " AND remote_observation_id > 0 ORDER BY id ASC LIMIT ?",
                (safe_limit,),
            ).fetchall()
            for row in rows:
                try:
                    urls = json.loads(row["image_urls_json"] or "[]")
                except ValueError:
                    urls = []
                if not isinstance(urls, list):
                    urls = []
                try:
                    product_id = int(str(row["product_id"]).strip())
                except (TypeError, ValueError):
                    product_id = 0
                observation_id = int(row["remote_observation_id"] or 0)
                if product_id > 0 and observation_id > 0:
                    for position, url in enumerate(urls[: MEDIA_POSITION_LIMIT + 1]):
                        if not isinstance(url, str) or not url.strip():
                            continue
                        cursor = conn.execute(
                            "INSERT OR IGNORE INTO watch_media_items"
                            " (space_id, product_id, observation_id, position,"
                            " source_url, status, attempts, created_at, updated_at)"
                            " VALUES (?, ?, ?, ?, ?, 'pending', 0, ?, ?)",
                            (
                                str(row["space_id"]),
                                product_id,
                                observation_id,
                                position,
                                url.strip(),
                                now,
                                now,
                            ),
                        )
                        inserted += cursor.rowcount
                conn.execute(
                    "UPDATE watch_observations SET media_enqueued = 1 WHERE id = ?",
                    (row["id"],),
                )
            conn.commit()
        return inserted

    def list_pending_media(self, limit: int = 100) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 1000))
        with sqlite_connection(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM watch_media_items WHERE status = 'pending'"
                " ORDER BY id ASC LIMIT ?",
                (safe_limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def mark_media_delivered(
        self, media_id: int, *, asset_id: int, content_hash: str
    ) -> int:
        if isinstance(media_id, bool) or not isinstance(media_id, int) or media_id <= 0:
            raise ValueError("媒体行 ID 必须是正整数")
        if (
            isinstance(asset_id, bool)
            or not isinstance(asset_id, int)
            or asset_id <= 0
        ):
            raise ValueError("媒体资产 ID 必须是正整数")
        if not isinstance(content_hash, str) or not re.fullmatch(
            r"[0-9a-f]{64}", content_hash
        ):
            raise ValueError("媒体内容哈希必须是 64 位小写十六进制")
        with sqlite_connection(self.db_path) as conn:
            cursor = conn.execute(
                "UPDATE watch_media_items SET status = 'delivered', asset_id = ?,"
                " content_hash = ?, error_code = NULL, updated_at = ?"
                " WHERE id = ? AND status = 'pending'",
                (asset_id, content_hash, utc_now_iso(), media_id),
            )
            conn.commit()
            return cursor.rowcount

    def mark_media_failed(
        self, media_id: int, code: str, *, max_attempts: int = 3
    ) -> int:
        _validate_media_id(media_id)
        attempts = max(1, int(max_attempts))
        with sqlite_connection(self.db_path) as conn:
            cursor = conn.execute(
                "UPDATE watch_media_items SET attempts = attempts + 1,"
                " status = CASE WHEN attempts + 1 >= ? THEN 'failed' ELSE 'pending' END,"
                " error_code = ?, updated_at = ?"
                " WHERE id = ? AND status = 'pending'",
                (
                    attempts,
                    _sanitize_error_code(code, "media_writeback_failed"),
                    utc_now_iso(),
                    media_id,
                ),
            )
            conn.commit()
            return cursor.rowcount

    def defer_media(self, media_id: int, code: str) -> int:
        """系统级故障（鉴权/服务不可用）只记录错误，不消耗重试次数。"""
        _validate_media_id(media_id)
        with sqlite_connection(self.db_path) as conn:
            cursor = conn.execute(
                "UPDATE watch_media_items SET error_code = ?, updated_at = ?"
                " WHERE id = ? AND status = 'pending'",
                (
                    _sanitize_error_code(code, "media_writeback_failed"),
                    utc_now_iso(),
                    media_id,
                ),
            )
            conn.commit()
            return cursor.rowcount

    def _mark_delivery(
        self,
        ids: Sequence[int],
        *,
        state: str,
        error_code: str | None,
    ) -> int:
        clean: list[int] = []
        for value in _positive_int_list(ids, "观测行 ID 必须是正整数"):
            if value not in clean:
                clean.append(value)
        if not clean:
            return 0
        if error_code is not None:
            error_code = _sanitize_error_code(error_code, "writeback_failed")
        placeholders = ",".join("?" for _ in clean)
        with sqlite_connection(self.db_path) as conn:
            cursor = conn.execute(
                f"UPDATE watch_observations SET delivery_state = ?, error_code = ?"
                f" WHERE id IN ({placeholders}) AND delivery_state = 'pending'",
                [state, error_code, *clean],
            )
            conn.commit()
            return cursor.rowcount


class WatchlistRunner:
    """单次串行运行：限速、失败熔断、幂等落库。"""

    def __init__(
        self,
        source: WatchTargetSource,
        fetcher: DetailFetcher,
        store: ObservationStore,
        *,
        max_items: int = 20,
        min_delay_seconds: float = 3.0,
        max_delay_seconds: float = 6.0,
        max_runtime_seconds: int = 900,
        failure_threshold: int = 3,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        rng: random.Random | None = None,
        now: Callable[[], str] = utc_now_iso,
    ) -> None:
        self.source = source
        self.fetcher = fetcher
        self.store = store
        self.max_items = max(1, int(max_items))
        self.min_delay_seconds = max(0.0, float(min_delay_seconds))
        self.max_delay_seconds = max(self.min_delay_seconds, float(max_delay_seconds))
        self.max_runtime_seconds = max(0, int(max_runtime_seconds))
        self.failure_threshold = max(1, int(failure_threshold))
        self.sleep = sleep
        self.clock = clock
        self.rng = rng or random.Random()
        self.now = now

    async def run_once(self) -> RunReport:
        started = self.now()
        started_clock = self.clock()
        report = RunReport(
            run_id=started,
            started_at=started,
            finished_at=started,
        )

        try:
            targets = await self.source.load()
        except WatchlistError as exc:
            report.stop_reason = "source_error"
            report.errors.append({"code": exc.code, "message": exc.message})
            report.finished_at = self.now()
            return report

        tracking = [target for target in targets if target.disposition == "tracking"]
        report.targets_total = len(tracking)
        if not tracking:
            report.stop_reason = "empty_targets"
            report.finished_at = self.now()
            return report

        consecutive_failures = 0
        selected = tracking[: self.max_items]
        for index, target in enumerate(selected):
            if self.clock() - started_clock >= self.max_runtime_seconds:
                report.stop_reason = "runtime_limit"
                break

            try:
                raw = await self.fetcher.fetch(target)
                observed_at = _clean_text(raw.get("observed_at")) or self.now()
                detail = parse_detail_payload(raw, target, observed_at=observed_at)
                fetched_at = self.now()
                inserted = self.store.record(
                    target, detail, run_id=report.run_id, fetched_at=fetched_at
                )
            except WatchlistError as exc:
                report.failed += 1
                consecutive_failures += 1
                report.errors.append(
                    {
                        "item_id": target.source_item_id,
                        "code": exc.code,
                        "message": exc.message,
                    }
                )
            except Exception as exc:  # noqa: BLE001 - 单条失败不能中断整批
                report.failed += 1
                consecutive_failures += 1
                report.errors.append(
                    {
                        "item_id": target.source_item_id,
                        "code": "fetch_failed",
                        "message": str(exc),
                    }
                )
            else:
                report.fetched += 1
                consecutive_failures = 0
                if inserted:
                    report.inserted += 1
                else:
                    report.skipped += 1

            if consecutive_failures >= self.failure_threshold:
                report.stop_reason = "failure_threshold"
                break

            if index < len(selected) - 1:
                await self.sleep(self.rng.uniform(self.min_delay_seconds, self.max_delay_seconds))
        else:
            report.stop_reason = (
                "max_items" if len(tracking) > len(selected) else "completed"
            )

        report.finished_at = self.now()
        return report


class WatchlistService:
    """按配置编排单次跟踪运行；默认关闭，状态保存在进程内。"""

    def __init__(
        self,
        settings: WatchlistSettings | None = None,
        *,
        source: WatchTargetSource | None = None,
        fetcher: DetailFetcher | None = None,
        store: ObservationStore | None = None,
        runner_factory: Callable[[], WatchlistRunner] | None = None,
        writeback_factory: Callable[[], Any] | None = None,
        media_factory: Callable[[], Any] | None = None,
        media_reader_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.settings = settings or WatchlistSettings()
        self._source = source
        self._fetcher = fetcher
        self._store = store
        self._runner_factory = runner_factory
        self._writeback_factory = writeback_factory
        self._media_factory = media_factory
        self._media_reader_factory = media_reader_factory
        self._running = False
        self._last_run: dict[str, Any] | None = None

    @property
    def store(self) -> ObservationStore:
        if self._store is None:
            self._store = SqliteObservationStore()
        return self._store

    def runner_limits(self) -> dict[str, Any]:
        return {
            "max_items": self.settings.max_items,
            "min_delay_seconds": self.settings.min_delay_seconds,
            "max_delay_seconds": self.settings.max_delay_seconds,
            "max_runtime_seconds": self.settings.max_runtime_seconds,
            "failure_threshold": self.settings.failure_threshold,
        }

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.settings.enabled,
            "running": self._running,
            "last_run": self._last_run,
            "targets_file": self.settings.targets_file,
            "source": self.settings.source,
            "max_targets": self.settings.max_targets,
            "page_size": self.settings.page_size,
            "interval_minutes": self.settings.interval_minutes,
            "max_items": self.settings.max_items,
            "min_delay_seconds": self.settings.min_delay_seconds,
            "max_delay_seconds": self.settings.max_delay_seconds,
            "max_runtime_seconds": self.settings.max_runtime_seconds,
            "failure_threshold": self.settings.failure_threshold,
            "headless": self.settings.headless,
            "writeback_enabled": self.settings.writeback_enabled,
            "writeback_batch_size": self.settings.writeback_batch_size,
            "media_writeback_enabled": self.settings.media_writeback_enabled,
            "media_max_items": self.settings.media_max_items,
            "media_max_attempts": self.settings.media_max_attempts,
            "media_item_delay_seconds": self.settings.media_item_delay_seconds,
            "media_proxy_enabled": self.settings.media_proxy_enabled,
        }

    def observations(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.store.list_recent(limit=limit)

    async def media_asset(self, asset_id: int) -> dict[str, Any]:
        """按自研资产 ID 读取展示副本；默认关闭，关闭时不访问自研。"""
        from src.services.watchlist_media import MediaReadError

        if not self.settings.media_proxy_enabled:
            raise MediaReadError(
                "媒体展示未启用",
                status_code=503,
                code="media_proxy_disabled",
            )
        reader = (
            self._media_reader_factory()
            if self._media_reader_factory
            else self._build_media_reader()
        )
        return await reader.fetch(asset_id)

    async def load_targets(self) -> list[WatchTarget]:
        source = self._source or self._build_source()
        return await source.load()

    async def run_once(self) -> dict[str, Any]:
        if not self.settings.enabled:
            raise WatchlistDisabledError()
        if self._running:
            raise WatchlistBusyError()

        self._running = True
        try:
            runner = self._runner_factory() if self._runner_factory else self._build_runner()
            report = await runner.run_once()
            payload = report.to_dict()
            if self.settings.writeback_enabled:
                payload["writeback"] = await self._flush_writeback()
            if self.settings.media_writeback_enabled:
                payload["media"] = await self._flush_media()
            self._last_run = payload
            return payload
        finally:
            self._running = False

    async def _flush_writeback(self) -> dict[str, Any]:
        try:
            coordinator = (
                self._writeback_factory()
                if self._writeback_factory
                else self._build_writeback()
            )
            return await coordinator.flush()
        except Exception as exc:  # noqa: BLE001 - 回写失败不能改变采集结果
            return {
                "attempted": 0,
                "delivered": 0,
                "failed": 0,
                "spaces": 0,
                "errors": [
                    {
                        "space_id": None,
                        "code": "writeback_failed",
                        "message": type(exc).__name__,
                    }
                ],
            }

    async def _flush_media(self) -> dict[str, Any]:
        try:
            coordinator = (
                self._media_factory()
                if self._media_factory
                else self._build_media()
            )
            return await coordinator.flush()
        except Exception as exc:  # noqa: BLE001 - 媒体失败不能改变采集结果
            return {
                "enqueued": 0,
                "attempted": 0,
                "delivered": 0,
                "failed": 0,
                "errors": [
                    {
                        "space_id": None,
                        "product_id": None,
                        "observation_id": None,
                        "position": None,
                        "code": "media_writeback_failed",
                        "message": type(exc).__name__,
                    }
                ],
            }

    def _build_media_reader(self) -> Any:
        from src.services.watchlist_media import SelfBuiltMediaReader

        return SelfBuiltMediaReader(
            base_url=self.settings.backend_base_url,
            service_token=self.settings.service_token,
        )

    def _build_media(self) -> Any:
        from src.services.watchlist_media import SelfBuiltMediaWriter
        from src.services.watchlist_media_sync import (
            MediaDownloader,
            MediaWritebackCoordinator,
        )

        writer = SelfBuiltMediaWriter(
            base_url=self.settings.backend_base_url,
            service_token=self.settings.service_token,
        )
        return MediaWritebackCoordinator(
            self.store,
            writer,
            MediaDownloader(),
            max_items=self.settings.media_max_items,
            max_attempts=self.settings.media_max_attempts,
            delay_seconds=self.settings.media_item_delay_seconds,
        )

    def _build_writeback(self) -> Any:
        from src.services.watchlist_writeback import SelfBuiltObservationWriter
        from src.services.watchlist_writeback_sync import (
            ObservationWritebackCoordinator,
        )

        writer = SelfBuiltObservationWriter(
            base_url=self.settings.backend_base_url,
            service_token=self.settings.service_token,
            batch_size=self.settings.writeback_batch_size,
        )
        return ObservationWritebackCoordinator(
            self.store, writer, batch_size=self.settings.writeback_batch_size
        )

    def _build_runner(self) -> WatchlistRunner:
        source = self._source or self._build_source()
        fetcher = self._fetcher or self._default_fetcher()
        return WatchlistRunner(source, fetcher, self.store, **self.runner_limits())

    def _build_source(self) -> WatchTargetSource:
        if self.settings.source == "self_built":
            return SelfBuiltWatchTargetSource(
                base_url=self.settings.backend_base_url,
                service_token=self.settings.service_token,
                space_ids=self.settings.parse_space_ids(),
                page_size=self.settings.page_size,
                max_targets=self.settings.max_targets,
                connect_timeout_seconds=self.settings.connect_timeout_seconds,
                read_timeout_seconds=self.settings.read_timeout_seconds,
                total_timeout_seconds=self.settings.total_timeout_seconds,
            )
        return SqliteWatchTargetSource(self.settings.targets_file)

    def _default_fetcher(self) -> GoofishDetailFetcher:
        from src.infrastructure.config.settings import ScraperSettings

        scraper = ScraperSettings()
        return GoofishDetailFetcher(
            state_file=resolve_account_state_file(scraper.state_file),
            headless=self.settings.headless,
        )


class WatchlistScheduler:
    """按 interval_minutes 周期触发一次跟踪；默认不创建、不启动。"""

    def __init__(
        self,
        service: WatchlistService,
        *,
        interval_minutes: int,
        scheduler: Any | None = None,
    ) -> None:
        interval = int(interval_minutes)
        if interval < 1:
            raise ValueError("interval_minutes 必须为正整数")
        self.service = service
        self.interval_minutes = interval
        self.scheduler = (
            scheduler
            if scheduler is not None
            else AsyncIOScheduler(timezone="Asia/Shanghai")
        )

    def start(self) -> None:
        if not self.scheduler.running:
            self.scheduler.start()
        self.scheduler.add_job(
            self._run,
            "interval",
            minutes=self.interval_minutes,
            id="watchlist_run",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )

    async def _run(self) -> None:
        try:
            await self.service.run_once()
        except (WatchlistBusyError, WatchlistDisabledError):
            return

    def stop(self) -> None:
        if getattr(self.scheduler, "running", False):
            self.scheduler.shutdown(wait=False)


def maybe_start_watchlist_scheduler(
    service: WatchlistService,
    settings: WatchlistSettings,
    *,
    scheduler: Any | None = None,
) -> WatchlistScheduler | None:
    if not settings.enabled:
        return None
    instance = WatchlistScheduler(
        service,
        interval_minutes=settings.interval_minutes,
        scheduler=scheduler,
    )
    instance.start()
    return instance
