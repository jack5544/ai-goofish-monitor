"""S3b1：控制台自动下载 watchlist 图片并写入本地交接队列。

默认关闭（`WATCHLIST_MEDIA_WRITEBACK_ENABLED=false`）。开启后只处理已回写成功
且拿到自研 observation_id 的观测；单张图片失败只影响该图片，不改变采集结果。
"""
from __future__ import annotations

import asyncio

import httpx
import pytest

from src.infrastructure.persistence.sqlite_connection import init_schema, sqlite_connection
from src.services.watchlist_media import MediaWritebackError
from src.services.watchlist_media_sync import (
    MediaDownloadError,
    MediaDownloader,
    MediaWritebackCoordinator,
)
from src.services.watchlist_service import (
    NormalizedDetail,
    SqliteObservationStore,
    WatchTarget,
    WatchlistService,
)

TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xfc\xcf"
    b"\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)
MEDIA_HASH = "a" * 64


def make_target(**overrides):
    payload = {
        "space_id": "1",
        "product_id": "10",
        "source_item_id": "1001",
        "link": "https://www.goofish.com/item?id=1001",
    }
    payload.update(overrides)
    return WatchTarget(**payload)


def make_detail(**overrides):
    payload = {
        "item_id": "1001",
        "title": "Sony A7M4",
        "price_raw": "¥10000",
        "price_amount": 10000.0,
        "source_status": "active",
        "image_urls": ("https://img.alicdn.com/a.png",),
        "seller": {"seller_id": "seller-1", "nickname": "seller"},
        "description": "body only",
        "observed_at": "2026-11-08T10:00:00+08:00",
    }
    payload.update(overrides)
    return NormalizedDetail(**payload)


def make_store(db_path):
    with sqlite_connection(str(db_path)) as conn:
        init_schema(conn)
    return SqliteObservationStore(str(db_path))


def seed_delivered(store, *, image_urls=("https://img.alicdn.com/a.png",), remote_id=501):
    store.record(make_target(), make_detail(image_urls=image_urls), run_id="run-1", fetched_at="t1")
    row_id = store.list_pending()[0]["id"]
    store.mark_delivered([row_id], remote_observation_ids=[remote_id])
    return row_id


def read_media(db_path):
    with sqlite_connection(str(db_path)) as conn:
        rows = conn.execute("SELECT * FROM watch_media_items ORDER BY id ASC").fetchall()
    return [dict(row) for row in rows]


class FakeTransport(httpx.MockTransport):
    def __init__(self, status_code=200, content=TINY_PNG, error=None, headers=None):
        self.calls = []
        self.status_code = status_code
        self.content = content
        self.error = error
        self.headers = headers

        def handle(request):
            self.calls.append(request)
            if self.error:
                raise self.error
            return httpx.Response(self.status_code, content=self.content, headers=self.headers)

        super().__init__(handle)


def make_downloader(transport, **overrides):
    return MediaDownloader(transport=transport, **overrides)


# ---- 下载器 -------------------------------------------------------------


@pytest.mark.asyncio
async def test_download_returns_bytes_and_sniffed_mime():
    transport = FakeTransport()
    data, mime = await make_downloader(transport).download(
        "https://img.alicdn.com/imgextra/a.png"
    )

    assert data == TINY_PNG
    assert mime == "image/png"
    assert str(transport.calls[0].url) == "https://img.alicdn.com/imgextra/a.png"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "source_url,expected",
    [
        ("//img.alicdn.com/a.png", "https://img.alicdn.com/a.png"),
        ("http://img.alicdn.com/a.png", "https://img.alicdn.com/a.png"),
    ],
)
async def test_download_normalizes_source_url(source_url, expected):
    transport = FakeTransport()
    await make_downloader(transport).download(source_url)

    assert str(transport.calls[0].url) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "source_url",
    [
        "https://example.com/a.png",
        "https://alicdn.com/a.png",
        "https://img.alicdn.com.evil.com/a.png",
        "https://user:pass@img.alicdn.com/a.png",
        "https://img.alicdn.com:8443/a.png",
        "https://img.alicdn.com/a.png#frag",
        "ftp://img.alicdn.com/a.png",
    ],
)
async def test_download_rejects_untrusted_url_before_request(source_url):
    transport = FakeTransport()
    with pytest.raises(MediaDownloadError) as raised:
        await make_downloader(transport).download(source_url)

    assert raised.value.code == "media_url_rejected"
    assert transport.calls == []


