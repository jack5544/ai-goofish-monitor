from __future__ import annotations

import base64
import hashlib
import json

import httpx
import pytest

from src.services.watchlist_media import (
    MediaWritebackError,
    SelfBuiltMediaWriter,
    build_media_request,
)

TOKEN = "service-token-very-secret"
SCHEMA = "media-assets.v2"
TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
TINY_PNG_HASH = hashlib.sha256(TINY_PNG).hexdigest()
MEDIA_HASH = "cd34ef56ab78cd90ef12ab34cd56ef78ab90cd12ef34ab56cd78ef90ab12ab34"


def response_body(**overrides):
    payload = {
        "schema_version": SCHEMA,
        "space_id": 1,
        "product_id": 10,
        "observation_id": 99,
        "position": 0,
        "asset_id": 7,
        "content_hash": MEDIA_HASH,
        "mime_type": "image/webp",
        "size_bytes": 123,
        "deduplicated": False,
    }
    payload.update(overrides)
    return payload


class FakeTransport(httpx.MockTransport):
    def __init__(self, status_code=200, body=None, error=None):
        self.calls = []
        self.status_code = status_code
        self.body = response_body() if body is None else body
        self.error = error

        def handle(request):
            self.calls.append(request)
            if self.error:
                raise self.error
            if isinstance(self.body, bytes):
                return httpx.Response(self.status_code, content=self.body)
            return httpx.Response(self.status_code, json=self.body)

        super().__init__(handle)


def make_writer(transport):
    return SelfBuiltMediaWriter(
        base_url="http://127.0.0.1:8011",
        service_token=TOKEN,
        transport=transport,
    )


async def write(writer, **overrides):
    payload = {
        "product_id": 10,
        "observation_id": 99,
        "position": 0,
        "source_url": "https://img.alicdn.com/imgextra/i1/example.png",
        "data": TINY_PNG,
        "mime_type": "image/png",
    }
    payload.update(overrides)
    return await writer.write(1, **payload)


@pytest.mark.asyncio
async def test_write_sends_contract_request_with_original_hash():
    transport = FakeTransport()
    result = await write(make_writer(transport))

    request = transport.calls[0]
    assert str(request.url) == "http://127.0.0.1:8011/api/v2/spaces/1/media-assets"
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    body = json.loads(request.content)
    assert body == {
        "schema_version": SCHEMA,
        "product_id": 10,
        "observation_id": 99,
        "position": 0,
        "source_url": "https://img.alicdn.com/imgextra/i1/example.png",
        "mime_type": "image/png",
        "source_hash": TINY_PNG_HASH,
        "data_base64": base64.b64encode(TINY_PNG).decode("ascii"),
    }
    assert result == {
        "space_id": 1,
        "product_id": 10,
        "observation_id": 99,
        "position": 0,
        "asset_id": 7,
        "content_hash": MEDIA_HASH,
        "mime_type": "image/webp",
        "size_bytes": 123,
        "deduplicated": False,
    }


@pytest.mark.asyncio
async def test_write_normalizes_protocol_relative_source_url():
    transport = FakeTransport()
    await write(make_writer(transport), source_url="//img.alicdn.com/a.png")

    assert json.loads(transport.calls[0].content)["source_url"] == (
        "https://img.alicdn.com/a.png"
    )


@pytest.mark.asyncio
async def test_write_returns_deduplicated_flag():
    transport = FakeTransport(body=response_body(deduplicated=True))
    result = await write(make_writer(transport))

    assert result["deduplicated"] is True


@pytest.mark.asyncio
async def test_write_without_token_fails_before_request():
    transport = FakeTransport()
    writer = SelfBuiltMediaWriter(
        base_url="http://127.0.0.1:8011", service_token="", transport=transport
    )

    with pytest.raises(MediaWritebackError) as raised:
        await write(writer)

    assert raised.value.status_code == 503
    assert transport.calls == []


@pytest.mark.asyncio
async def test_write_with_invalid_base_url_fails_before_request():
    transport = FakeTransport()
    writer = SelfBuiltMediaWriter(
        base_url="ftp://127.0.0.1", service_token=TOKEN, transport=transport
    )

    with pytest.raises(MediaWritebackError) as raised:
        await write(writer)

    assert raised.value.status_code == 503
    assert transport.calls == []


