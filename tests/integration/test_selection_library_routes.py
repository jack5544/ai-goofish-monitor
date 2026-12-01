"""S4：控制台选品库/成色报告/媒体只读路由。"""
from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import dependencies as deps
from src.api.routes import auth, selection_library
from src.infrastructure.config.settings import SelectionBridgeSettings
from src.services.selection_library import SelectionLibraryService
from src.services.watchlist_media import MediaReadError
from src.services.web_session_service import WebSessionService

BASE = "http://127.0.0.1:8011"
TOKEN = "library-route-secret-token"
ORIGIN = "http://127.0.0.1:8011"
WEBP = b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"0" * 20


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


LIBRARY_PAYLOAD = {
    "schema_version": "library.v2",
    "space_id": 1,
    "items": [
        {
            "product_id": 10,
            "source_item_id": "1004117135266",
            "link": "https://www.goofish.com/item?id=1004117135266",
            "title": "AJ11 康扣",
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
            "media": [{"asset_id": 11, "position": 0, "status": "cached"}],
        }
    ],
    "total": 1,
    "limit": 20,
    "offset": 0,
}


class FakeBackend:
    def __init__(self):
        self.calls = []
        self.library_status = 200
        self.report_status = 200

    def transport(self):
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        path = request.url.path
        if path == "/api/v2/spaces":
            return httpx.Response(
                200,
                json={
                    "schema_version": "spaces.v2",
                    "items": [
                        {"space_id": 1, "name": "球鞋"},
                        {"space_id": 3, "name": "未授权"},
                    ],
                },
            )
        if path.endswith("/condition-report"):
            return httpx.Response(
                self.report_status,
                json={
                    "schema_version": "condition-report.v2",
                    "space_id": 1,
                    "product_id": 10,
                    "status": "not_generated",
                    "generated_at": None,
                    "report": None,
                    "evidence": [],
                },
            )
        if path.endswith("/library"):
            return httpx.Response(self.library_status, json=LIBRARY_PAYLOAD)
        return httpx.Response(500, json={"error": "unexpected"})


class FakeMediaReader:
    def __init__(self, *, error=None):
        self.error = error
        self.calls = []

    async def fetch(self, asset_id):
        self.calls.append(asset_id)
        if self.error:
            raise self.error
        return {
            "data": WEBP,
            "mime_type": "image/webp",
            "etag": '"' + "a" * 64 + '"',
            "content_hash": "a" * 64,
        }


@pytest.fixture()
def library_context(tmp_path):
    sessions = WebSessionService(db_path=str(tmp_path / "sessions.sqlite3"))
    backend = FakeBackend()
    reader = FakeMediaReader()
    service = SelectionLibraryService(
        make_settings(),
        transport=backend.transport(),
        media_reader_factory=lambda: reader,
    )
    app = FastAPI()
    app.include_router(auth.router)
    app.include_router(selection_library.router)
    app.dependency_overrides[deps.get_web_session_service] = lambda: sessions
    app.dependency_overrides[selection_library.get_selection_library_service] = (
        lambda: service
    )
    auth.reset_login_rate_limiter()
    client = TestClient(app)
    yield client, backend, reader, app
    auth.reset_login_rate_limiter()
    app.dependency_overrides.clear()


def login(client: TestClient):
    response = client.post(
        "/auth/status", json={"username": "admin", "password": "admin123"}
    )
    assert response.status_code == 200


PATHS = [
    "/api/selection-library/config",
    "/api/selection-library/library?space_id=1",
    "/api/selection-library/products/10/condition-report?space_id=1",
    "/api/selection-library/media/7",
]


@pytest.mark.parametrize("path", PATHS)
def test_read_routes_require_session(library_context, path):
    client, backend, reader, _ = library_context

    response = client.get(path)

    assert response.status_code == 401
    assert backend.calls == []
    assert reader.calls == []


@pytest.mark.parametrize("path", PATHS)
def test_disabled_library_is_unavailable(library_context, path):
    client, backend, reader, app = library_context
    disabled = SelectionLibraryService(
        make_settings(library_enabled=False),
        transport=httpx.MockTransport(
            lambda request: pytest.fail("backend must not be called")
        ),
        media_reader_factory=lambda: pytest.fail("media must not be read"),
    )
    app.dependency_overrides[selection_library.get_selection_library_service] = (
        lambda: disabled
    )
    login(client)

    response = client.get(path)

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "library_disabled"
    assert backend.calls == []
    assert reader.calls == []


def test_config_lists_allowed_spaces_and_deep_links(library_context):
    client, backend, _, _ = library_context
    login(client)

    response = client.get("/api/selection-library/config")

    assert response.status_code == 200
    body = response.json()
    assert body["schema_version"] == "console-selection.v1"
    assert body["spaces"] == [{"space_id": "1", "name": "球鞋"}]
    assert body["workspace_deep_link"] == f"{ORIGIN}/#/?space=1"
    assert backend.calls[0].headers["authorization"] == f"Bearer {TOKEN}"
    assert TOKEN not in response.text