@pytest.mark.asyncio
async def test_download_does_not_follow_redirects():
    transport = FakeTransport(status_code=302, content=b"")
    with pytest.raises(MediaDownloadError) as raised:
        await make_downloader(transport).download("https://img.alicdn.com/a.png")

    assert raised.value.code == "media_download_http"
    assert len(transport.calls) == 1


@pytest.mark.asyncio
async def test_download_rejects_non_200():
    transport = FakeTransport(status_code=404, content=b"")
    with pytest.raises(MediaDownloadError) as raised:
        await make_downloader(transport).download("https://img.alicdn.com/a.png")

    assert raised.value.code == "media_download_http"


@pytest.mark.parametrize("status", [420, 429])
@pytest.mark.asyncio
async def test_download_maps_throttle_status(status):
    transport = FakeTransport(status_code=status, content=b"")
    with pytest.raises(MediaDownloadError) as raised:
        await make_downloader(transport).download("https://img.alicdn.com/a.png")

    assert raised.value.code == "media_download_throttled"


@pytest.mark.asyncio
async def test_download_maps_timeout():
    transport = FakeTransport(error=httpx.ReadTimeout("slow"))
    with pytest.raises(MediaDownloadError) as raised:
        await make_downloader(transport).download("https://img.alicdn.com/a.png")

    assert raised.value.code == "media_download_timeout"


@pytest.mark.asyncio
async def test_download_maps_connection_failure():
    transport = FakeTransport(error=httpx.ConnectError("offline"))
    with pytest.raises(MediaDownloadError) as raised:
        await make_downloader(transport).download("https://img.alicdn.com/a.png")

    assert raised.value.code == "media_download_failed"


@pytest.mark.asyncio
async def test_download_rejects_body_over_limit():
    transport = FakeTransport()
    with pytest.raises(MediaDownloadError) as raised:
        await make_downloader(transport, max_image_bytes=10).download(
            "https://img.alicdn.com/a.png"
        )

    assert raised.value.code == "media_download_too_large"


@pytest.mark.asyncio
async def test_download_rejects_declared_content_length_over_limit():
    transport = FakeTransport(headers={"content-length": str(len(TINY_PNG))})
    with pytest.raises(MediaDownloadError) as raised:
        await make_downloader(transport, max_image_bytes=10).download(
            "https://img.alicdn.com/a.png"
        )

    assert raised.value.code == "media_download_too_large"


@pytest.mark.asyncio
async def test_download_rejects_unknown_signature():
    transport = FakeTransport(content=b"<html>not an image</html>")
    with pytest.raises(MediaDownloadError) as raised:
        await make_downloader(transport).download("https://img.alicdn.com/a.png")

    assert raised.value.code == "media_download_rejected"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "content,mime",
    [
        (b"\xff\xd8\xff\xe0" + b"0" * 20, "image/jpeg"),
        (b"GIF89a" + b"0" * 20, "image/gif"),
        (b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"0" * 20, "image/webp"),
    ],
)
async def test_download_sniffs_supported_mime(content, mime):
    transport = FakeTransport(content=content)
    data, detected = await make_downloader(transport).download(
        "https://img.alicdn.com/a.png"
    )

    assert data == content
    assert detected == mime


# ---- 本地队列 -----------------------------------------------------------


def test_mark_delivered_persists_remote_observation_id(tmp_path):
    store = make_store(tmp_path / "test.db")
    store.record(make_target(), make_detail(), run_id="run-1", fetched_at="t1")
    row_id = store.list_pending()[0]["id"]

    assert store.mark_delivered([row_id], remote_observation_ids=[501]) == 1

    with sqlite_connection(str(tmp_path / "test.db")) as conn:
        row = conn.execute(
            "SELECT delivery_state, remote_observation_id FROM watch_observations"
        ).fetchone()
    assert dict(row) == {"delivery_state": "delivered", "remote_observation_id": 501}


