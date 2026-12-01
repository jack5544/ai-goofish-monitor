from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from src.services.watchlist_service import (
    SelfBuiltWatchTargetSource,
    WatchlistSourceError,
)

TOKEN = "service-token-very-secret"


def item(item_id="1001", space_id="1", product_id="10", **overrides):
    payload = {
        "space_id": space_id,
        "product_id": product_id,
        "source_item_id": item_id,
        "link": f"https://www.goofish.com/item?id={item_id}",
        "disposition": "tracking",
        "next_due_at": None,
        "tracking_interval_hours": 2,
    }
    payload.update(overrides)
    return payload


def page(items, next_cursor=None, schema="watch-targets.v2", space_id="1"):
    return {
        "schema_version": schema,
        "space_id": int(space_id),
        "items": items,
        "next_cursor": next_cursor,
        "skipped_invalid": 0,
    }


class Backend:
    def __init__(self, responses, delay=0.0):
        self.responses = list(responses)
        self.requests = []
        self.delay = delay

    def transport(self):
        return httpx.MockTransport(self.handle)

    def handle(self, request):
        self.requests.append(request)
        if self.delay:
            import time

            time.sleep(self.delay)
        if not self.responses:
            return httpx.Response(500, json={"detail": "unexpected"})
        status, body = self.responses.pop(0)
        if isinstance(body, (dict, list)):
            return httpx.Response(status, json=body)
        return httpx.Response(status, content=body)


def make_source(backend, **overrides):
    values = {
        "base_url": "http://selection.test",
        "service_token": TOKEN,
        "space_ids": ["1"],
        "transport": backend.transport(),
    }
    values.update(overrides)
    return SelfBuiltWatchTargetSource(**values)


def test_loads_paginated_targets_with_bearer_and_query_params():
    backend = Backend(
        [
            (200, page([item("1001", product_id="10")], next_cursor=10)),
            (200, page([item("1002", product_id="11")], next_cursor=None)),
        ]
    )
    source = make_source(backend, page_size=1)

    targets = asyncio.run(source.load())

    assert [target.source_item_id for target in targets] == ["1001", "1002"]
    assert len(backend.requests) == 2
    first, second = backend.requests
    assert first.headers["authorization"] == f"Bearer {TOKEN}"
    assert first.url.path == "/api/v2/spaces/1/watch-targets"
    assert first.url.params["limit"] == "1"
    assert "cursor" not in first.url.params
    assert second.url.params["cursor"] == "10"


def test_stops_at_max_targets_without_following_next_page():
    backend = Backend(
        [(200, page([item("1001"), item("1002"), item("1003")], next_cursor=10))]
    )
    source = make_source(backend, max_targets=2)

    targets = asyncio.run(source.load())

    assert [target.source_item_id for target in targets] == ["1001", "1002"]
    assert len(backend.requests) == 1


def test_loads_multiple_spaces_in_configured_order():
    backend = Backend(
        [
            (200, page([item("1001", space_id="1")], space_id="1")),
            (200, page([item("2001", space_id="2", product_id="20")], space_id="2")),
        ]
    )
    source = make_source(backend, space_ids=["1", "2"])

    targets = asyncio.run(source.load())

    assert [(target.space_id, target.source_item_id) for target in targets] == [
        ("1", "1001"),
        ("2", "2001"),
    ]
    assert [request.url.path for request in backend.requests] == [
        "/api/v2/spaces/1/watch-targets",
        "/api/v2/spaces/2/watch-targets",
    ]


def test_deduplicates_same_space_and_item():
    backend = Backend(
        [
            (200, page([item("1001"), item("1001", product_id="11")], next_cursor=10)),
            (200, page([item("1002", product_id="11")], next_cursor=None)),
        ]
    )
    source = make_source(backend, page_size=2)

    targets = asyncio.run(source.load())

    assert [target.source_item_id for target in targets] == ["1001", "1002"]
    assert [target.product_id for target in targets] == ["10", "11"]


def test_rejects_missing_configuration():
    backend = Backend([])

    for overrides in (
        {"service_token": ""},
        {"service_token": None},
        {"base_url": ""},
        {"base_url": "file:///etc/passwd"},
        {"space_ids": []},
    ):
        with pytest.raises(WatchlistSourceError):
            asyncio.run(make_source(backend, **overrides).load())


def test_maps_http_error_without_leaking_token():
    backend = Backend([(401, {"detail": "unauthorized"})])
    source = make_source(backend)

    with pytest.raises(WatchlistSourceError) as exc_info:
        asyncio.run(source.load())

    assert "401" in exc_info.value.message
    assert TOKEN not in exc_info.value.message
    assert backend.requests[0].headers["authorization"] == f"Bearer {TOKEN}"


def test_rejects_schema_version_mismatch():
    backend = Backend([(200, page([], schema="watch-targets.v1"))])

    with pytest.raises(WatchlistSourceError) as exc_info:
        asyncio.run(make_source(backend).load())

    assert "schema" in exc_info.value.message.lower()


def test_rejects_space_mismatch():
    backend = Backend([(200, page([], space_id="2"))])

    with pytest.raises(WatchlistSourceError):
        asyncio.run(make_source(backend, space_ids=["1"]).load())


def test_rejects_invalid_target_item():
    backend = Backend(
        [(200, page([item("1001", link="https://www.goofish.com/item?id=999")]))]
    )

    with pytest.raises(WatchlistSourceError):
        asyncio.run(make_source(backend).load())


def test_rejects_non_tracking_disposition():
    backend = Backend(
        [(200, page([item("1001", disposition="paused")]))]
    )

    with pytest.raises(WatchlistSourceError):
        asyncio.run(make_source(backend).load())


def test_rejects_non_advancing_cursor():
    backend = Backend(
        [
            (200, page([item("1001")], next_cursor=10)),
            (200, page([item("1002")], next_cursor=10)),
        ]
    )

    with pytest.raises(WatchlistSourceError):
        asyncio.run(make_source(backend, page_size=1).load())


def test_rejects_oversized_response():
    body = json.dumps(page([item("1001")]))
    backend = Backend([(200, body + " " * 2_000_000)])

    with pytest.raises(WatchlistSourceError):
        asyncio.run(make_source(backend).load())


def test_maps_timeout_to_source_error():
    backend = Backend([(200, page([], next_cursor=None))], delay=0.3)
    source = make_source(backend, total_timeout_seconds=0.05)

    with pytest.raises(WatchlistSourceError) as exc_info:
        asyncio.run(source.load())

    assert "超时" in exc_info.value.message


def test_rejects_non_json_response():
    backend = Backend([(200, b"<html>oops</html>")])

    with pytest.raises(WatchlistSourceError):
        asyncio.run(make_source(backend).load())