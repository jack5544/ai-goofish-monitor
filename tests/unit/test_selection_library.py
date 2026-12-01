"""S4：控制台选品库/成色报告只读 BFF 的服务层。"""
from __future__ import annotations

import httpx
import pytest

from src.infrastructure.config.settings import SelectionBridgeSettings
from src.services.selection_bridge_service import SelectionBridgeError
from src.services.selection_library import (
    SelectionLibraryService,
    build_deep_link,
)

BASE = "http://127.0.0.1:8011"
TOKEN = "library-token-very-secret"
ORIGIN = "http://127.0.0.1:8011"


def make_settings(**overrides) -> SelectionBridgeSettings:
    values = dict(
        enabled=True,
        library_enabled=True,
        backend_base_url=BASE,
        source_instance_id="console-1",
        service_token=TOKEN,
        allowed_space_ids="1,2",
        deep_link_origin=ORIGIN,
    )
    values.update(overrides)
    return SelectionBridgeSettings(_env_file=None, **values)


def make_transport(payload=None, *, status=200, error=None):
    calls = []

    def handle(request):
        calls.append(request)
        if error:
            raise error
        return httpx.Response(status, json=payload)

    return httpx.MockTransport(handle), calls


def make_service(transport, **overrides):
    return SelectionLibraryService(make_settings(**overrides), transport=transport)


def test_library_settings_default_off(monkeypatch):
    monkeypatch.delenv("SELECTION_LIBRARY_ENABLED", raising=False)

    settings = SelectionBridgeSettings(_env_file=None)

    assert settings.library_enabled is False


def test_library_settings_read_override(monkeypatch):
    monkeypatch.setenv("SELECTION_LIBRARY_ENABLED", "true")

    settings = SelectionBridgeSettings(_env_file=None)

    assert settings.library_enabled is True


def test_build_deep_link_is_token_free_and_targets_product():
    assert (
        build_deep_link(ORIGIN, 1, 10)
        == "http://127.0.0.1:8011/#/spaces/1/products/10"
    )
    assert build_deep_link(ORIGIN, 1) == "http://127.0.0.1:8011/#/?space=1"
    assert build_deep_link("", 1, 10) is None
    assert build_deep_link("javascript:alert(1)", 1, 10) is None


@pytest.mark.asyncio
async def test_library_requires_flag_before_any_http():
    transport, calls = make_transport({})
    service = make_service(transport, library_enabled=False)

    with pytest.raises(SelectionBridgeError) as caught:
        await service.library("1")

    assert caught.value.status_code == 503
    assert caught.value.code == "library_disabled"
    assert calls == []


@pytest.mark.asyncio
async def test_config_filters_to_allowed_spaces_and_hides_unknown():
    transport, calls = make_transport(
        {
            "schema_version": "spaces.v2",
            "items": [
                {"space_id": 1, "name": "球鞋"},
                {"space_id": 2, "name": "外套"},
                {"space_id": 3, "name": "未授权空间"},
            ],
        }
    )
    service = make_service(transport)

    result = await service.config()

    assert str(calls[0].url) == f"{BASE}/api/v2/spaces"
    assert calls[0].headers["Authorization"] == f"Bearer {TOKEN}"
    assert result == {
        "schema_version": "console-selection.v1",
        "spaces": [
            {"space_id": "1", "name": "球鞋"},
            {"space_id": "2", "name": "外套"},
        ],
        "deep_link_origin": ORIGIN,
        "workspace_deep_link": f"{ORIGIN}/#/?space=1",
    }