def test_mark_delivered_rejects_mismatched_remote_ids(tmp_path):
    store = make_store(tmp_path / "test.db")
    store.record(make_target(), make_detail(), run_id="run-1", fetched_at="t1")
    row_id = store.list_pending()[0]["id"]

    with pytest.raises(ValueError):
        store.mark_delivered([row_id], remote_observation_ids=[1, 2])


def test_enqueue_media_ready_only_uses_delivered_rows_with_remote_ids(tmp_path):
    store = make_store(tmp_path / "test.db")
    store.record(
        make_target(source_item_id="1002", link="https://www.goofish.com/item?id=1002"),
        make_detail(item_id="1002"),
        run_id="run-1",
        fetched_at="t1",
    )
    pending_id = store.list_pending()[0]["id"]
    store.mark_delivered([pending_id])

    assert store.enqueue_media_ready() == 0
    assert read_media(tmp_path / "test.db") == []

    row_id = seed_delivered(store)
    assert row_id != pending_id

    assert store.enqueue_media_ready() == 1
    rows = read_media(tmp_path / "test.db")
    assert [(r["space_id"], r["product_id"], r["observation_id"], r["position"]) for r in rows] == [
        ("1", 10, 501, 0)
    ]
    assert rows[0]["source_url"] == "https://img.alicdn.com/a.png"
    assert rows[0]["status"] == "pending"
    assert rows[0]["attempts"] == 0


def test_enqueue_media_ready_is_idempotent(tmp_path):
    store = make_store(tmp_path / "test.db")
    seed_delivered(store)

    assert store.enqueue_media_ready() == 1
    assert store.enqueue_media_ready() == 0
    assert len(read_media(tmp_path / "test.db")) == 1


def test_enqueue_media_ready_caps_positions_and_skips_blank_urls(tmp_path):
    store = make_store(tmp_path / "test.db")
    urls = [f"https://img.alicdn.com/{index}.png" for index in range(30)]
    urls.insert(2, "  ")
    urls.append("https://img.alicdn.com/overflow.png")
    seed_delivered(store, image_urls=tuple(urls))

    assert store.enqueue_media_ready() == 29

    rows = read_media(tmp_path / "test.db")
    assert [(row["position"], row["source_url"]) for row in rows] == [
        (index, url)
        for index, url in enumerate(urls[:30])
        if url.strip()
    ]


def test_enqueue_media_ready_ignores_non_numeric_remote_ids(tmp_path):
    store = make_store(tmp_path / "test.db")
    store.record(make_target(), make_detail(), run_id="run-1", fetched_at="t1")
    row_id = store.list_pending()[0]["id"]
    with sqlite_connection(str(tmp_path / "test.db")) as conn:
        conn.execute(
            "UPDATE watch_observations SET delivery_state = 'delivered',"
            " remote_observation_id = 0 WHERE id = ?",
            (row_id,),
        )
        conn.commit()

    assert store.enqueue_media_ready() == 0


def test_list_pending_media_returns_oldest_first(tmp_path):
    store = make_store(tmp_path / "test.db")
    seed_delivered(store, image_urls=("https://img.alicdn.com/a.png", "https://img.alicdn.com/b.png"))
    store.enqueue_media_ready()

    rows = store.list_pending_media(limit=5)

    assert [row["position"] for row in rows] == [0, 1]


def test_mark_media_delivered_sets_asset_fields(tmp_path):
    store = make_store(tmp_path / "test.db")
    seed_delivered(store)
    store.enqueue_media_ready()
    media_id = store.list_pending_media()[0]["id"]

    assert store.mark_media_delivered(media_id, asset_id=7, content_hash=MEDIA_HASH) == 1

    row = read_media(tmp_path / "test.db")[0]
    assert row["status"] == "delivered"
    assert row["asset_id"] == 7
    assert row["content_hash"] == MEDIA_HASH
    assert row["error_code"] is None
    assert store.list_pending_media() == []


