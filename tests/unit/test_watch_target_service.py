from __future__ import annotations

import asyncio
import sqlite3

import pytest

from src.infrastructure.persistence.sqlite_watch_target_repository import (
    SqliteWatchTargetRepository,
)
from src.services.watch_target_service import (
    ResolvedSelectionIdentity,
    WatchTargetError,
    WatchTargetService,
)


class FakeIdentityResolver:
    def __init__(self, identity=None, error=None):
        self.identity = identity or ResolvedSelectionIdentity("1", "10")
        self.error = error
        self.calls = []

    async def resolve(self, source_item_id):
        self.calls.append(source_item_id)
        if self.error:
            raise self.error
        return self.identity


def visible_record(item_id="1001"):
    return {
        "商品信息": {
            "商品ID": item_id,
            "商品链接": f"https://www.goofish.com/item?id={item_id}",
            "商品标题": "Sony A7M4",
            "当前售价": "¥10000",
        }
    }


def make_service(tmp_path, *, record=None, resolver=None):
    async def load_result(_result_set, _item_id):
        return visible_record() if record is None else record

    repository = SqliteWatchTargetRepository(str(tmp_path / "app.sqlite3"))
    return WatchTargetService(
        repository=repository,
        identity_resolver=resolver or FakeIdentityResolver(),
        result_loader=load_result,
    ), repository


def test_add_from_result_is_idempotent_and_uses_server_record(tmp_path):
    service, repository = make_service(tmp_path)

    first = asyncio.run(service.add_from_result("sony_full_data.jsonl", "1001"))
    second = asyncio.run(service.add_from_result("sony_full_data.jsonl", "1001"))

    assert first["created"] is True
    assert second["created"] is False
    assert first["target"]["link"] == "https://www.goofish.com/item?id=1001"
    assert len(repository.list_all()) == 1


def test_add_rejects_missing_or_hidden_current_result(tmp_path):
    service, _ = make_service(tmp_path, record=None)

    async def missing(_result_set, _item_id):
        return None

    service.result_loader = missing
    with pytest.raises(WatchTargetError) as excinfo:
        asyncio.run(service.add_from_result("sony_full_data.jsonl", "1001"))

    assert excinfo.value.code == "result_item_not_found"


def test_add_rejects_result_identity_drift(tmp_path):
    service, _ = make_service(tmp_path, record=visible_record("9999"))

    with pytest.raises(WatchTargetError) as excinfo:
        asyncio.run(service.add_from_result("sony_full_data.jsonl", "1001"))

    assert excinfo.value.code == "result_identity_mismatch"


def test_pause_and_resume_preserve_target_identity(tmp_path):
    service, _ = make_service(tmp_path)
    created = asyncio.run(service.add_from_result("sony_full_data.jsonl", "1001"))
    target_id = created["target"]["id"]

    paused = service.set_status(target_id, "paused")["target"]
    resumed = service.set_status(target_id, "tracking")["target"]

    assert paused["status"] == "paused"
    assert resumed["status"] == "tracking"
    assert resumed["source_item_id"] == "1001"


def test_statuses_include_none_without_creating_rows(tmp_path):
    service, repository = make_service(tmp_path)
    asyncio.run(service.add_from_result("sony_full_data.jsonl", "1001"))

    payload = service.statuses(["1001", "1002"])

    assert [item["status"] for item in payload["items"]] == ["tracking", "none"]
    assert len(repository.list_all()) == 1


def test_repository_adds_table_to_existing_database(tmp_path):
    db_path = tmp_path / "existing.sqlite3"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE legacy_marker (id INTEGER PRIMARY KEY)")
        conn.commit()

    repository = SqliteWatchTargetRepository(str(db_path))
    assert repository.list_all() == []

    with sqlite3.connect(db_path) as conn:
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "legacy_marker" in names
    assert "watch_targets" in names

def test_legacy_watchlist_rejects_member_result_namespace(tmp_path):
    service, repository = make_service(tmp_path)
    with pytest.raises(WatchTargetError) as caught:
        asyncio.run(service.add_from_result("__owner_member_task_42_full_data.jsonl", "1001"))
    assert caught.value.status_code == 422
    assert not repository.list_all()
