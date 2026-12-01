"""S2 收尾：本地观测自动回写接线。默认关闭；开启后按空间分批发送并标记投递状态。"""
from __future__ import annotations

import asyncio

from src.infrastructure.persistence.sqlite_connection import init_schema, sqlite_connection
from src.services.watchlist_service import (
    NormalizedDetail,
    SqliteObservationStore,
    WatchTarget,
    WatchlistService,
)
from src.services.watchlist_writeback import ObservationWritebackError

SCHEMA = "observations.v2"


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
        "image_urls": ("https://img.example/1.jpg",),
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


def read_rows(db_path):
    with sqlite_connection(str(db_path)) as conn:
        rows = conn.execute(
            "SELECT * FROM watch_observations ORDER BY id ASC"
        ).fetchall()
    return [dict(row) for row in rows]


class FakeWriter:
    def __init__(self, error=None):
        self.error = error
        self.calls = []

    async def write(self, space_id, rows):
        self.calls.append((space_id, [dict(row) for row in rows]))
        if self.error:
            raise self.error
        return {
            "space_id": int(space_id),
            "accepted": len(rows),
            "created": len(rows),
            "replayed": 0,
            "results": [
                {"index": index, "product_id": int(row["product_id"]),
                 "observation_id": 100 + index, "created": True}
                for index, row in enumerate(rows)
            ],
        }


def make_coordinator(store, writer, batch_size=20):
    from src.services.watchlist_writeback_sync import ObservationWritebackCoordinator

    return ObservationWritebackCoordinator(
        store, writer, batch_size=batch_size
    )


def test_list_pending_returns_only_pending_rows_without_raw_json(tmp_path):
    store = make_store(tmp_path / "test.db")
    store.record(make_target(), make_detail(), run_id="run-1", fetched_at="t1")
    store.record(
        make_target(source_item_id="1002", link="https://www.goofish.com/item?id=1002"),
        make_detail(item_id="1002"),
        run_id="run-1",
        fetched_at="t1",
    )

    pending = store.list_pending()

    assert [row["item_id"] for row in pending] == ["1001", "1002"]
    assert all(row["delivery_state"] == "pending" for row in pending)
    assert all("raw_json" not in row for row in pending)
    assert pending[0]["image_urls"] == ["https://img.example/1.jpg"]
    assert pending[0]["seller"] == {"seller_id": "seller-1", "nickname": "seller"}


def test_mark_delivered_removes_rows_from_pending(tmp_path):
    store = make_store(tmp_path / "test.db")
    store.record(make_target(), make_detail(), run_id="run-1", fetched_at="t1")
    row_id = store.list_pending()[0]["id"]

    assert store.mark_delivered([row_id]) == 1
    assert store.list_pending() == []
    assert read_rows(tmp_path / "test.db")[0]["delivery_state"] == "delivered"


def test_mark_error_keeps_row_pending_and_records_code(tmp_path):
    store = make_store(tmp_path / "test.db")
    store.record(make_target(), make_detail(), run_id="run-1", fetched_at="t1")
    row_id = store.list_pending()[0]["id"]

    assert store.mark_error([row_id], "writeback_failed") == 1

    pending = store.list_pending()
    assert [row["id"] for row in pending] == [row_id]
    assert pending[0]["error_code"] == "writeback_failed"


def test_flush_groups_pending_rows_by_space_and_marks_delivered(tmp_path):
    store = make_store(tmp_path / "test.db")
    store.record(make_target(), make_detail(), run_id="run-1", fetched_at="t1")
    store.record(
        make_target(space_id="2", product_id="20",
                    source_item_id="1002",
                    link="https://www.goofish.com/item?id=1002"),
        make_detail(item_id="1002"),
        run_id="run-1",
        fetched_at="t1",
    )
    writer = FakeWriter()

    summary = asyncio.run(make_coordinator(store, writer).flush())

    assert [call[0] for call in writer.calls] == ["1", "2"]
    assert summary["delivered"] == 2
    assert summary["failed"] == 0
    assert summary["errors"] == []
    assert store.list_pending() == []


def test_flush_persists_remote_observation_ids(tmp_path):
    store = make_store(tmp_path / "test.db")
    store.record(make_target(), make_detail(), run_id="run-1", fetched_at="t1")

    asyncio.run(make_coordinator(store, FakeWriter()).flush())

    row = read_rows(tmp_path / "test.db")[0]
    assert row["delivery_state"] == "delivered"
    assert row["remote_observation_id"] == 100