@pytest.mark.parametrize(
    "overrides",
    [
        {"data": b""},
        {"data": "not bytes"},
        {"mime_type": "image/svg+xml"},
        {"mime_type": "image/jpeg"},
        {"position": -1},
        {"position": 30},
        {"source_url": "https://example.com/a.png"},
        {"source_url": "https://user:pass@img.alicdn.com/a.png"},
        {"source_url": "https://img.alicdn.com:8443/a.png"},
        {"product_id": 0},
        {"observation_id": 0},
    ],
)
@pytest.mark.asyncio
async def test_write_rejects_invalid_input_before_request(overrides):
    transport = FakeTransport()
    with pytest.raises(MediaWritebackError):
        await write(make_writer(transport), **overrides)
    assert transport.calls == []


@pytest.mark.asyncio
async def test_write_rejects_image_over_local_limit(monkeypatch):
    import src.services.watchlist_media as module

    monkeypatch.setattr(module, "MAX_IMAGE_BYTES", 10)
    transport = FakeTransport()
    with pytest.raises(MediaWritebackError):
        await write(make_writer(transport))
    assert transport.calls == []


@pytest.mark.parametrize(
    "status_code,code",
    [
        (401, "media_writeback_unauthorized"),
        (403, "media_writeback_unauthorized"),
        (404, "media_target_missing"),
        (409, "media_conflict"),
        (413, "media_too_large"),
        (422, "media_rejected"),
        (502, "media_writeback_failed"),
        (503, "media_writeback_failed"),
    ],
)
@pytest.mark.asyncio
async def test_write_maps_http_failures_without_leaking_token(status_code, code):
    transport = FakeTransport(status_code=status_code, body={})
    with pytest.raises(MediaWritebackError) as raised:
        await write(make_writer(transport))

    assert raised.value.code == code
    assert TOKEN not in str(raised.value)
    assert len(transport.calls) == 1


@pytest.mark.asyncio
async def test_write_does_not_follow_redirects():
    transport = FakeTransport(status_code=302, body={})
    with pytest.raises(MediaWritebackError):
        await write(make_writer(transport))
    assert len(transport.calls) == 1


@pytest.mark.asyncio
async def test_write_maps_transport_timeout():
    transport = FakeTransport(error=httpx.ReadTimeout("slow"))
    with pytest.raises(MediaWritebackError) as raised:
        await write(make_writer(transport))
    assert "超时" in str(raised.value)


@pytest.mark.parametrize(
    "body",
    [
        {},
        response_body(schema_version="media-assets.v1"),
        response_body(space_id=2),
        response_body(product_id=11),
        response_body(observation_id=100),
        response_body(position=1),
        response_body(asset_id=0),
        response_body(content_hash="not-a-hash"),
        response_body(mime_type="image/png"),
        response_body(size_bytes=0),
        response_body(deduplicated="yes"),
    ],
)
@pytest.mark.asyncio
async def test_write_rejects_invalid_response(body):
    transport = FakeTransport(body=body)
    with pytest.raises(MediaWritebackError):
        await write(make_writer(transport))


@pytest.mark.asyncio
async def test_write_rejects_non_json_response():
    transport = FakeTransport(body=b"not json")
    with pytest.raises(MediaWritebackError):
        await write(make_writer(transport))


@pytest.mark.asyncio
async def test_build_media_request_is_pure_and_allowlisted():
    request = build_media_request(
        product_id=10,
        observation_id=99,
        position=2,
        source_url="https://img.alicdn.com/a.png",
        data=TINY_PNG,
        mime_type="image/png",
    )

    assert request["source_hash"] == TINY_PNG_HASH
    assert request["data_base64"] == base64.b64encode(TINY_PNG).decode("ascii")
    assert request["position"] == 2
    assert "token" not in json.dumps(request).lower()

@pytest.mark.asyncio
async def test_write_maps_connection_failure():
    transport = FakeTransport(error=httpx.ConnectError("offline"))
    with pytest.raises(MediaWritebackError) as raised:
        await write(make_writer(transport))

    assert raised.value.code == "media_writeback_failed"
    assert TOKEN not in str(raised.value)
