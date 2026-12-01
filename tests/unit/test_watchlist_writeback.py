from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path

import httpx
import pytest

from src.services.watchlist_writeback import (
    ObservationWritebackError,
    SelfBuiltObservationWriter,
    build_observation,
)

TOKEN = "service-token-very-secret"
FACT_HASH = "ab12cd34ef56ab78cd90ef12ab34cd56ef78ab90cd12ef34ab56cd78ef90ab12"
SCHEMA = "observations.v2"
GOLDEN_SHA256 = "904ffbd928c476094e19b5436ff78b853193d3a53c4f86846ef6436735d2a968"
GOLDEN_PATH = Path(__file__).parents[1] / "fixtures" / "observations_v2_golden.json"


def row(**overrides):
    payload = {
        "run_id": "run-1",
        "space_id": "1",
        "product_id": "10",
        "item_id": "1001",
        "observed_at": "2026-11-09T10:00:00+08:00",
        "fetched_at": "2026-11-09T10:00:05+08:00",
        "source_status": "active",
        "title": "Sony A7M4",
        "price_raw": "¥10000",
        "price_amount": 10000.0,
        "link": "https://www.goofish.com/item?id=1001",
        "image_urls": ["https://img.example/1.jpg"],
        "seller": {"seller_id": "seller-1"},
        "description": "body only",
        "want_count": 3,
        "browse_count": 100,
        "publish_time": None,
        "fact_hash": FACT_HASH,
        "raw_json": json.dumps({"secret": "raw payload must not leave"}),
        "delivery_state": "pending",
    }
    payload.update(overrides)
    return payload


def response_body(rows, created=None, space_id=1, schema=SCHEMA):
    created = created if created is not None else [True] * len(rows)
    results = [
        {
            "index": index,
            "product_id": int(item["product_id"]),
            "observation_id": 100 + index,
            "created": flag,
        }
        for index, (item, flag) in enumerate(zip(rows, created))
    ]
    accepted = len(results)
    created_count = sum(1 for result in results if result["created"])
    return {
        "schema_version": schema,
        "space_id": space_id,
        "accepted": accepted,
        "created": created_count,
        "replayed": accepted - created_count,
        "results": results,
    }


class Backend:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def transport(self):
        return httpx.MockTransport(self.handle)

    def handle(self, request):
        self.requests.append(request)
        if not self.responses:
            return httpx.Response(500, json={"detail": "unexpected"})
        status, body = self.responses.pop(0)
        if isinstance(body, (dict, list)):
            return httpx.Response(status, json=body)
        return httpx.Response(status, content=body)


class SlowTransport(httpx.AsyncBaseTransport):
    def __init__(self, delay):
        self.delay = delay

    async def handle_async_request(self, request):
        await asyncio.sleep(self.delay)
        return httpx.Response(200, json=response_body([row()]))


def make_writer(backend, **overrides):
    values = {
        "base_url": "http://selection.test",
        "service_token": TOKEN,
        "transport": backend.transport(),
    }
    values.update(overrides)
    return SelfBuiltObservationWriter(**values)


def test_build_observation_keeps_only_contract_fields():
    built = build_observation(row())

    assert built == {
        "source": "console_watchlist",
        "product_id": 10,
        "source_item_id": "1001",
        "link": "https://www.goofish.com/item?id=1001",
        "observed_at": "2026-11-09T10:00:00+08:00",
        "fact_hash": FACT_HASH,
        "payload": {
            "title": "Sony A7M4",
            "price_raw": "¥10000",
            "price_amount": 10000.0,
            "source_status": "active",
            "image_urls": ["https://img.example/1.jpg"],
            "seller": {"seller_id": "seller-1"},
            "description": "body only",
            "want_count": 3,
            "browse_count": 100,
            "publish_time": None,
        },
        "quality": {},
        "complete": True,
    }
    serialized = json.dumps(built, ensure_ascii=False)
    assert "raw payload must not leave" not in serialized
    assert "run-1" not in serialized
    assert "fetched_at" not in serialized


def test_write_posts_versioned_batch_with_bearer():
    backend = Backend([(200, response_body([row()]))])
    writer = make_writer(backend)

    summary = asyncio.run(writer.write("1", [row()]))

    assert summary == {
        "space_id": 1,
        "accepted": 1,
        "created": 1,
        "replayed": 0,
        "results": response_body([row()])["results"],
    }
    assert len(backend.requests) == 1
    request = backend.requests[0]
    assert request.method == "POST"
    assert request.url.path == "/api/v2/spaces/1/observations"
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    sent = json.loads(request.content)
    assert sent["schema_version"] == SCHEMA
    assert sent["observations"] == [build_observation(row())]


def test_write_reports_replay_as_not_created():
    backend = Backend([(200, response_body([row()], created=[False]))])
    writer = make_writer(backend)

    summary = asyncio.run(writer.write("1", [row()]))

    assert summary["created"] == 0
    assert summary["replayed"] == 1
    assert summary["results"][0]["created"] is False


