"""S3a：控制台把已下载的 watchlist 图片交接给自研 v2 媒体账本。

客户端只构造合同请求、发送服务端 Bearer 并校验响应；它不下载图片、
不自动重试、不跟随重定向，也不把令牌、本地路径或原始抓取数据写入错误消息。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlparse

import httpx

from src.services.watchlist_service import WatchlistError

SCHEMA_VERSION = "media-assets.v2"
MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_POSITION = 29
MAX_RESPONSE_BYTES = 64 * 1024
MAX_MEDIA_BYTES = 16 * 1024 * 1024
MIME_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
_HASH = re.compile(r"^[0-9a-f]{64}$")
_NUMERIC_ID = re.compile(r"^[0-9]{1,32}$")
_FAILURE_CODES = {
    401: "media_writeback_unauthorized",
    403: "media_writeback_unauthorized",
    404: "media_target_missing",
    409: "media_conflict",
    413: "media_too_large",
    422: "media_rejected",
}


class MediaWritebackError(WatchlistError):
    def __init__(
        self,
        message: str = "媒体交接失败",
        *,
        status_code: int = 502,
        code: str = "media_writeback_failed",
    ) -> None:
        super().__init__(status_code, code, message)


class MediaReadError(WatchlistError):
    def __init__(
        self,
        message: str = "媒体读取失败",
        *,
        status_code: int = 502,
        code: str = "media_read_failed",
    ) -> None:
        super().__init__(status_code, code, message)


def _positive_int(value: Any, label: str) -> int:
    if isinstance(value, bool):
        raise MediaWritebackError(f"{label} 必须是正整数")
    text = str(value or "").strip()
    if not _NUMERIC_ID.fullmatch(text) or int(text) <= 0:
        raise MediaWritebackError(f"{label} 必须是正整数")
    return int(text)


def _position(value: Any) -> int:
    if isinstance(value, bool):
        raise MediaWritebackError("position 必须是 0-29 的整数")
    text = str(value if value is not None else "").strip()
    if not _NUMERIC_ID.fullmatch(text) or not 0 <= int(text) <= MAX_POSITION:
        raise MediaWritebackError("position 必须是 0-29 的整数")
    return int(text)


def _normalize_source_url(value: Any) -> str:
    if not isinstance(value, str):
        raise MediaWritebackError("source_url 必须是受支持的图片地址")
    normalized = value.strip()
    if normalized.startswith("//"):
        normalized = "https:" + normalized
    elif normalized.startswith("http://"):
        normalized = "https://" + normalized[len("http://") :]
    try:
        parsed = urlparse(normalized)
        host = (parsed.hostname or "").lower()
    except ValueError:
        raise MediaWritebackError("source_url 必须是受支持的图片地址") from None
    if (
        parsed.scheme != "https"
        or not host.endswith(".alicdn.com")
        or host == "alicdn.com"
        or parsed.username
        or parsed.password
        or parsed.port not in (None, 443)
        or parsed.fragment
    ):
        raise MediaWritebackError("source_url 必须是受支持的图片地址")
    return normalized


def _mime_type(value: Any) -> str:
    if not isinstance(value, str) or value not in MIME_TYPES:
        raise MediaWritebackError("mime_type 不受支持")
    return value


def _signature_matches(data: bytes, mime: str) -> bool:
    return (
        (mime == "image/jpeg" and data.startswith(b"\xff\xd8\xff"))
        or (mime == "image/png" and data.startswith(b"\x89PNG\r\n\x1a\n"))
        or (mime == "image/gif" and data.startswith((b"GIF87a", b"GIF89a")))
        or (
            mime == "image/webp"
            and data.startswith(b"RIFF")
            and data[8:12] == b"WEBP"
        )
    )


def build_media_request(
    *,
    product_id: Any,
    observation_id: Any,
    position: Any,
    source_url: Any,
    data: Any,
    mime_type: Any,
) -> dict[str, Any]:
    """把本地图片映射为 media-assets.v2 请求（allowlist）。"""
    product = _positive_int(product_id, "product_id")
    observation = _positive_int(observation_id, "observation_id")
    slot = _position(position)
    url = _normalize_source_url(source_url)
    if type(data) is not bytes or not data:
        raise MediaWritebackError("图片字节不能为空")
    if len(data) > MAX_IMAGE_BYTES:
        raise MediaWritebackError("图片大小超出限制")
    mime = _mime_type(mime_type)
    if not _signature_matches(data, mime):
        raise MediaWritebackError("图片签名与 mime_type 不一致")
    return {
        "schema_version": SCHEMA_VERSION,
        "product_id": product,
        "observation_id": observation,
        "position": slot,
        "source_url": url,
        "mime_type": mime,
        "source_hash": hashlib.sha256(data).hexdigest(),
        "data_base64": base64.b64encode(data).decode("ascii"),
    }


class SelfBuiltMediaWriter:
    """自研 `media-assets.v2` 的服务端客户端。"""

    def __init__(
        self,
        *,
        base_url: str,
        service_token: str | None,
        connect_timeout_seconds: float = 3.0,
        read_timeout_seconds: float = 20.0,
        total_timeout_seconds: float = 30.0,
        transport: Any | None = None,
    ) -> None:
        self.base_url = str(base_url or "").strip().rstrip("/")
        self._service_token = str(service_token or "").strip()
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
            raise MediaWritebackError("自研媒体交接地址无效", status_code=503)
        if not self._service_token:
            raise MediaWritebackError("自研媒体交接令牌未配置", status_code=503)
        if min(
            self.connect_timeout_seconds,
            self.read_timeout_seconds,
            self.total_timeout_seconds,
        ) <= 0:
            raise MediaWritebackError("媒体交接超时配置无效", status_code=503)

    async def write(
        self,
        space_id: str | int,
        *,
        product_id: Any,
        observation_id: Any,
        position: Any,
        source_url: Any,
        data: Any,
        mime_type: Any,
    ) -> dict[str, Any]:
        self._validate_configuration()
        space = _positive_int(space_id, "space_id")
        body = build_media_request(
            product_id=product_id,
            observation_id=observation_id,
            position=position,
            source_url=source_url,
            data=data,
            mime_type=mime_type,
        )
        url = f"{self.base_url}/api/v2/spaces/{space}/media-assets"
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
            raise MediaWritebackError("媒体交接请求超时") from exc
        except httpx.HTTPError as exc:
            raise MediaWritebackError(
                f"媒体交接请求失败: {type(exc).__name__}"
            ) from exc

        if response.status_code != 200:
            raise MediaWritebackError(
                f"媒体交接返回 HTTP {response.status_code}",
                code=_FAILURE_CODES.get(
                    response.status_code, "media_writeback_failed"
                ),
            )
        if len(response.content) > MAX_RESPONSE_BYTES:
            raise MediaWritebackError("媒体交接响应过大")
        try:
            payload = response.json()
        except ValueError as exc:
            raise MediaWritebackError("媒体交接响应不是 JSON") from exc
        return self._validate_response(payload, space, body)

    def _validate_response(
        self, payload: Any, space_id: int, sent: Mapping[str, Any]
    ) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise MediaWritebackError("媒体交接响应结构无效")
        asset_id = payload.get("asset_id")
        content_hash = payload.get("content_hash")
        size_bytes = payload.get("size_bytes")
        if (
            payload.get("schema_version") != SCHEMA_VERSION
            or payload.get("space_id") != space_id
            or payload.get("product_id") != sent["product_id"]
            or payload.get("observation_id") != sent["observation_id"]
            or payload.get("position") != sent["position"]
            or isinstance(asset_id, bool)
            or not isinstance(asset_id, int)
            or asset_id <= 0
            or not isinstance(content_hash, str)
            or not _HASH.fullmatch(content_hash)
            or payload.get("mime_type") != "image/webp"
            or isinstance(size_bytes, bool)
            or not isinstance(size_bytes, int)
            or size_bytes <= 0
            or not isinstance(payload.get("deduplicated"), bool)
        ):
            raise MediaWritebackError("媒体交接响应与请求不一致")
        return {
            "space_id": space_id,
            "product_id": sent["product_id"],
            "observation_id": sent["observation_id"],
            "position": sent["position"],
            "asset_id": asset_id,
            "content_hash": content_hash,
            "mime_type": "image/webp",
            "size_bytes": size_bytes,
            "deduplicated": payload["deduplicated"],
        }


class SelfBuiltMediaReader:
    """自研 `GET /api/v1/media/{asset_id}` 的服务端只读客户端。

    只按正整数 `asset_id` 读取，不接受任意 URL；令牌只出现在服务端请求头。
    """

    def __init__(
        self,
        *,
        base_url: str,
        service_token: str | None,
        connect_timeout_seconds: float = 3.0,
        read_timeout_seconds: float = 10.0,
        total_timeout_seconds: float = 15.0,
        max_bytes: int = MAX_MEDIA_BYTES,
        transport: Any | None = None,
    ) -> None:
        self.base_url = str(base_url or "").strip().rstrip("/")
        self._service_token = str(service_token or "").strip()
        self.connect_timeout_seconds = float(connect_timeout_seconds)
        self.read_timeout_seconds = float(read_timeout_seconds)
        self.total_timeout_seconds = float(total_timeout_seconds)
        self.max_bytes = max(1, int(max_bytes))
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
            raise MediaReadError("自研媒体读取地址无效", status_code=503)
        if not self._service_token:
            raise MediaReadError("自研媒体读取令牌未配置", status_code=503)
        if min(
            self.connect_timeout_seconds,
            self.read_timeout_seconds,
            self.total_timeout_seconds,
        ) <= 0:
            raise MediaReadError("媒体读取超时配置无效", status_code=503)

    async def fetch(self, asset_id: Any) -> dict[str, Any]:
        if isinstance(asset_id, bool) or not isinstance(asset_id, int) or asset_id <= 0:
            raise MediaReadError("资产 ID 必须是正整数", status_code=422, code="invalid_media_id")
        self._validate_configuration()
        url = f"{self.base_url}/api/v1/media/{asset_id}"
        try:
            async with asyncio.timeout(self.total_timeout_seconds):
                async with httpx.AsyncClient(
                    headers={
                        "Authorization": f"Bearer {self._service_token}",
                        "Accept": "image/*",
                    },
                    timeout=httpx.Timeout(
                        self.read_timeout_seconds,
                        connect=self.connect_timeout_seconds,
                    ),
                    follow_redirects=False,
                    transport=self._transport,
                ) as client:
                    async with client.stream("GET", url) as response:
                        if response.status_code in {401, 403}:
                            raise MediaReadError(
                                "自研媒体鉴权失败",
                                code="media_read_unauthorized",
                            )
                        if response.status_code == 404:
                            raise MediaReadError(
                                "媒体资产不存在",
                                status_code=404,
                                code="media_asset_missing",
                            )
                        if response.status_code != 200:
                            raise MediaReadError(
                                f"媒体读取返回 HTTP {response.status_code}"
                            )
                        content_type = (
                            response.headers.get("content-type") or ""
                        ).split(";")[0].strip().lower()
                        if content_type not in MIME_TYPES:
                            raise MediaReadError("媒体类型不受支持")
                        declared = response.headers.get("content-length")
                        if declared is not None:
                            try:
                                if int(declared) > self.max_bytes:
                                    raise MediaReadError("媒体超过大小限制")
                            except ValueError:
                                pass
                        chunks: list[bytes] = []
                        total = 0
                        async for chunk in response.aiter_bytes():
                            total += len(chunk)
                            if total > self.max_bytes:
                                raise MediaReadError("媒体超过大小限制")
                            chunks.append(chunk)
                        data = b"".join(chunks)
                        etag_header = response.headers.get("etag")
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise MediaReadError("媒体读取请求超时") from exc
        except httpx.HTTPError as exc:
            raise MediaReadError(
                f"媒体读取请求失败: {type(exc).__name__}"
            ) from exc

        if not _signature_matches(data, content_type):
            raise MediaReadError("媒体签名与类型不一致")
        etag = str(etag_header or "").strip().strip('"')
        if not _HASH.fullmatch(etag):
            raise MediaReadError("媒体 ETag 无效")
        if hashlib.sha256(data).hexdigest() != etag:
            raise MediaReadError("媒体内容哈希不一致")
        return {
            "data": data,
            "mime_type": content_type,
            "etag": f'"{etag}"',
            "content_hash": etag,
        }