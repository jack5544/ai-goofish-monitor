from __future__ import annotations

import json

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import dependencies as deps
from src.api.routes import auth, selection_bridge
from src.infrastructure.config.settings import SelectionBridgeSettings
from src.services.selection_bridge_service import (
    BRIDGE_SCHEMA_VERSION,
    SelectionBridgeService,
    display_fingerprint,
)
from src.services.web_session_service import (
    CSRF_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    WebSessionService,
)


def test_default_service_dependency_uses_bridge_settings():
    assert isinstance(selection_bridge.get_selection_bridge_service(), SelectionBridgeService)

ORIGIN = "http://testserver"
TARGET = {
    "space_id": "space-a",
    "profile_id": "profile-1",
    "keyword_id": "keyword-1",
    "expected_profile_version": 3,
}


def make_record(item_id="1001", title="Sony A7M4", price="¥10000", task="Sony A7M4"):
    return {
        "爬取时间": "2026-01-01T10:00:00",
        "任务名称": task,
        "搜索关键字": "sony a7m4",
        "商品信息": {
            "商品ID": item_id,
            "商品标题": title,
            "当前售价": price,
            "商品链接": f"https://www.goofish.com/item?id={item_id}",
            "商品图片列表": [],
        },
        "ai_analysis": {"analysis_source": "ai", "is_recommended": True, "keyword_hit_count": 1},
    }


def fingerprint(record):
    product = record["商品信息"]
    return display_fingerprint(
        product["商品ID"], product["商品标题"], product["当前售价"], product["商品链接"]
    )


def make_config(**overrides):
    values = dict(
        enabled=True,
        backend_base_url="http://selection.test",
        source_instance_id="console-test-01",
        service_token="test-service-token",
        allowed_space_ids="space-a",
        deep_link_origin="http://selection.test",
        source_timezone="Asia/Shanghai",
    )
    values.update(overrides)
    return SelectionBridgeSettings(**values)


class FakeBackend:
    def __init__(self, records):
        self.records = records
        self.calls = []
        self.preview_enabled = True
        self.receipt_status = 200

    async def query(self, filename, **kwargs):
        return len(self.records), list(self.records)

    def transport(self):
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        path = request.url.path
        body = json.loads(request.content) if request.content else None
        if path.endswith("/targets"):
            return httpx.Response(
                200,
                json={
                    "schema_version": BRIDGE_SCHEMA_VERSION,
                    "spaces": [
                        {"space_id": "space-a", "name": "A", "profiles": []},
                        {"space_id": "space-z", "name": "Z", "profiles": []},
                    ],
                },
            )
        if path.endswith("/previews"):
            rows = [
                {"row_key": record["row_key"], "item_id": record["item_id"], "valid": True}
                for record in body["records"]
            ]
            return httpx.Response(
                201,
                json={
                    "schema_version": BRIDGE_SCHEMA_VERSION,
                    "preview_id": "preview-0001",
                    "preview_hash": "b" * 64,
                    "expires_at": "2026-01-01T03:30:00+00:00",
                    "target": body["target"],
                    "counts": {"total": len(rows), "valid": len(rows), "invalid": 0},
                    "rows": rows,
                },
            )
        if path.endswith("/status-query"):
            return httpx.Response(
                200,
                json={
                    "schema_version": BRIDGE_SCHEMA_VERSION,
                    "space_id": body["space_id"],
                    "checked_at": "2026-01-01T02:06:00+00:00",
                    "items": [
                        {
                            "item_id": body["item_ids"][0],
                            "state": "none",
                            "product_id": None,
                            "relation_version": None,
                        }
                    ],
                },
            )
        if "/receipts/" in path:
            if self.receipt_status == 404:
                return httpx.Response(404, json={"error": "missing"})
            return httpx.Response(200, json=self.receipt(action_id=path.rsplit("/", 1)[-1]))
        return httpx.Response(500, json={"error": "unexpected"})

    @staticmethod
    def receipt(action_id: str):
        return {
            "schema_version": BRIDGE_SCHEMA_VERSION,
            "action_id": action_id,
            "preview_id": "preview-0001",
            "committed_at": "2026-01-01T02:05:00+00:00",
            "target": TARGET,
            "counts": {"rows_committed": 1},
            "items": [{"row_key": "d" * 64, "source_item_id": "1001"}],
        }


@pytest.fixture()
def bridge_context(tmp_path):
    sessions = WebSessionService(db_path=str(tmp_path / "sessions.sqlite3"))
    backend = FakeBackend([make_record()])
    service = SelectionBridgeService(
        make_config(), transport=backend.transport(), result_query=backend.query
    )
    app = FastAPI()
    app.include_router(auth.router)
    app.include_router(selection_bridge.router)
    app.dependency_overrides[deps.get_web_session_service] = lambda: sessions
    app.dependency_overrides[selection_bridge.get_selection_bridge_service] = lambda: service
    auth.reset_login_rate_limiter()
    client = TestClient(app)
    yield client, sessions, backend, app
    auth.reset_login_rate_limiter()
    app.dependency_overrides.clear()