def test_rejects_missing_configuration_before_request():
    backend = Backend([])

    for overrides in (
        {"service_token": ""},
        {"service_token": None},
        {"base_url": ""},
        {"base_url": "file:///etc/passwd"},
    ):
        with pytest.raises(ObservationWritebackError):
            asyncio.run(make_writer(backend, **overrides).write("1", [row()]))

    assert backend.requests == []


def test_rejects_invalid_space_id_before_request():
    backend = Backend([])

    for space_id in ("", "0", "abc", "-1"):
        with pytest.raises(ObservationWritebackError):
            asyncio.run(make_writer(backend).write(space_id, [row()]))

    assert backend.requests == []


def test_rejects_batch_over_configured_limit_before_request():
    backend = Backend([])
    writer = make_writer(backend, batch_size=1)

    with pytest.raises(ObservationWritebackError):
        asyncio.run(writer.write("1", [row(), row(item_id="1002", link="https://www.goofish.com/item?id=1002")]))

    assert backend.requests == []


@pytest.mark.parametrize(
    "bad_row",
    [
        row(product_id="abc"),
        row(product_id="0"),
        row(item_id=""),
        row(item_id="abc"),
        row(link="https://www.goofish.com/item?id=999"),
        row(observed_at="2026-11-09T10:00:00"),
        row(fact_hash="not-a-hash"),
        row(image_urls="not-a-list"),
        row(seller="not-an-object"),
    ],
)
def test_rejects_invalid_local_row_before_request(bad_row):
    backend = Backend([])

    with pytest.raises(ObservationWritebackError):
        asyncio.run(make_writer(backend).write("1", [bad_row]))

    assert backend.requests == []


def test_maps_http_error_without_leaking_token():
    backend = Backend([(401, {"detail": "unauthorized"})])
    writer = make_writer(backend)

    with pytest.raises(ObservationWritebackError) as exc_info:
        asyncio.run(writer.write("1", [row()]))

    assert "401" in exc_info.value.message
    assert TOKEN not in exc_info.value.message
    assert len(backend.requests) == 1
    assert backend.requests[0].headers["authorization"] == f"Bearer {TOKEN}"


def test_rejects_schema_mismatch():
    backend = Backend([(200, response_body([row()], schema="observations.v1"))])

    with pytest.raises(ObservationWritebackError) as exc_info:
        asyncio.run(make_writer(backend).write("1", [row()]))

    assert "schema" in exc_info.value.message.lower()


def test_rejects_space_mismatch():
    backend = Backend([(200, response_body([row()], space_id=2))])

    with pytest.raises(ObservationWritebackError):
        asyncio.run(make_writer(backend).write("1", [row()]))


@pytest.mark.parametrize(
    "mutate",
    [
        lambda body: body.update({"accepted": 2}),
        lambda body: body.update({"created": 0, "replayed": 1}),
        lambda body: body["results"].clear(),
        lambda body: body["results"][0].update({"index": 1}),
        lambda body: body["results"][0].update({"product_id": 99}),
        lambda body: body["results"][0].update({"observation_id": 0}),
        lambda body: body["results"][0].update({"created": "yes"}),
    ],
)
def test_rejects_inconsistent_response_body(mutate):
    body = response_body([row()])
    mutate(body)
    backend = Backend([(200, body)])

    with pytest.raises(ObservationWritebackError):
        asyncio.run(make_writer(backend).write("1", [row()]))


def test_rejects_oversized_response():
    body = json.dumps(response_body([row()]))
    backend = Backend([(200, body + " " * 2_000_000)])

    with pytest.raises(ObservationWritebackError):
        asyncio.run(make_writer(backend).write("1", [row()]))


def test_rejects_non_json_response():
    backend = Backend([(200, b"<html>oops</html>")])

    with pytest.raises(ObservationWritebackError):
        asyncio.run(make_writer(backend).write("1", [row()]))


def test_golden_fixture_is_shared_and_matches_client_contract():
    raw = GOLDEN_PATH.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == GOLDEN_SHA256
    fixture = json.loads(raw)
    assert build_observation(row()) == fixture["request"]["observations"][0]

    backend = Backend([(200, fixture["response"])])
    summary = asyncio.run(make_writer(backend).write("1", [row()]))

    assert summary == {
        "space_id": fixture["response"]["space_id"],
        "accepted": fixture["response"]["accepted"],
        "created": fixture["response"]["created"],
        "replayed": fixture["response"]["replayed"],
        "results": fixture["response"]["results"],
    }


def test_maps_timeout_without_leaking_token():
    backend = Backend([])
    writer = make_writer(
        backend,
        transport=SlowTransport(0.3),
        total_timeout_seconds=0.05,
    )

    with pytest.raises(ObservationWritebackError) as exc_info:
        asyncio.run(writer.write("1", [row()]))

    assert "超时" in exc_info.value.message
    assert TOKEN not in exc_info.value.message