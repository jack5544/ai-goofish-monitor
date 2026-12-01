"""S3b1：自动下载已回写观测的图片并交接给自研 `media-assets.v2`。

默认不实例化（`WATCHLIST_MEDIA_WRITEBACK_ENABLED=false`）。开启后每次采集运行
结束只处理已回写成功且拿到自研 observation_id 的图片；下载仅允许 https
`.alicdn.com`、不跟随重定向、单图不超过 15 MiB。单张图片失败只记录在该行，
不改变采集/跟踪结果；鉴权或服务不可用等系统级故障会中止本轮且不消耗重试次数。
"""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

import httpx

from src.services.watchlist_media import (
    MAX_IMAGE_BYTES,
    MediaWritebackError,
    _normalize_source_url,
)
from src.services.watchlist_service import WatchlistError

_SYSTEMIC_STATUS = {401, 403, 503}
_SYSTEMIC_CODES = {"media_writeback_unauthorized", "media_download_throttled"}
_THROTTLE_STATUS = {420, 429}


class MediaDownloadError(WatchlistError):
    def __init__(
        self,
        message: str = "图片下载失败",
        *,
        status_code: int = 502,
        code: str = "media_download_failed",
    ) -> None:
        super().__init__(status_code, code, message)


def _sniff_mime(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return None


class MediaDownloader:
    """受控图片下载器：仅 https `.alicdn.com`，无重定向，限大小与超时。"""

    def __init__(
        self,
        *,
        connect_timeout_seconds: float = 5.0,
        read_timeout_seconds: float = 20.0,
        total_timeout_seconds: float = 30.0,
        max_image_bytes: int = MAX_IMAGE_BYTES,
        transport: Any | None = None,
    ) -> None:
        self.connect_timeout_seconds = float(connect_timeout_seconds)
        self.read_timeout_seconds = float(read_timeout_seconds)
        self.total_timeout_seconds = float(total_timeout_seconds)
        self.max_image_bytes = max(1, int(max_image_bytes))
        self._transport = transport

    async def download(self, source_url: Any) -> tuple[bytes, str]:
        try:
            url = _normalize_source_url(source_url)
        except MediaWritebackError:
            raise MediaDownloadError(
                "图片地址不受支持", code="media_url_rejected"
            ) from None
        try:
            async with asyncio.timeout(self.total_timeout_seconds):
                async with httpx.AsyncClient(
                    headers={"Accept": "image/*"},
                    timeout=httpx.Timeout(
                        self.read_timeout_seconds,
                        connect=self.connect_timeout_seconds,
                    ),
                    follow_redirects=False,
                    transport=self._transport,
                ) as client:
                    async with client.stream("GET", url) as response:
                        if response.status_code in _THROTTLE_STATUS:
                            raise MediaDownloadError(
                                f"图片下载被限流 HTTP {response.status_code}",
                                code="media_download_throttled",
                            )
                        if response.status_code != 200:
                            raise MediaDownloadError(
                                f"图片下载返回 HTTP {response.status_code}",
                                code="media_download_http",
                            )
                        declared = response.headers.get("content-length")
                        if declared is not None:
                            try:
                                if int(declared) > self.max_image_bytes:
                                    raise MediaDownloadError(
                                        "图片超过大小限制",
                                        code="media_download_too_large",
                                    )
                            except ValueError:
                                pass
                        chunks: list[bytes] = []
                        total = 0
                        async for chunk in response.aiter_bytes():
                            total += len(chunk)
                            if total > self.max_image_bytes:
                                raise MediaDownloadError(
                                    "图片超过大小限制",
                                    code="media_download_too_large",
                                )
                            chunks.append(chunk)
                        data = b"".join(chunks)
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise MediaDownloadError(
                "图片下载请求超时", code="media_download_timeout"
            ) from exc
        except httpx.HTTPError as exc:
            raise MediaDownloadError(
                f"图片下载请求失败: {type(exc).__name__}"
            ) from exc

        mime = _sniff_mime(data)
        if mime is None:
            raise MediaDownloadError("图片格式不受支持", code="media_download_rejected")
        return data, mime


class MediaWritebackCoordinator:
    """按本地媒体队列逐张下载并交接；失败隔离在单张图片。"""

    def __init__(
        self,
        store: Any,
        writer: Any,
        downloader: Any,
        *,
        enqueue_limit: int = 50,
        max_items: int = 12,
        max_attempts: int = 3,
        delay_seconds: float = 10.0,
        sleep: Any | None = None,
    ) -> None:
        self.store = store
        self.writer = writer
        self.downloader = downloader
        self.enqueue_limit = max(1, min(int(enqueue_limit), 500))
        self.max_items = max(1, min(int(max_items), 200))
        self.max_attempts = max(1, int(max_attempts))
        self.delay_seconds = min(max(float(delay_seconds), 0.0), 60.0)
        self._sleep = sleep or asyncio.sleep

    async def flush(self) -> dict[str, Any]:
        enqueued = self.store.enqueue_media_ready(limit=self.enqueue_limit)
        rows = self.store.list_pending_media(limit=self.max_items)
        summary: dict[str, Any] = {
            "enqueued": enqueued,
            "attempted": 0,
            "delivered": 0,
            "failed": 0,
            "errors": [],
        }
        for index, row in enumerate(rows):
            if index and self.delay_seconds > 0:
                await self._sleep(self.delay_seconds)
            context = {
                "space_id": str(row["space_id"]),
                "product_id": row["product_id"],
                "observation_id": row["observation_id"],
                "position": row["position"],
            }
            try:
                data, mime = await self.downloader.download(row["source_url"])
            except MediaDownloadError as exc:
                if exc.code in _SYSTEMIC_CODES:
                    self.store.defer_media(row["id"], exc.code)
                    summary["errors"].append(
                        {**context, "code": exc.code, "message": exc.message}
                    )
                    break
                self._fail(row["id"], exc.code, context, exc.message, summary)
                continue
            except Exception as exc:  # noqa: BLE001 - 单图失败不能中断队列
                self._fail(
                    row["id"],
                    "media_download_failed",
                    context,
                    type(exc).__name__,
                    summary,
                )
                continue

            try:
                result = await self.writer.write(
                    row["space_id"],
                    product_id=int(row["product_id"]),
                    observation_id=int(row["observation_id"]),
                    position=int(row["position"]),
                    source_url=row["source_url"],
                    data=data,
                    mime_type=mime,
                )
            except MediaWritebackError as exc:
                if exc.status_code in _SYSTEMIC_STATUS or exc.code in _SYSTEMIC_CODES:
                    self.store.defer_media(row["id"], exc.code)
                    summary["errors"].append(
                        {**context, "code": exc.code, "message": exc.message}
                    )
                    break
                self._fail(row["id"], exc.code, context, exc.message, summary)
                continue
            except Exception as exc:  # noqa: BLE001 - 单图失败不能中断队列
                self._fail(
                    row["id"],
                    "media_writeback_failed",
                    context,
                    type(exc).__name__,
                    summary,
                )
                continue

            try:
                asset_id = result["asset_id"]
                content_hash = result["content_hash"]
                self.store.mark_media_delivered(
                    row["id"], asset_id=asset_id, content_hash=content_hash
                )
            except (KeyError, TypeError, ValueError):
                self._fail(
                    row["id"],
                    "media_writeback_failed",
                    context,
                    "invalid_response",
                    summary,
                )
                continue
            summary["attempted"] += 1
            summary["delivered"] += 1
        return summary

    def _fail(
        self,
        media_id: int,
        code: str,
        context: Mapping[str, Any],
        message: str,
        summary: dict[str, Any],
    ) -> None:
        self.store.mark_media_failed(
            media_id, code, max_attempts=self.max_attempts
        )
        summary["attempted"] += 1
        summary["failed"] += 1
        summary["errors"].append({**context, "code": code, "message": message})