def test_mark_media_failed_retries_until_max_attempts(tmp_path):
    store = make_store(tmp_path / "test.db")
    seed_delivered(store)
    store.enqueue_media_ready()
    media_id = store.list_pending_media()[0]["id"]

    assert store.mark_media_failed(media_id, "media_download_http", max_attempts=3) == 1
    assert read_media(tmp_path / "test.db")[0]["status"] == "pending"
    assert read_media(tmp_path / "test.db")[0]["attempts"] == 1

    store.mark_media_failed(media_id, "media_download_http", max_attempts=3)
    assert read_media(tmp_path / "test.db")[0]["status"] == "pending"

    store.mark_media_failed(media_id, "media_download_http", max_attempts=3)
    row = read_media(tmp_path / "test.db")[0]
    assert row["status"] == "failed"
    assert row["attempts"] == 3
    assert row["error_code"] == "media_download_http"
    assert store.list_pending_media() == []


def test_defer_media_keeps_pending_without_consuming_attempt(tmp_path):
    store = make_store(tmp_path / "test.db")
    seed_delivered(store)
    store.enqueue_media_ready()
    media_id = store.list_pending_media()[0]["id"]

    assert store.defer_media(media_id, "media_writeback_unauthorized") == 1

    row = read_media(tmp_path / "test.db")[0]
    assert row["status"] == "pending"
    assert row["attempts"] == 0
    assert row["error_code"] == "media_writeback_unauthorized"


# ---- 协调器 -------------------------------------------------------------


class FakeDownloader:
    def __init__(self, data=TINY_PNG, mime="image/png", error=None):
        self.data = data
        self.mime = mime
        self.error = error
        self.calls = []

    async def download(self, source_url):
        self.calls.append(source_url)
        if self.error:
            raise self.error
        return self.data, self.mime


class FakeMediaWriter:
    def __init__(self, error=None):
        self.error = error
        self.calls = []

    async def write(self, space_id, **kwargs):
        self.calls.append((space_id, kwargs))
        if self.error:
            raise self.error
        return {
            "space_id": int(space_id),
            "product_id": kwargs["product_id"],
            "observation_id": kwargs["observation_id"],
            "position": kwargs["position"],
            "asset_id": 7,
            "content_hash": MEDIA_HASH,
            "mime_type": "image/webp",
            "size_bytes": 1,
            "deduplicated": False,
        }


def make_coordinator(store, writer, downloader, **overrides):
    return MediaWritebackCoordinator(store, writer, downloader, **overrides)


def test_flush_downloads_uploads_and_marks_delivered(tmp_path):
    db_path = tmp_path / "test.db"
    store = make_store(db_path)
    seed_delivered(store)
    writer = FakeMediaWriter()
    downloader = FakeDownloader()

    summary = asyncio.run(make_coordinator(store, writer, downloader).flush())

    assert downloader.calls == ["https://img.alicdn.com/a.png"]
    assert writer.calls[0][0] == "1"
    kwargs = writer.calls[0][1]
    assert (kwargs["product_id"], kwargs["observation_id"], kwargs["position"]) == (10, 501, 0)
    assert kwargs["source_url"] == "https://img.alicdn.com/a.png"
    assert kwargs["data"] == TINY_PNG
    assert kwargs["mime_type"] == "image/png"
    assert summary == {
        "enqueued": 1,
        "attempted": 1,
        "delivered": 1,
        "failed": 0,
        "errors": [],
    }
    row = read_media(db_path)[0]
    assert row["status"] == "delivered"
    assert row["asset_id"] == 7


def test_flush_isolates_download_failure_and_continues(tmp_path):
    db_path = tmp_path / "test.db"
    store = make_store(db_path)
    seed_delivered(
        store,
        image_urls=("https://img.alicdn.com/a.png", "https://img.alicdn.com/b.png"),
    )
    writer = FakeMediaWriter()

    class FlakyDownloader(FakeDownloader):
        async def download(self, source_url):
            self.calls.append(source_url)
            if source_url.endswith("a.png"):
                raise MediaDownloadError("下载失败", code="media_download_http")
            return self.data, self.mime

    summary = asyncio.run(make_coordinator(store, writer, FlakyDownloader()).flush())

    assert summary["attempted"] == 2
    assert summary["delivered"] == 1
    assert summary["failed"] == 1
    assert summary["errors"] == [
        {
            "space_id": "1",
            "product_id": 10,
            "observation_id": 501,
            "position": 0,
            "code": "media_download_http",
            "message": "下载失败",
        }
    ]
    rows = read_media(db_path)
    assert [row["status"] for row in rows] == ["pending", "delivered"]
    assert rows[0]["attempts"] == 1