def test_flush_respects_batch_size(tmp_path):
    store = make_store(tmp_path / "test.db")
    for index in range(5):
        item_id = str(2000 + index)
        store.record(
            make_target(source_item_id=item_id,
                        link=f"https://www.goofish.com/item?id={item_id}"),
            make_detail(item_id=item_id),
            run_id="run-1",
            fetched_at="t1",
        )
    writer = FakeWriter()

    summary = asyncio.run(make_coordinator(store, writer, batch_size=2).flush())

    assert [len(call[1]) for call in writer.calls] == [2, 2, 1]
    assert summary["delivered"] == 5
    assert store.list_pending() == []


def test_flush_failure_keeps_rows_pending_and_reports_error(tmp_path):
    store = make_store(tmp_path / "test.db")
    store.record(make_target(), make_detail(), run_id="run-1", fetched_at="t1")
    writer = FakeWriter(
        error=ObservationWritebackError(
            "观测回写返回 HTTP 502", status_code=502, code="writeback_failed"
        )
    )

    summary = asyncio.run(make_coordinator(store, writer).flush())

    assert summary["delivered"] == 0
    assert summary["failed"] == 1
    assert summary["errors"][0]["space_id"] == "1"
    assert summary["errors"][0]["code"] == "writeback_failed"
    pending = store.list_pending()
    assert len(pending) == 1
    assert pending[0]["error_code"] == "writeback_failed"


def test_flush_continues_other_spaces_after_one_space_fails(tmp_path):
    store = make_store(tmp_path / "test.db")
    store.record(make_target(), make_detail(), run_id="run-1", fetched_at="t1")
    store.record(
        make_target(space_id="2", product_id="20",
                    source_item_id="1002",
                    link="https://www.goofish.com/item?id=1002"),
        make_detail(item_id="1002"),
        run_id="run-1",
        fetched_at="t1",
    )
    writer = FakeWriter(
        error=ObservationWritebackError(
            "观测回写返回 HTTP 502", status_code=502, code="writeback_failed"
        )
    )

    summary = asyncio.run(make_coordinator(store, writer).flush())

    assert [call[0] for call in writer.calls] == ["1", "2"]
    assert summary["failed"] == 2
    assert {row["space_id"] for row in store.list_pending()} == {"1", "2"}


def test_flush_skips_rows_already_delivered(tmp_path):
    store = make_store(tmp_path / "test.db")
    store.record(make_target(), make_detail(), run_id="run-1", fetched_at="t1")
    store.record(
        make_target(source_item_id="1002",
                    link="https://www.goofish.com/item?id=1002"),
        make_detail(item_id="1002"),
        run_id="run-1",
        fetched_at="t1",
    )
    delivered_id = store.list_pending()[0]["id"]
    store.mark_delivered([delivered_id])
    writer = FakeWriter()

    summary = asyncio.run(make_coordinator(store, writer).flush())

    assert [len(call[1]) for call in writer.calls] == [1]
    assert writer.calls[0][1][0]["item_id"] == "1002"
    assert summary["delivered"] == 1


def test_flush_returns_zero_when_nothing_pending(tmp_path):
    store = make_store(tmp_path / "test.db")
    writer = FakeWriter()

    summary = asyncio.run(make_coordinator(store, writer).flush())

    assert writer.calls == []
    assert summary == {
        "attempted": 0,
        "delivered": 0,
        "failed": 0,
        "spaces": 0,
        "errors": [],
    }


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
            "attempted": 1, "delivered": 1, "failed": 0,
            "spaces": 1, "errors": [],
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


def test_run_once_flushes_pending_observations_when_enabled():
    coordinator = FakeCoordinator()
    service = WatchlistService(
        make_service_settings(writeback_enabled=True),
        store=FakeStore(),
        runner_factory=lambda: FakeRunner(make_run_report()),
        writeback_factory=lambda: coordinator,
    )

    report = asyncio.run(service.run_once())

    assert coordinator.calls == 1
    assert report["writeback"] == coordinator.result


def test_run_once_does_not_flush_when_writeback_disabled():
    calls = []

    def factory():
        calls.append(1)
        return FakeCoordinator()

    service = WatchlistService(
        make_service_settings(writeback_enabled=False),
        store=FakeStore(),
        runner_factory=lambda: FakeRunner(make_run_report()),
        writeback_factory=factory,
    )

    report = asyncio.run(service.run_once())

    assert calls == []
    assert "writeback" not in report


def test_writeback_failure_does_not_fail_the_collection_run():
    coordinator = FakeCoordinator(error=RuntimeError("boom"))
    service = WatchlistService(
        make_service_settings(writeback_enabled=True),
        store=FakeStore(),
        runner_factory=lambda: FakeRunner(make_run_report()),
        writeback_factory=lambda: coordinator,
    )

    report = asyncio.run(service.run_once())

    assert report["inserted"] == 1
    assert report["writeback"]["delivered"] == 0
    assert report["writeback"]["errors"][0]["code"] == "writeback_failed"
    assert "boom" not in str(report["writeback"])