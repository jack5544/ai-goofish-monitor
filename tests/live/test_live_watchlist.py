"""真实闲鱼详情抓取 smoke：单条、只读、不下载媒体。

默认跳过；显式运行方式：

    RUN_LIVE_TESTS=1 WATCHLIST_LIVE_ITEM_ID=<商品数字ID> \
        python -m pytest tests/live/test_live_watchlist.py -q -s

也可用 WATCHLIST_LIVE_ITEM_URL=<含 id 参数的商品链接> 代替商品 ID。
登录态默认复用 state/*.json 中的 Playwright storage_state，
可用 LIVE_TEST_ACCOUNT_STATE_FILE 指定。闲鱼当前会拦截无头浏览器，
默认使用有头 Chromium；如需无头可设 WATCHLIST_LIVE_HEADLESS=true（可能被风控）。
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from src.infrastructure.persistence.sqlite_watch_target_repository import (
    SqliteWatchTargetRepository,
)
from src.services.watchlist_service import (
    GoofishDetailFetcher,
    LocalWatchlistSource,
    SqliteObservationStore,
    SqliteWatchTargetSource,
    WatchlistRunner,
)
from tests.live._support import env_flag, env_int, resolve_account_source


pytestmark = pytest.mark.live

REPO_ROOT = Path(__file__).resolve().parents[2]
ITEM_ID_ENV = "WATCHLIST_LIVE_ITEM_ID"
ITEM_URL_ENV = "WATCHLIST_LIVE_ITEM_URL"


def resolve_item_id() -> str:
    item_id = os.getenv(ITEM_ID_ENV, "").strip()
    if not item_id:
        raw_url = os.getenv(ITEM_URL_ENV, "").strip()
        if raw_url:
            item_id = (parse_qs(urlparse(raw_url).query).get("id") or [""])[0].strip()
    if not item_id.isdigit():
        pytest.skip(
            "真实闲鱼详情抓取需要商品：请设置 "
            f"{ITEM_ID_ENV}=<数字ID> 或 {ITEM_URL_ENV}=<含 id 参数的商品链接>。"
        )
    return item_id


def test_live_watchlist_fetches_one_item_detail(tmp_path):
    if os.environ.get("RUN_LIVE_TESTS") != "1":
        pytest.skip("真实流量 live 测试默认关闭；请显式设置 RUN_LIVE_TESTS=1。")
    item_id = resolve_item_id()
    try:
        account_state = resolve_account_source(REPO_ROOT)
    except FileNotFoundError as exc:
        pytest.skip(str(exc))

    link = f"https://www.goofish.com/item?id={item_id}"
    watchlist_path = tmp_path / "watchlist.json"
    watchlist_path.write_text(
        json.dumps(
            {
                "targets": [
                    {
                        "space_id": "live",
                        "product_id": f"live-{item_id}",
                        "source_item_id": item_id,
                        "link": link,
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    fetcher = GoofishDetailFetcher(
        state_file=str(account_state),
        # 闲鱼当前会拦截无头 Chromium（页面“非法访问”或风控），真实抓取默认有头。
        # 不读 RUN_HEADLESS：pytest 导入链会加载 .env，其中的 RUN_HEADLESS=true 会污染测试。
        headless=env_flag("WATCHLIST_LIVE_HEADLESS", False),
        timeout_ms=env_int("WATCHLIST_LIVE_TIMEOUT_MS", 45000),
    )
    store = SqliteObservationStore(str(tmp_path / "observations.sqlite3"))
    runner = WatchlistRunner(
        LocalWatchlistSource(str(watchlist_path)),
        fetcher,
        store,
        max_items=1,
        min_delay_seconds=0,
        max_delay_seconds=0,
        max_runtime_seconds=env_int("WATCHLIST_LIVE_RUNTIME_SECONDS", 120),
        failure_threshold=1,
    )

    report = asyncio.run(runner.run_once())
    payload = report.to_dict()
    print(json.dumps(payload, ensure_ascii=False, indent=2))

    assert report.stop_reason == "completed", payload
    assert report.failed == 0, payload
    assert report.fetched == 1, payload
    assert report.inserted == 1, payload
    assert report.skipped == 0, payload

    rows = store.list_recent(limit=1)
    assert len(rows) == 1, payload
    row = rows[0]
    assert row["item_id"] == item_id, row
    assert row["source_status"] in {"active", "sold", "unavailable", "unknown"}, row
    assert row["link"] == link, row
    # 仅记录图片 URL，不落盘媒体文件。
    assert isinstance(row["image_urls"], list), row

    print(
        json.dumps(
            {
                "run": payload,
                "observation": {
                    "item_id": row["item_id"],
                    "title": row["title"],
                    "price_raw": row["price_raw"],
                    "source_status": row["source_status"],
                    "image_url_count": len(row["image_urls"]),
                    "observed_at": row["observed_at"],
                },
            },
            ensure_ascii=False,
            indent=2,
        )
    )


def test_live_sqlite_target_add_fetch_pause_cycle(tmp_path):
    """Real item, isolated SQLite: idempotent add, one fetch, then paused skip."""
    if os.environ.get("RUN_LIVE_TESTS") != "1":
        pytest.skip("真实流量 live 测试默认关闭；请显式设置 RUN_LIVE_TESTS=1。")
    item_id = resolve_item_id()
    try:
        account_state = resolve_account_source(REPO_ROOT)
    except FileNotFoundError as exc:
        pytest.skip(str(exc))

    db_path = str(tmp_path / "watch-cycle.sqlite3")
    link = f"https://www.goofish.com/item?id={item_id}"
    repository = SqliteWatchTargetRepository(db_path)
    target, created = repository.add_if_absent(
        space_id="live",
        product_id=f"live-{item_id}",
        source_item_id=item_id,
        link=link,
        source_result_filename="live-smoke",
        created_source="live_test",
    )
    duplicate, duplicate_created = repository.add_if_absent(
        space_id="live",
        product_id=f"live-{item_id}",
        source_item_id=item_id,
        link=link,
        source_result_filename="live-smoke",
        created_source="live_test",
    )
    assert created is True
    assert duplicate_created is False
    assert duplicate["id"] == target["id"]
    assert repository.count() == 1

    fetcher = GoofishDetailFetcher(
        state_file=str(account_state),
        headless=env_flag("WATCHLIST_LIVE_HEADLESS", False),
        timeout_ms=env_int("WATCHLIST_LIVE_TIMEOUT_MS", 45000),
    )
    store = SqliteObservationStore(db_path)
    runner = WatchlistRunner(
        SqliteWatchTargetSource(repository=repository),
        fetcher,
        store,
        max_items=1,
        min_delay_seconds=0,
        max_delay_seconds=0,
        max_runtime_seconds=env_int("WATCHLIST_LIVE_RUNTIME_SECONDS", 120),
        failure_threshold=1,
    )

    first = asyncio.run(runner.run_once())
    rows_after_first = store.list_recent(limit=10)
    repository.set_status(target["id"], "paused")
    second = asyncio.run(runner.run_once())
    rows_after_pause = store.list_recent(limit=10)

    assert first.stop_reason == "completed", first.to_dict()
    assert first.fetched == 1 and first.inserted == 1 and first.failed == 0
    assert len(rows_after_first) == 1
    assert rows_after_first[0]["item_id"] == item_id
    assert second.stop_reason == "empty_targets", second.to_dict()
    assert second.targets_total == 0 and second.fetched == 0 and second.failed == 0
    assert rows_after_pause == rows_after_first

    print(
        json.dumps(
            {
                "target": {
                    "id": target["id"],
                    "item_id": item_id,
                    "duplicate_created": duplicate_created,
                    "final_status": repository.list_all()[0]["status"],
                },
                "first_round": first.to_dict(),
                "paused_round": second.to_dict(),
                "observation_count_before_pause": len(rows_after_first),
                "observation_count_after_pause": len(rows_after_pause),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
