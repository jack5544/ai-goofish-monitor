from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import dependencies as deps
from src.api.routes import auth, watchlist
from src.infrastructure.config.settings import WatchlistSettings
from src.infrastructure.persistence.sqlite_watch_target_repository import SqliteWatchTargetRepository
from src.services.watchlist_media import MediaReadError
from src.services.watch_target_service import (
    ResolvedSelectionIdentity,
    WatchTargetService,
)
from src.services.watchlist_service import (
    RunReport,
    WatchlistBusyError,
    WatchlistDisabledError,
    WatchlistService,
)
from src.services.web_session_service import (
    CSRF_COOKIE_NAME,
    WebSessionService,
)

ORIGIN = "http://testserver"


class FakeRunner:
    def __init__(self, error=None):
        self.error = error
        self.calls = 0

    async def run_once(self):
        self.calls += 1
        if self.error:
            raise self.error
        return RunReport(
            run_id="run-1",
            started_at="2026-11-08T10:00:00+08:00",
            finished_at="2026-11-08T10:00:05+08:00",
            fetched=1,
            inserted=1,
        )


class FakeStore:
    def __init__(self, rows=None):
        self.rows = rows or []
        self.limits = []

    def list_recent(self, limit=50):
        self.limits.append(limit)
        return self.rows[:limit]


def make_service(*, enabled=False, runner=None, rows=None):
    return WatchlistService(
        WatchlistSettings(_env_file=None, enabled=enabled, targets_file="targets.json"),
        store=FakeStore(rows=rows),
        runner_factory=lambda: runner or FakeRunner(),
    )


class FakeIdentityResolver:
    async def resolve(self, source_item_id):
        return ResolvedSelectionIdentity(space_id="1", product_id="10")


async def load_visible_result(_result_set, item_id):
    return {
        "商品信息": {
            "商品ID": item_id,
            "商品链接": f"https://www.goofish.com/item?id={item_id}",
            "商品标题": "Sony A7M4",
            "当前售价": "¥10000",
        }
    }


@pytest.fixture()
def watchlist_context(tmp_path):
    sessions = WebSessionService(db_path=str(tmp_path / "sessions.sqlite3"))
    service = make_service()
    target_repository = SqliteWatchTargetRepository(str(tmp_path / "app.sqlite3"))
    target_service = WatchTargetService(
        repository=target_repository,
        identity_resolver=FakeIdentityResolver(),
        result_loader=load_visible_result,
    )
    app = FastAPI()
    app.include_router(auth.router)
    app.include_router(watchlist.router)
    app.dependency_overrides[deps.get_web_session_service] = lambda: sessions
    app.dependency_overrides[watchlist.get_watchlist_service] = lambda: service
    app.dependency_overrides[watchlist.get_watch_target_service] = lambda: target_service
    auth.reset_login_rate_limiter()
    client = TestClient(app)
    yield client, sessions, service, app, target_repository
    auth.reset_login_rate_limiter()
    app.dependency_overrides.clear()


def login(client: TestClient):
    response = client.post(
        "/auth/status", json={"username": "admin", "password": "admin123"}
    )
    assert response.status_code == 200


def write_headers(client: TestClient):
    return {
        "Origin": ORIGIN,
        "X-CSRF-Token": client.cookies.get(CSRF_COOKIE_NAME),
    }


def test_default_target_service_dependency_uses_bridge_settings():
    watchlist.set_watch_target_service(None)
    try:
        service = watchlist.get_watch_target_service()
        assert isinstance(service, WatchTargetService)
    finally:
        watchlist.set_watch_target_service(None)


def test_status_requires_session(watchlist_context):
    client, _, _, _, _ = watchlist_context

    response = client.get("/api/watchlist/status")

    assert response.status_code == 401


def test_status_reports_disabled_by_default(watchlist_context):
    client, _, _, _, _ = watchlist_context
    login(client)

    response = client.get("/api/watchlist/status")

    assert response.status_code == 200
    body = response.json()
    assert body["enabled"] is False
    assert body["last_run"] is None


def test_run_requires_csrf(watchlist_context):
    client, _, service, _, _ = watchlist_context
    login(client)

    response = client.post("/api/watchlist/run", headers={"Origin": ORIGIN})

    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "csrf_failed"


def test_run_requires_same_origin(watchlist_context):
    client, _, _, _, _ = watchlist_context
    login(client)
    headers = write_headers(client)
    headers["Origin"] = "http://evil.example"

    response = client.post("/api/watchlist/run", headers=headers)

    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "origin_mismatch"


