"""S3b2：控制台按 asset_id 读取自研媒体（只读代理的客户端层）。"""
from __future__ import annotations

import asyncio
import hashlib

import httpx
import pytest

from src.services.watchlist_media import (
    MediaReadError,
    SelfBuiltMediaReader,
)
from src.services.watchlist_service import WatchlistService

TOKEN = "reader-token-very-secret"
WEBP = b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"0" * 20
WEBP_HASH = hashlib.sha256(WEBP).hexdigest()


class FakeTransport(httpx.MockTransport):
    def __init__(self, status_code=200, content=WEBP, headers=None, error=None):
        self.calls = []
        self.status_code = status_code
        self.content = content
        self.error = error
        self.headers = (
            {"content-type": "image/webp", "etag": f'"{WEBP_HASH}"'}
            if headers is None
            else headers
        )

        def handle(request):
            self.calls.append(request)
            if self.error:
                raise self.error
            return httpx.Response(
                self.status_code, content=self.content, headers=self.headers
            )

        super().__init__(handle)


def make_reader(transport, **overrides):
    return SelfBuiltMediaReader(
        base_url="http://127.0.0.1:8011",
        service_token=TOKEN,
        transport=transport,
        **overrides,
    )


@pytest.mark.asyncio
async def test_fetch_reads_authenticated_asset():
    transport = FakeTransport()
    result = await make_reader(transport).fetch(7)

    request = transport.calls[0]
    assert request.method == "GET"
    assert str(request.url) == "http://127.0.0.1:8011/api/v1/media/7"
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert result == {
        "data": WEBP,
        "mime_type": "image/webp",
        "etag": f'"{WEBP_HASH}"',
        "content_hash": WEBP_HASH,
    }


@pytest.mark.asyncio
async def test_fetch_accepts_unquoted_etag():
    transport = FakeTransport(
        headers={"content-type": "image/webp", "etag": WEBP_HASH}
    )
    result = await make_reader(transport).fetch(7)

    assert result["etag"] == f'"{WEBP_HASH}"'


@pytest.mark.asyncio
@pytest.mark.parametrize("asset_id", [0, -1, True, "7", None])
async def test_fetch_rejects_invalid_asset_id_before_request(asset_id):
    transport = FakeTransport()

    with pytest.raises(MediaReadError) as raised:
        await make_reader(transport).fetch(asset_id)

    assert raised.value.status_code == 422
    assert raised.value.code == "invalid_media_id"
    assert transport.calls == []


@pytest.mark.asyncio
async def test_fetch_without_token_fails_before_request():
    transport = FakeTransport()
    reader = SelfBuiltMediaReader(
        base_url="http://127.0.0.1:8011", service_token="", transport=transport
    )

    with pytest.raises(MediaReadError) as raised:
        await reader.fetch(7)

    assert raised.value.status_code == 503
    assert transport.calls == []


@pytest.mark.asyncio
async def test_fetch_with_invalid_base_url_fails_before_request():
    transport = FakeTransport()
    reader = SelfBuiltMediaReader(
        base_url="ftp://127.0.0.1", service_token=TOKEN, transport=transport
    )

    with pytest.raises(MediaReadError) as raised:
        await reader.fetch(7)

    assert raised.value.status_code == 503
    assert transport.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [401, 403])
async def test_fetch_maps_upstream_auth_failure(status_code):
    transport = FakeTransport(status_code=status_code, content=b"")

    with pytest.raises(MediaReadError) as raised:
        await make_reader(transport).fetch(7)

    assert raised.value.status_code == 502
    assert raised.value.code == "media_read_unauthorized"
    assert TOKEN not in str(raised.value)


@pytest.mark.asyncio
async def test_fetch_maps_missing_asset():
    transport = FakeTransport(status_code=404, content=b"")

    with pytest.raises(MediaReadError) as raised:
        await make_reader(transport).fetch(7)

    assert raised.value.status_code == 404
    assert raised.value.code == "media_asset_missing"


@pytest.mark.asyncio
async def test_fetch_maps_upstream_server_error():
    transport = FakeTransport(status_code=500, content=b"")

    with pytest.raises(MediaReadError) as raised:
        await make_reader(transport).fetch(7)

    assert raised.value.status_code == 502
    assert raised.value.code == "media_read_failed"