def login(client: TestClient):
    response = client.post(
        "/auth/status", json={"username": "admin", "password": "admin123"}
    )
    assert response.status_code == 200
    return response.json()


def write_headers(client: TestClient):
    return {
        "Origin": ORIGIN,
        "X-CSRF-Token": client.cookies.get(CSRF_COOKIE_NAME),
    }


def preview_body(record: dict):
    return {
        "result_set": "sony a7m4_full_data.jsonl",
        "query": {"limit": 20, "page": 1},
        "selected": [
            {
                "item_id": record["商品信息"]["商品ID"],
                "display_fingerprint": fingerprint(record),
            }
        ],
        "target": TARGET,
        "request_id": "req-0001",
    }


def test_bridge_api_rejects_forged_browser_cookies(bridge_context):
    client, _, _, _ = bridge_context

    client.cookies.set(SESSION_COOKIE_NAME, "forged-session")
    client.cookies.set(CSRF_COOKIE_NAME, "forged-csrf")

    response = client.get("/api/selection-bridge/targets")

    assert response.status_code == 401


def test_targets_filters_allowed_spaces(bridge_context):
    client, _, _, _ = bridge_context
    login(client)

    response = client.get("/api/selection-bridge/targets")

    assert response.status_code == 200
    payload = response.json()
    assert [space["space_id"] for space in payload["spaces"]] == ["space-a"]
    # 深链只暴露固定 origin，浏览器据此拼接 /spaces/{space}/products/{product}。
    assert payload["deep_link_origin"] == "http://selection.test"


def test_preview_requires_csrf_header_and_same_origin(bridge_context):
    client, _, backend, _ = bridge_context
    login(client)
    body = preview_body(make_record())
    csrf = client.cookies.get(CSRF_COOKIE_NAME)

    assert client.post("/api/selection-bridge/previews", json=body, headers={"Origin": ORIGIN}).status_code == 403
    assert (
        client.post(
            "/api/selection-bridge/previews",
            json=body,
            headers={"X-CSRF-Token": csrf},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/selection-bridge/previews",
            json=body,
            headers={"Origin": "http://evil.test", "X-CSRF-Token": csrf},
        ).status_code
        == 403
    )
    assert backend.calls == []


def test_preview_returns_frozen_rows_without_service_token(bridge_context):
    client, _, backend, _ = bridge_context
    login(client)
    record = make_record()

    response = client.post(
        "/api/selection-bridge/previews",
        json=preview_body(record),
        headers=write_headers(client),
    )

    assert response.status_code == 201
    payload = response.json()
    assert payload["preview_id"] == "preview-0001"
    assert payload["rows"][0]["item_id"] == "1001"
    assert "test-service-token" not in response.text
    assert backend.calls[0].headers["authorization"] == "Bearer test-service-token"
    assert "authorization" not in response.text.lower()


def test_preview_drift_is_conflict(bridge_context):
    client, _, _, _ = bridge_context
    login(client)
    body = preview_body(make_record())
    body["selected"][0]["display_fingerprint"] = "a" * 64

    response = client.post(
        "/api/selection-bridge/previews", json=body, headers=write_headers(client)
    )

    assert response.status_code == 409
    assert response.json()["detail"]["conflicts"][0]["reason"] == "content_drift"


def test_status_query_is_session_and_csrf_protected(bridge_context):
    client, _, _, _ = bridge_context
    login(client)
    body = {"space_id": "space-a", "item_ids": ["1001"]}

    assert client.post("/api/selection-bridge/status-query", json=body).status_code == 403

    response = client.post(
        "/api/selection-bridge/status-query", json=body, headers=write_headers(client)
    )

    assert response.status_code == 200
    assert response.json()["items"][0]["state"] == "none"


def test_receipt_missing_is_distinguishable(bridge_context):
    client, _, backend, _ = bridge_context
    login(client)
    backend.receipt_status = 404

    response = client.get("/api/selection-bridge/receipts/action-0001")

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "receipt_not_found"


def test_logout_revokes_bridge_access(bridge_context):
    client, _, _, _ = bridge_context
    login(client)
    assert client.get("/api/selection-bridge/targets").status_code == 200

    assert client.post("/auth/logout").status_code == 204
    assert client.get("/api/selection-bridge/targets").status_code == 401


def test_disabled_bridge_is_unavailable(bridge_context):
    client, _, _, app = bridge_context
    login(client)
    disabled = SelectionBridgeService(
        make_config(enabled=False),
        transport=httpx.MockTransport(lambda request: pytest.fail("backend must not be called")),
    )
    app.dependency_overrides[selection_bridge.get_selection_bridge_service] = lambda: disabled

    response = client.get("/api/selection-bridge/targets")

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "bridge_disabled"