def test_flush_marks_writer_rejection_against_single_image(tmp_path):
    db_path = tmp_path / "test.db"
    store = make_store(db_path)
    seed_delivered(store)
    writer = FakeMediaWriter(
        error=MediaWritebackError("媒体交接返回 HTTP 422", code="media_rejected")
    )

    summary = asyncio.run(make_coordinator(store, writer, FakeDownloader()).flush())

    assert summary["failed"] == 1
    row = read_media(db_path)[0]
    assert row["status"] == "pending"
    assert row["attempts"] == 1
    assert row["error_code"] == "media_rejected"


def test_flush_aborts_on_systemic_auth_failure_without_consuming_attempts(tmp_path):
    db_path = tmp_path / "test.db"
    store = make_store(db_path)
    seed_delivered(
        store,
        image_urls=("https://img.alicdn.com/a.png", "https://img.alicdn.com/b.png"),
    )
    writer = FakeMediaWriter(
        error=MediaWritebackError(
            "媒体交接返回 HTTP 401", status_code=401, code="media_writeback_unauthorized"
        )
    )

    summary = asyncio.run(make_coordinator(store, writer, FakeDownloader()).flush())

    assert len(writer.calls) == 1
    assert summary["failed"] == 0
    assert summary["errors"][0]["code"] == "media_writeback_unauthorized"
    rows = read_media(db_path)
    assert all(row["status"] == "pending" for row in rows)
    assert all(row["attempts"] == 0 for row in rows)


def test_flush_defers_on_throttled_download_without_consuming_attempts(tmp_path):
    db_path = tmp_path / "test.db"
    store = make_store(db_path)
    seed_delivered(
        store,
        image_urls=("https://img.alicdn.com/a.png", "https://img.alicdn.com/b.png"),
    )

    class ThrottledDownloader(FakeDownloader):
        async def download(self, source_url):
            self.calls.append(source_url)
            raise MediaDownloadError("图片下载被限流", code="media_download_throttled")

    downloader = ThrottledDownloader()
    summary = asyncio.run(make_coordinator(store, FakeMediaWriter(), downloader).flush())

    assert downloader.calls == ["https://img.alicdn.com/a.png"]
    assert summary["failed"] == 0
    assert summary["attempted"] == 0
    assert summary["errors"] == [
        {
            "space_id": "1",
            "product_id": 10,
            "observation_id": 501,
            "position": 0,
            "code": "media_download_throttled",
            "message": "图片下载被限流",
        }
    ]
    rows = read_media(db_path)
    assert all(row["status"] == "pending" for row in rows)
    assert all(row["attempts"] == 0 for row in rows)
    assert rows[0]["error_code"] == "media_download_throttled"


def test_flush_paces_between_images(tmp_path):
    store = make_store(tmp_path / "test.db")
    seed_delivered(
        store,
        image_urls=(
            "https://img.alicdn.com/a.png",
            "https://img.alicdn.com/b.png",
            "https://img.alicdn.com/c.png",
        ),
    )
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    coordinator = make_coordinator(
        store, FakeMediaWriter(), FakeDownloader(), delay_seconds=3.0, sleep=fake_sleep
    )
    summary = asyncio.run(coordinator.flush())

    assert summary["delivered"] == 3
    assert sleeps == [3.0, 3.0]


def test_flush_does_not_pace_single_image(tmp_path):
    store = make_store(tmp_path / "test.db")
    seed_delivered(store)
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    coordinator = make_coordinator(
        store, FakeMediaWriter(), FakeDownloader(), delay_seconds=3.0, sleep=fake_sleep
    )
    asyncio.run(coordinator.flush())

    assert sleeps == []