def test_run_rejects_disabled_feature(watchlist_context):
    client, _, _, _, _ = watchlist_context
    login(client)

    response = client.post("/api/watchlist/run", headers=write_headers(client))

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "watchlist_disabled"


def test_run_executes_and_returns_report(watchlist_context):
    client, _, service, app, _ = watchlist_context
    runner = FakeRunner()
    enabled_service = make_service(enabled=True, runner=runner)
    app.dependency_overrides[watchlist.get_watchlist_service] = lambda: enabled_service
    login(client)

    response = client.post("/api/watchlist/run", headers=write_headers(client))

    assert response.status_code == 200
    assert response.json()["run_id"] == "run-1"
    assert runner.calls == 1
    assert enabled_service.status()["last_run"]["inserted"] == 1


def test_run_reports_busy_conflict(watchlist_context):
    client, _, _, app, _ = watchlist_context
    app.dependency_overrides[watchlist.get_watchlist_service] = lambda: make_service(
        enabled=True, runner=FakeRunner(error=WatchlistBusyError())
    )
    login(client)

    response = client.post("/api/watchlist/run", headers=write_headers(client))

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "watchlist_busy"


def test_run_maps_domain_error_without_leaking_details(watchlist_context):
    client, _, _, app, _ = watchlist_context
    app.dependency_overrides[watchlist.get_watchlist_service] = lambda: make_service(
        enabled=True, runner=FakeRunner(error=WatchlistDisabledError())
    )
    login(client)

    response = client.post("/api/watchlist/run", headers=write_headers(client))

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "watchlist_disabled"


def test_observations_require_session(watchlist_context):
    client, _, _, _, _ = watchlist_context

    response = client.get("/api/watchlist/observations")

    assert response.status_code == 401


def test_observations_returns_rows_with_clamped_limit(watchlist_context):
    client, _, _, app, _ = watchlist_context
    rows = [{"id": 3, "item_id": "1003"}, {"id": 2, "item_id": "1002"}]
    service = make_service(rows=rows)
    app.dependency_overrides[watchlist.get_watchlist_service] = lambda: service
    login(client)

    response = client.get("/api/watchlist/observations?limit=2")

    assert response.status_code == 200
    assert response.json()["items"] == rows
    assert service.store.limits == [2]


def test_observations_rejects_invalid_limit(watchlist_context):
    client, _, _, _, _ = watchlist_context
    login(client)

    response = client.get("/api/watchlist/observations?limit=1000")

    assert response.status_code == 422


def test_target_status_requires_session(watchlist_context):
    client, _, _, _, _ = watchlist_context

    response = client.post("/api/watchlist/targets/status", json={"item_ids": ["1001"]})

    assert response.status_code == 401


def test_add_target_requires_csrf_and_same_origin(watchlist_context):
    client, _, _, _, _ = watchlist_context
    login(client)
    payload = {"result_set": "sony_full_data.jsonl", "item_id": "1001"}

    missing_csrf = client.post(
        "/api/watchlist/targets", json=payload, headers={"Origin": ORIGIN}
    )
    headers = write_headers(client)
    headers["Origin"] = "http://evil.example"
    wrong_origin = client.post("/api/watchlist/targets", json=payload, headers=headers)

    assert missing_csrf.status_code == 403
    assert missing_csrf.json()["detail"]["code"] == "csrf_failed"
    assert wrong_origin.status_code == 403
    assert wrong_origin.json()["detail"]["code"] == "origin_mismatch"


def test_add_target_rejects_browser_supplied_identity_fields(watchlist_context):
    client, _, _, _, _ = watchlist_context
    login(client)

    response = client.post(
        "/api/watchlist/targets",
        json={
            "result_set": "sony_full_data.jsonl",
            "item_id": "1001",
            "space_id": "evil",
            "product_id": "evil",
            "link": "https://evil.example/item",
        },
        headers=write_headers(client),
    )

    assert response.status_code == 422


def test_add_target_is_idempotent_and_refreshes_status(watchlist_context):
    client, _, _, _, repository = watchlist_context
    login(client)
    payload = {"result_set": "sony_full_data.jsonl", "item_id": "1001"}
    headers = write_headers(client)

    first = client.post("/api/watchlist/targets", json=payload, headers=headers)
    second = client.post("/api/watchlist/targets", json=payload, headers=headers)
    status = client.post(
        "/api/watchlist/targets/status",
        json={"item_ids": ["1001", "1002"]},
        headers=headers,
    )

    assert first.status_code == 201
    assert first.json()["created"] is True
    assert second.status_code == 201
    assert second.json()["created"] is False
    assert len(repository.list_all()) == 1
    assert [item["status"] for item in status.json()["items"]] == ["tracking", "none"]