@pytest.mark.asyncio
async def test_fetch_does_not_follow_redirects():
    transport = FakeTransport(status_code=302, content=b"")

    with pytest.raises(MediaReadError):
        await make_reader(transport).fetch(7)
    assert len(transport.calls) == 1


@pytest.mark.asyncio
async def test_fetch_maps_timeout():
    transport = FakeTransport(error=httpx.ReadTimeout("slow"))

    with pytest.raises(MediaReadError) as raised:
        await make_reader(transport).fetch(7)

    assert raised.value.code == "media_read_failed"
    assert TOKEN not in str(raised.value)


@pytest.mark.asyncio
async def test_fetch_maps_connection_failure():
    transport = FakeTransport(error=httpx.ConnectError("offline"))

    with pytest.raises(MediaReadError) as raised:
        await make_reader(transport).fetch(7)

    assert raised.value.code == "media_read_failed"


@pytest.mark.asyncio
async def test_fetch_rejects_body_over_limit():
    transport = FakeTransport()

    with pytest.raises(MediaReadError) as raised:
        await make_reader(transport, max_bytes=10).fetch(7)

    assert raised.value.code == "media_read_failed"


@pytest.mark.asyncio
async def test_fetch_rejects_declared_content_length_over_limit():
    transport = FakeTransport(
        headers={
            "content-type": "image/webp",
            "etag": f'"{WEBP_HASH}"',
            "content-length": str(len(WEBP)),
        }
    )

    with pytest.raises(MediaReadError) as raised:
        await make_reader(transport, max_bytes=10).fetch(7)

    assert raised.value.code == "media_read_failed"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "headers",
    [
        {"content-type": "text/html", "etag": f'"{WEBP_HASH}"'},
        {"content-type": "application/octet-stream", "etag": f'"{WEBP_HASH}"'},
    ],
)
async def test_fetch_rejects_unsupported_content_type(headers):
    transport = FakeTransport(headers=headers)

    with pytest.raises(MediaReadError) as raised:
        await make_reader(transport).fetch(7)

    assert raised.value.code == "media_read_failed"


@pytest.mark.asyncio
async def test_fetch_rejects_signature_mismatch():
    transport = FakeTransport(
        content=b"<html>not an image</html>",
        headers={"content-type": "image/webp", "etag": f'"{WEBP_HASH}"'},
    )

    with pytest.raises(MediaReadError) as raised:
        await make_reader(transport).fetch(7)

    assert raised.value.code == "media_read_failed"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "etag",
    [
        None,
        "",
        '"not-a-hash"',
        '"' + "a" * 64 + '"',
    ],
)
async def test_fetch_rejects_missing_or_inconsistent_etag(etag):
    headers = {"content-type": "image/webp"}
    if etag is not None:
        headers["etag"] = etag
    transport = FakeTransport(headers=headers)

    with pytest.raises(MediaReadError) as raised:
        await make_reader(transport).fetch(7)

    assert raised.value.code == "media_read_failed"


# ---- 服务门控 -----------------------------------------------------------


class FakeReader:
    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.calls = []

    async def fetch(self, asset_id):
        self.calls.append(asset_id)
        if self.error:
            raise self.error
        return self.result


class FakeStore:
    def list_recent(self, limit=50):
        return []


def make_service(*, proxy_enabled, reader=None):
    from src.infrastructure.config.settings import WatchlistSettings

    return WatchlistService(
        WatchlistSettings(
            _env_file=None, media_proxy_enabled=proxy_enabled
        ),
        store=FakeStore(),
        media_reader_factory=(lambda: reader) if reader is not None else None,
    )


def test_media_asset_is_disabled_by_default_and_skips_reader():
    reader = FakeReader(result={"data": WEBP})
    service = make_service(proxy_enabled=False, reader=reader)

    with pytest.raises(MediaReadError) as raised:
        asyncio.run(service.media_asset(7))

    assert raised.value.status_code == 503
    assert raised.value.code == "media_proxy_disabled"
    assert reader.calls == []


def test_media_asset_delegates_when_enabled():
    result = {"data": WEBP, "mime_type": "image/webp", "etag": f'"{WEBP_HASH}"'}
    reader = FakeReader(result=result)
    service = make_service(proxy_enabled=True, reader=reader)

    assert asyncio.run(service.media_asset(7)) == result
    assert reader.calls == [7]


def test_status_exposes_media_proxy_flag():
    service = make_service(proxy_enabled=True)

    assert service.status()["media_proxy_enabled"] is True