def test_library_forwards_bounded_query_and_returns_console_schema(library_context):
    client, backend, _, _ = library_context
    login(client)

    response = client.get(
        "/api/selection-library/library"
        "?space_id=1&disposition=tracking&q=aj11&min_price=100&max_price=200"
        "&sort_by=price_amount&sort_order=asc&limit=5&offset=10"
    )

    assert response.status_code == 200
    body = response.json()
    assert body["schema_version"] == "console-library.v1"
    assert body["space_id"] == "1"
    assert body["items"][0]["product_id"] == 10
    assert body["items"][0]["deep_link"] == f"{ORIGIN}/#/spaces/1/products/10"
    assert body["total"] == 1
    url = str(backend.calls[0].url)
    assert "/api/v2/spaces/1/library?" in url
    assert "disposition=tracking" in url
    assert "limit=5" in url
    assert "offset=10" in url
    assert TOKEN not in response.text


def test_library_requires_space_id(library_context):
    client, backend, _, _ = library_context
    login(client)

    response = client.get("/api/selection-library/library")

    assert response.status_code == 422
    assert backend.calls == []


def test_library_rejects_disallowed_space(library_context):
    client, backend, _, _ = library_context
    login(client)

    response = client.get("/api/selection-library/library?space_id=3")

    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "space_not_allowed"
    assert backend.calls == []


def test_library_rejects_invalid_disposition(library_context):
    client, backend, _, _ = library_context
    login(client)

    response = client.get(
        "/api/selection-library/library?space_id=1&disposition=deleted"
    )

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "invalid_disposition"
    assert backend.calls == []


def test_library_maps_missing_space_to_404(library_context):
    client, backend, _, _ = library_context
    backend.library_status = 404
    login(client)

    response = client.get("/api/selection-library/library?space_id=1")

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "library_not_found"


def test_condition_report_returns_status_and_deep_link(library_context):
    client, backend, _, _ = library_context
    login(client)

    response = client.get(
        "/api/selection-library/products/10/condition-report?space_id=1"
    )

    assert response.status_code == 200
    body = response.json()
    assert body["schema_version"] == "console-condition-report.v1"
    assert body["status"] == "not_generated"
    assert body["evidence"] == []
    assert body["deep_link"] == f"{ORIGIN}/#/spaces/1/products/10"
    assert str(backend.calls[0].url) == (
        f"{BASE}/api/v2/spaces/1/products/10/condition-report"
    )


def test_condition_report_maps_missing_target_to_404(library_context):
    client, backend, _, _ = library_context
    backend.report_status = 404
    login(client)

    response = client.get(
        "/api/selection-library/products/10/condition-report?space_id=1"
    )

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "condition_report_target_missing"


def test_media_returns_asset_with_safe_headers(library_context):
    client, _, reader, _ = library_context
    login(client)

    response = client.get("/api/selection-library/media/7")

    assert response.status_code == 200
    assert response.content == WEBP
    assert reader.calls == [7]
    assert response.headers["content-type"] == "image/webp"
    assert response.headers["etag"] == '"' + "a" * 64 + '"'
    assert response.headers["cache-control"] == "private, max-age=60"
    assert response.headers["content-security-policy"] == "default-src 'none'"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_media_rejects_non_positive_asset_id(library_context):
    client, _, reader, _ = library_context
    login(client)

    response = client.get("/api/selection-library/media/0")

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "invalid_media_id"
    assert reader.calls == []


@pytest.mark.parametrize(
    "error,status_code,code",
    [
        (MediaReadError("媒体资产不存在", status_code=404, code="media_asset_missing"), 404, "media_asset_missing"),
        (MediaReadError("媒体读取失败", status_code=502, code="media_read_failed"), 502, "media_read_failed"),
        (MediaReadError("媒体读取鉴权失败", status_code=502, code="media_read_unauthorized"), 502, "media_read_unauthorized"),
    ],
)
def test_media_maps_domain_errors(library_context, error, status_code, code):
    client, _, _, app = library_context
    failing = SelectionLibraryService(
        make_settings(),
        transport=httpx.MockTransport(lambda request: pytest.fail("backend unused")),
        media_reader_factory=lambda: FakeMediaReader(error=error),
    )
    app.dependency_overrides[selection_library.get_selection_library_service] = (
        lambda: failing
    )
    login(client)

    response = client.get("/api/selection-library/media/7")

    assert response.status_code == status_code
    assert response.json()["detail"]["code"] == code

def test_default_service_dependency_reads_selection_bridge_settings(monkeypatch):
    """默认真实依赖必须能构造服务；测试里的 override 不能掩盖配置接线错误。"""
    from src.infrastructure.config.settings import SelectionBridgeSettings

    sentinel = SelectionBridgeSettings()
    monkeypatch.setattr(selection_library, "selection_bridge_settings", sentinel)

    service = selection_library.get_selection_library_service()

    assert isinstance(service, SelectionLibraryService)
    assert service._config is sentinel
