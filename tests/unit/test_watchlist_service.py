from __future__ import annotations

import asyncio
import json

import pytest

from src.infrastructure.config.settings import WatchlistSettings
from src.infrastructure.persistence.sqlite_watch_target_repository import SqliteWatchTargetRepository
from src.services.watchlist_service import (
    DetailParseError,
    WatchlistService,
    SqliteWatchTargetSource,
    WatchlistValidationError,
    compute_fact_hash,
    parse_detail_payload,
    parse_watch_target,
    resolve_account_state_file,
)


def target_payload(**overrides):
    payload = {
        "space_id": "1",
        "product_id": "10",
        "source_item_id": "1001",
        "link": "https://www.goofish.com/item?id=1001",
        "disposition": "tracking",
    }
    payload.update(overrides)
    return payload


def detail_payload(**overrides):
    item = {
        "itemId": "1001",
        "title": "Sony A7M4",
        "soldPrice": "¥10000",
        "imageInfos": [{"url": "https://img.example/1.jpg"}, {"url": "https://img.example/2.jpg"}],
        "desc": "body only",
        "wantCnt": 3,
        "browseCnt": 100,
        "itemStatus": "active",
    }
    seller = {
        "sellerId": "seller-1",
        "nick": "seller",
        "userRegDay": 100,
        "zhimaLevelInfo": {"levelName": "极好"},
    }
    item.update(overrides.pop("item", {}))
    seller.update(overrides.pop("seller", {}))
    payload = {"data": {"itemDO": item, "sellerDO": seller}}
    payload.update(overrides)
    return payload


def test_parse_watch_target_rejects_missing_platform_id():
    with pytest.raises(WatchlistValidationError):
        parse_watch_target(target_payload(source_item_id=""))


def test_parse_watch_target_rejects_link_without_matching_id():
    with pytest.raises(WatchlistValidationError):
        parse_watch_target(target_payload(link="https://www.goofish.com/item?id=999"))


def test_parse_watch_target_accepts_link_with_extra_query():
    parsed = parse_watch_target(
        target_payload(link="https://www.goofish.com/item?spm=abc&id=1001")
    )

    assert parsed.source_item_id == "1001"
    assert parsed.space_id == "1"


def test_fact_hash_is_stable_regardless_of_key_order():
    first = compute_fact_hash({"item_id": "1001", "title": "A", "price_raw": "¥10"})
    second = compute_fact_hash({"price_raw": "¥10", "title": "A", "item_id": "1001"})

    assert first == second
    assert len(first) == 64


def test_fact_hash_changes_when_price_changes():
    first = compute_fact_hash({"item_id": "1001", "title": "A", "price_raw": "¥10"})
    second = compute_fact_hash({"item_id": "1001", "title": "A", "price_raw": "¥11"})

    assert first != second


def test_parse_detail_payload_maps_active_status_and_images():
    detail = parse_detail_payload(
        detail_payload(),
        parse_watch_target(target_payload()),
        observed_at="2026-11-08T10:00:00+08:00",
    )

    assert detail.item_id == "1001"
    assert detail.title == "Sony A7M4"
    assert detail.source_status == "active"
    assert detail.image_urls == ("https://img.example/1.jpg", "https://img.example/2.jpg")
    assert detail.seller["seller_id"] == "seller-1"


def test_parse_detail_payload_maps_online_status_text_to_active():
    detail = parse_detail_payload(
        detail_payload(item={"itemStatus": 0, "itemStatusStr": "在线"}),
        parse_watch_target(target_payload()),
        observed_at="2026-11-08T10:00:00+08:00",
    )

    assert detail.source_status == "active"


def test_parse_detail_payload_marks_missing_status_unknown():
    detail = parse_detail_payload(
        detail_payload(item={"itemStatus": None}),
        parse_watch_target(target_payload()),
        observed_at="2026-11-08T10:00:00+08:00",
    )

    assert detail.source_status == "unknown"


def test_parse_detail_payload_rejects_item_id_mismatch():
    with pytest.raises(DetailParseError):
        parse_detail_payload(
            detail_payload(item={"itemId": "9999"}),
            parse_watch_target(target_payload()),
            observed_at="2026-11-08T10:00:00+08:00",
        )


def test_parse_detail_payload_rejects_payload_without_item_data():
    with pytest.raises(DetailParseError):
        parse_detail_payload(
            {"data": {}},
            parse_watch_target(target_payload()),
            observed_at="2026-11-08T10:00:00+08:00",
        )


def test_resolve_account_state_prefers_existing_configured_file(tmp_path):
    configured = tmp_path / "configured.json"
    configured.write_text("{}", encoding="utf-8")

    resolved = resolve_account_state_file(
        str(configured), str(tmp_path / "accounts")
    )

    assert resolved == str(configured)


def test_resolve_account_state_skips_non_storage_json_files(tmp_path):
    accounts = tmp_path / "accounts"
    accounts.mkdir()
    (accounts / "a-task-failure-guard.json").write_text("{}", encoding="utf-8")
    state = accounts / "b-user.json"
    state.write_text(json.dumps({"cookies": [], "origins": []}), encoding="utf-8")

    resolved = resolve_account_state_file(
        str(tmp_path / "missing.json"), str(accounts)
    )

    assert resolved == str(state)


def test_resolve_account_state_falls_back_to_configured_path(tmp_path):
    configured = tmp_path / "missing.json"

    resolved = resolve_account_state_file(
        str(configured), str(tmp_path / "empty")
    )

    assert resolved == str(configured)


def test_default_fetcher_uses_watchlist_headless_setting(tmp_path, monkeypatch):
    monkeypatch.setenv("ACCOUNT_STATE_DIR", str(tmp_path))
    settings = WatchlistSettings(_env_file=None, enabled=True)

    fetcher = WatchlistService(settings)._default_fetcher()

    assert fetcher.headless is False


def test_sqlite_target_source_imports_legacy_json_once(tmp_path):
    legacy = tmp_path / "watch_targets.json"
    legacy.write_text(json.dumps({"targets": [target_payload()]}), encoding="utf-8")
    repository = SqliteWatchTargetRepository(str(tmp_path / "app.sqlite3"))
    source = SqliteWatchTargetSource(str(legacy), repository=repository)

    first = asyncio.run(source.load())
    second = asyncio.run(source.load())

    assert [target.source_item_id for target in first] == ["1001"]
    assert [target.source_item_id for target in second] == ["1001"]
    assert len(repository.list_all()) == 1


def test_sqlite_target_source_reloads_status_each_round(tmp_path):
    repository = SqliteWatchTargetRepository(str(tmp_path / "app.sqlite3"))
    row, _ = repository.add_if_absent(
        space_id="1",
        product_id="10",
        source_item_id="1001",
        link="https://www.goofish.com/item?id=1001",
        source_result_filename="sony_full_data.jsonl",
    )
    source = SqliteWatchTargetSource(repository=repository)

    assert asyncio.run(source.load())[0].disposition == "tracking"
    repository.set_status(row["id"], "paused")
    assert asyncio.run(source.load())[0].disposition == "paused"