@pytest.mark.asyncio
async def test_library_forwards_bounded_query_and_adds_deep_links():
    transport, calls = make_transport(
        {
            "schema_version": "library.v2",
            "space_id": 1,
            "items": [
                {
                    "product_id": 10,
                    "source_item_id": "1004117135266",
                    "link": "https://www.goofish.com/item?id=1004117135266",
                    "title": "AJ11",
                    "price_raw": "¥150",
                    "price_amount": "150.00",
                    "currency": "CNY",
                    "source_status": "active",
                    "disposition": "tracking",
                    "version": 3,
                    "last_seen_at": "2026-11-09T09:39:00+00:00",
                    "last_success_at": "2026-11-09T09:39:00+00:00",
                    "observation_count": 2,
                    "latest_observed_at": "2026-11-09T09:39:00+00:00",
                    "media_status": "cached",
                    "media_cached_count": 1,
                    "media_total_count": 1,
                    "cover_status": "cached",
                    "cover_asset_id": 11,
                    "media": [
                        {"asset_id": 11, "position": 0, "status": "cached"}
                    ],
                }
            ],
            "total": 1,
            "limit": 5,
            "offset": 10,
        }
    )
    service = make_service(transport)

    result = await service.library(
        "1",
        disposition="tracking",
        q="aj11",
        min_price="100",
        max_price="200",
        sort_by="price_amount",
        sort_order="asc",
        limit=5,
        offset=10,
    )

    request = calls[0]
    assert str(request.url).startswith(f"{BASE}/api/v2/spaces/1/library?")
    assert "disposition=tracking" in str(request.url)
    assert "q=aj11" in str(request.url)
    assert "limit=5" in str(request.url)
    assert "offset=10" in str(request.url)
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert result["schema_version"] == "console-library.v1"
    assert result["items"][0]["deep_link"] == (
        f"{ORIGIN}/#/spaces/1/products/10"
    )
    assert TOKEN not in str(result)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kwargs,code",
    [
        ({"limit": 0}, "invalid_limit"),
        ({"limit": 101}, "invalid_limit"),
        ({"offset": -1}, "invalid_offset"),
        ({"sort_by": "title"}, "invalid_sort"),
        ({"sort_order": "sideways"}, "invalid_sort"),
        ({"disposition": "deleted"}, "invalid_disposition"),
        ({"q": "x" * 121}, "invalid_query"),
    ],
)
async def test_library_rejects_invalid_arguments(kwargs, code):
    transport, calls = make_transport({})
    service = make_service(transport)

    with pytest.raises(SelectionBridgeError) as caught:
        await service.library("1", **kwargs)

    assert caught.value.status_code == 422
    assert caught.value.code == code
    assert calls == []


@pytest.mark.asyncio
async def test_library_rejects_disallowed_space():
    transport, calls = make_transport({})
    service = make_service(transport)

    with pytest.raises(SelectionBridgeError) as caught:
        await service.library("3")

    assert caught.value.status_code == 403
    assert caught.value.code == "space_not_allowed"
    assert calls == []


@pytest.mark.asyncio
async def test_library_maps_backend_schema_mismatch():
    transport, _ = make_transport(
        {"schema_version": "library.v1", "items": [], "total": 0}
    )
    service = make_service(transport)

    with pytest.raises(SelectionBridgeError) as caught:
        await service.library("1")

    assert caught.value.status_code == 502
    assert caught.value.code == "contract_mismatch"


@pytest.mark.asyncio
async def test_library_maps_missing_space_to_404():
    transport, _ = make_transport({}, status=404)
    service = make_service(transport)

    with pytest.raises(SelectionBridgeError) as caught:
        await service.library("1")

    assert caught.value.status_code == 404
    assert caught.value.code == "library_not_found"


@pytest.mark.asyncio
async def test_library_maps_backend_unavailable():
    transport, _ = make_transport({}, error=httpx.ConnectError("down"))
    service = make_service(transport)

    with pytest.raises(SelectionBridgeError) as caught:
        await service.library("1")

    assert caught.value.status_code == 502
    assert caught.value.code == "backend_unreachable"


@pytest.mark.asyncio
async def test_condition_report_passes_through_not_generated():
    transport, calls = make_transport(
        {
            "schema_version": "condition-report.v2",
            "space_id": 1,
            "product_id": 10,
            "status": "not_generated",
            "generated_at": None,
            "report": None,
            "evidence": [],
        }
    )
    service = make_service(transport)

    result = await service.condition_report("1", "10")

    assert str(calls[0].url) == (
        f"{BASE}/api/v2/spaces/1/products/10/condition-report"
    )
    assert result["status"] == "not_generated"
    assert result["deep_link"] == f"{ORIGIN}/#/spaces/1/products/10"


@pytest.mark.asyncio
@pytest.mark.parametrize("product_id", ["0", "-1", "abc", "1.5"])
async def test_condition_report_rejects_invalid_product_id(product_id):
    transport, calls = make_transport({})
    service = make_service(transport)

    with pytest.raises(SelectionBridgeError) as caught:
        await service.condition_report("1", product_id)

    assert caught.value.status_code == 422
    assert caught.value.code == "invalid_product_id"
    assert calls == []


@pytest.mark.asyncio
async def test_media_delegates_to_reader():
    class Reader:
        def __init__(self):
            self.calls = []

        async def fetch(self, asset_id):
            self.calls.append(asset_id)
            return {
                "data": b"x",
                "mime_type": "image/webp",
                "etag": '"abc"',
                "content_hash": "abc",
            }

    reader = Reader()
    transport, _ = make_transport({})
    service = SelectionLibraryService(
        make_settings(), transport=transport, media_reader_factory=lambda: reader
    )

    result = await service.media(7)

    assert reader.calls == [7]
    assert result["mime_type"] == "image/webp"


@pytest.mark.asyncio
async def test_media_requires_positive_integer():
    transport, _ = make_transport({})
    service = make_service(transport)

    with pytest.raises(SelectionBridgeError) as caught:
        await service.media(0)

    assert caught.value.status_code == 422
    assert caught.value.code == "invalid_media_id"