def test_pause_and_resume_do_not_delete_target(watchlist_context):
    client, _, _, _, repository = watchlist_context
    login(client)
    headers = write_headers(client)
    created = client.post(
        "/api/watchlist/targets",
        json={"result_set": "sony_full_data.jsonl", "item_id": "1001"},
        headers=headers,
    ).json()
    target_id = created["target"]["id"]

    paused = client.patch(
        f"/api/watchlist/targets/{target_id}",
        json={"status": "paused"},
        headers=headers,
    )
    resumed = client.patch(
        f"/api/watchlist/targets/{target_id}",
        json={"status": "tracking"},
        headers=headers,
    )

    assert paused.status_code == 200
    assert paused.json()["target"]["status"] == "paused"
    assert resumed.json()["target"]["status"] == "tracking"
    assert len(repository.list_all()) == 1


WEBP = b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"0" * 20


class FakeMediaReader:
    def __init__(self, result=None, error=None):
        self.result = result or {
            "data": WEBP,
            "mime_type": "image/webp",
            "etag": '"' + "a" * 64 + '"',
            "content_hash": "a" * 64,
        }
        self.error = error
        self.calls = []

    async def fetch(self, asset_id):
        self.calls.append(asset_id)
        if self.error:
            raise self.error
        return self.result


def make_proxy_service(*, enabled=True, reader=None):
    return WatchlistService(
        WatchlistSettings(
            _env_file=None, media_proxy_enabled=enabled, targets_file="targets.json"
        ),
        store=FakeStore(),
        media_reader_factory=(lambda: reader) if reader is not None else None,
    )


def use_proxy_service(app, service):
    app.dependency_overrides[watchlist.get_watchlist_service] = lambda: service
    return service


def test_media_proxy_requires_session(watchlist_context):
    client, _, _, _, _ = watchlist_context

    response = client.get("/api/watchlist/media/7")

    assert response.status_code == 401


def test_media_proxy_disabled_returns_503(watchlist_context):
    client, _, _, app, _ = watchlist_context
    use_proxy_service(app, make_proxy_service(enabled=False, reader=FakeMediaReader()))
    login(client)

    response = client.get("/api/watchlist/media/7")

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "media_proxy_disabled"


def test_media_proxy_returns_asset_bytes_with_safe_headers(watchlist_context):
    client, _, _, app, _ = watchlist_context
    use_proxy_service(app, make_proxy_service(reader=FakeMediaReader()))
    login(client)

    response = client.get("/api/watchlist/media/7")

    assert response.status_code == 200
    assert response.content == WEBP
    assert response.headers["content-type"] == "image/webp"
    assert response.headers["etag"] == '"' + "a" * 64 + '"'
    assert response.headers["cache-control"] == "private, max-age=60"
    assert response.headers["content-security-policy"] == "default-src 'none'"
    assert response.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize(
    "error,status_code,code",
    [
        (MediaReadError("媒体资产不存在", status_code=404, code="media_asset_missing"), 404, "media_asset_missing"),
        (MediaReadError("媒体读取失败", status_code=502, code="media_read_failed"), 502, "media_read_failed"),
        (MediaReadError("媒体读取鉴权失败", status_code=502, code="media_read_unauthorized"), 502, "media_read_unauthorized"),
    ],
)
def test_media_proxy_maps_domain_errors(watchlist_context, error, status_code, code):
    client, _, _, app, _ = watchlist_context
    use_proxy_service(app, make_proxy_service(reader=FakeMediaReader(error=error)))
    login(client)

    response = client.get("/api/watchlist/media/7")

    assert response.status_code == status_code
    assert response.json()["detail"]["code"] == code


def test_media_proxy_rejects_non_positive_asset_id(watchlist_context):
    client, _, _, app, _ = watchlist_context
    service = make_proxy_service(reader=None)
    use_proxy_service(app, service)
    login(client)

    response = client.get("/api/watchlist/media/0")

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "invalid_media_id"


def test_media_proxy_rejects_non_integer_asset_id(watchlist_context):
    client, _, _, app, _ = watchlist_context
    use_proxy_service(app, make_proxy_service(reader=FakeMediaReader()))
    login(client)

    response = client.get("/api/watchlist/media/abc")

    assert response.status_code == 422


def test_service_dependency_is_process_singleton():
    watchlist.set_watchlist_service(None)

    assert watchlist.get_watchlist_service() is watchlist.get_watchlist_service()

    watchlist.set_watchlist_service(None)
