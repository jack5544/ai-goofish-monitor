from __future__ import annotations

from src.infrastructure.persistence.sqlite_connection import init_schema, sqlite_connection
from src.services.watchlist_service import (
    NormalizedDetail,
    SqliteObservationStore,
    WatchTarget,
    compute_fact_hash,
)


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


def test_record_inserts_observation_with_fact_hash(tmp_path):
    store = make_store(tmp_path / "test.db")

    inserted = store.record(
        make_target(),
        make_detail(),
        run_id="run-1",
        fetched_at="2026-11-08T10:00:01+08:00",
    )

    assert inserted is True
    rows = read_rows(tmp_path / "test.db")
    assert len(rows) == 1
    row = rows[0]
    assert row["space_id"] == "1"
    assert row["item_id"] == "1001"
    assert row["source_status"] == "active"
    assert row["fact_hash"] == compute_fact_hash(make_detail())
    assert row["delivery_state"] == "pending"
    assert row["run_id"] == "run-1"
    assert row["observed_at"] == "2026-11-08T10:00:00+08:00"
    assert row["fetched_at"] == "2026-11-08T10:00:01+08:00"


def test_record_is_idempotent_for_same_fact_hash(tmp_path):
    store = make_store(tmp_path / "test.db")
    target = make_target()

    first = store.record(target, make_detail(), run_id="run-1", fetched_at="t1")
    second = store.record(target, make_detail(), run_id="run-2", fetched_at="t2")

    assert first is True
    assert second is False
    assert len(read_rows(tmp_path / "test.db")) == 1


def test_record_keeps_history_when_price_changes(tmp_path):
    store = make_store(tmp_path / "test.db")
    target = make_target()

    store.record(target, make_detail(), run_id="run-1", fetched_at="t1")
    inserted = store.record(
        target,
        make_detail(price_raw="¥9000", price_amount=9000.0),
        run_id="run-2",
        fetched_at="t2",
    )

    assert inserted is True
    rows = read_rows(tmp_path / "test.db")
    assert [row["price_amount"] for row in rows] == [10000.0, 9000.0]


def test_record_scopes_idempotency_by_space_and_item(tmp_path):
    store = make_store(tmp_path / "test.db")

    store.record(make_target(), make_detail(), run_id="run-1", fetched_at="t1")
    inserted = store.record(
        make_target(space_id="2", product_id="20"),
        make_detail(),
        run_id="run-1",
        fetched_at="t1",
    )

    assert inserted is True
    assert len(read_rows(tmp_path / "test.db")) == 2


def test_record_preserves_unknown_status_and_image_payload(tmp_path):
    store = make_store(tmp_path / "test.db")

    store.record(
        make_target(),
        make_detail(source_status="unknown", image_urls=()),
        run_id="run-1",
        fetched_at="t1",
    )

    row = read_rows(tmp_path / "test.db")[0]
    assert row["source_status"] == "unknown"
    assert row["image_urls_json"] == "[]"
    assert row["price_amount"] == 10000.0


def test_list_recent_returns_rows_newest_first(tmp_path):
    store = make_store(tmp_path / "test.db")

    store.record(make_target(), make_detail(), run_id="run-1", fetched_at="t1")
    store.record(
        make_target(source_item_id="1002", product_id="11", link="https://www.goofish.com/item?id=1002"),
        make_detail(item_id="1002", title="Leica Q2"),
        run_id="run-2",
        fetched_at="t2",
    )

    rows = store.list_recent(limit=10)

    assert [row["item_id"] for row in rows] == ["1002", "1001"]
    assert rows[0]["title"] == "Leica Q2"
    assert rows[0]["delivery_state"] == "pending"
    assert store.list_recent(limit=1)[0]["item_id"] == "1002"