def test_flush_reports_zero_when_nothing_queued(tmp_path):
    store = make_store(tmp_path / "test.db")
    writer = FakeMediaWriter()
    downloader = FakeDownloader()

    summary = asyncio.run(make_coordinator(store, writer, downloader).flush())

    assert downloader.calls == []
    assert writer.calls == []
    assert summary == {
        "enqueued": 0,
        "attempted": 0,
        "delivered": 0,
        "failed": 0,
        "errors": [],
    }


# ---- 服务接线 -----------------------------------------------------------


class FakeRunner:
    def __init__(self, report):
        self.report = report
        self.calls = 0

    async def run_once(self):
        self.calls += 1
        return self.report


class FakeCoordinator:
    def __init__(self, result=None, error=None):
        self.result = result or {
            "enqueued": 1, "attempted": 1, "delivered": 1,
            "failed": 0, "errors": [],
        }
        self.error = error
        self.calls = 0

    async def flush(self):
        self.calls += 1
        if self.error:
            raise self.error
        return self.result


class FakeStore:
    def __init__(self):
        self.rows = []

    def list_recent(self, limit=50):
        return self.rows[:limit]


def make_service_settings(**overrides):
    from src.infrastructure.config.settings import WatchlistSettings

    payload = {"enabled": True, "targets_file": "targets.json"}
    payload.update(overrides)
    return WatchlistSettings(**payload)


def make_run_report():
    from src.services.watchlist_service import RunReport

    return RunReport(
        run_id="run-1",
        started_at="2026-11-08T10:00:00+08:00",
        finished_at="2026-11-08T10:00:05+08:00",
        fetched=1,
        inserted=1,
    )


def test_run_once_flushes_media_after_writeback_when_enabled():
    order = []
    writeback = FakeCoordinator()
    writeback.flush = lambda: _record(order, "writeback", writeback.result)
    media = FakeCoordinator(result={"enqueued": 1, "attempted": 1, "delivered": 1,
                                    "failed": 0, "errors": []})
    media.flush = lambda: _record(order, "media", media.result)
    service = WatchlistService(
        make_service_settings(writeback_enabled=True, media_writeback_enabled=True),
        store=FakeStore(),
        runner_factory=lambda: FakeRunner(make_run_report()),
        writeback_factory=lambda: writeback,
        media_factory=lambda: media,
    )

    report = asyncio.run(service.run_once())

    assert order == ["writeback", "media"]
    assert report["media"] == media.result


async def _record(order, name, result):
    order.append(name)
    return result


def test_run_once_does_not_flush_media_when_disabled():
    calls = []

    def factory():
        calls.append(1)
        return FakeCoordinator()

    service = WatchlistService(
        make_service_settings(media_writeback_enabled=False),
        store=FakeStore(),
        runner_factory=lambda: FakeRunner(make_run_report()),
        media_factory=factory,
    )

    report = asyncio.run(service.run_once())

    assert calls == []
    assert "media" not in report


def test_media_failure_does_not_fail_the_collection_run():
    media = FakeCoordinator(error=RuntimeError("boom"))
    service = WatchlistService(
        make_service_settings(media_writeback_enabled=True),
        store=FakeStore(),
        runner_factory=lambda: FakeRunner(make_run_report()),
        media_factory=lambda: media,
    )

    report = asyncio.run(service.run_once())

    assert report["inserted"] == 1
    assert report["media"]["delivered"] == 0
    assert report["media"]["errors"][0]["code"] == "media_writeback_failed"
    assert "boom" not in str(report["media"])


def test_status_exposes_media_settings():
    service = WatchlistService(
        make_service_settings(
            media_writeback_enabled=True,
            media_max_items=5,
            media_max_attempts=2,
        ),
        store=FakeStore(),
    )

    status = service.status()

    assert status["media_writeback_enabled"] is True
    assert status["media_max_items"] == 5
    assert status["media_max_attempts"] == 2
    assert status["media_item_delay_seconds"] == 10.0


def test_build_media_uses_configured_item_delay():
    service = WatchlistService(
        make_service_settings(
            media_writeback_enabled=True, media_item_delay_seconds=4.0
        ),
        store=FakeStore(),
    )

    coordinator = service._build_media()

    assert coordinator.delay_seconds == 4.0