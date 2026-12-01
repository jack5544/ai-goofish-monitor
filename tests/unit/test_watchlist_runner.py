from __future__ import annotations

import asyncio
import json

import pytest

from src.services.watchlist_service import (
    LocalWatchlistSource,
    WatchTarget,
    WatchlistRunner,
    WatchlistSourceError,
    WatchlistValidationError,
)


def target(item_id: str, **overrides):
    payload = {
        "space_id": "1",
        "product_id": f"p-{item_id}",
        "source_item_id": item_id,
        "link": f"https://www.goofish.com/item?id={item_id}",
        "disposition": "tracking",
    }
    payload.update(overrides)
    return WatchTarget(**payload)


def payload_for(item_id: str, *, price: str = "¥100"):
    return {
        "observed_at": "2026-11-08T10:00:00+08:00",
        "data": {
            "itemDO": {
                "itemId": item_id,
                "title": f"item-{item_id}",
                "soldPrice": price,
                "itemStatus": "active",
            },
            "sellerDO": {"sellerId": "s1"},
        },
    }


class FakeSource:
    def __init__(self, targets):
        self.targets = targets
        self.error = None

    async def load(self):
        if self.error:
            raise self.error
        return list(self.targets)


class FakeFetcher:
    def __init__(self, payloads=None, failures=()):
        self.payloads = payloads or {}
        self.failures = set(failures)
        self.calls = []

    async def fetch(self, target):
        self.calls.append(target.source_item_id)
        if target.source_item_id in self.failures:
            raise RuntimeError(f"boom {target.source_item_id}")
        return self.payloads[target.source_item_id]


class FakeStore:
    def __init__(self, inserted=True):
        self.inserted = inserted
        self.calls = []

    def record(self, target, detail, *, run_id, fetched_at):
        self.calls.append((target.source_item_id, detail.item_id, run_id, fetched_at))
        return self.inserted


class RecordingSleep:
    def __init__(self):
        self.calls = []

    async def __call__(self, seconds):
        self.calls.append(seconds)


def run(runner):
    return asyncio.run(runner.run_once())


def build_runner(targets, fetcher, store, **kwargs):
    kwargs.setdefault("max_delay_seconds", kwargs.get("min_delay_seconds", 0))
    kwargs.setdefault("min_delay_seconds", 0)
    kwargs.setdefault("sleep", RecordingSleep())
    kwargs.setdefault("now", lambda: "2026-11-08T10:00:00+08:00")
    return WatchlistRunner(FakeSource(targets), fetcher, store, **kwargs)


def test_local_source_loads_targets_from_json(tmp_path):
    path = tmp_path / "targets.json"
    path.write_text(
        json.dumps(
            {
                "targets": [
                    {
                        "space_id": "1",
                        "product_id": "10",
                        "source_item_id": "1001",
                        "link": "https://www.goofish.com/item?id=1001",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    loaded = asyncio.run(LocalWatchlistSource(str(path)).load())

    assert [t.source_item_id for t in loaded] == ["1001"]
    assert loaded[0].disposition == "tracking"


def test_local_source_rejects_missing_file(tmp_path):
    with pytest.raises(WatchlistSourceError):
        asyncio.run(LocalWatchlistSource(str(tmp_path / "missing.json")).load())


def test_local_source_rejects_malformed_json(tmp_path):
    path = tmp_path / "targets.json"
    path.write_text("{not json", encoding="utf-8")

    with pytest.raises(WatchlistSourceError):
        asyncio.run(LocalWatchlistSource(str(path)).load())


def test_local_source_rejects_invalid_entry(tmp_path):
    path = tmp_path / "targets.json"
    path.write_text(json.dumps([{"space_id": "1"}]), encoding="utf-8")

    with pytest.raises(WatchlistValidationError):
        asyncio.run(LocalWatchlistSource(str(path)).load())


def test_runner_fetches_only_tracking_and_sleeps_between_items():
    sleep = RecordingSleep()
    fetcher = FakeFetcher(
        payloads={"1001": payload_for("1001"), "1002": payload_for("1002")}
    )
    store = FakeStore()
    runner = build_runner(
        [
            target("1001"),
            target("1002"),
            target("1003", disposition="candidate"),
        ],
        fetcher,
        store,
        min_delay_seconds=1,
        max_delay_seconds=1,
        sleep=sleep,
    )

    report = run(runner)

    assert fetcher.calls == ["1001", "1002"]
    assert [call[0] for call in store.calls] == ["1001", "1002"]
    assert report.targets_total == 2
    assert report.fetched == 2
    assert report.inserted == 2
    assert report.failed == 0
    assert report.stop_reason == "completed"
    assert sleep.calls == [1]


def test_runner_stops_at_max_items():
    fetcher = FakeFetcher(
        payloads={item: payload_for(item) for item in ("1001", "1002", "1003")}
    )
    runner = build_runner(
        [target("1001"), target("1002"), target("1003")],
        fetcher,
        FakeStore(),
        max_items=2,
    )

    report = run(runner)

    assert fetcher.calls == ["1001", "1002"]
    assert report.stop_reason == "max_items"
    assert report.fetched == 2


def test_runner_stops_after_consecutive_failures():
    fetcher = FakeFetcher(
        failures={"1001", "1002", "1003"}, payloads={"1004": payload_for("1004")}
    )
    runner = build_runner(
        [target("1001"), target("1002"), target("1003"), target("1004")],
        fetcher,
        FakeStore(),
        failure_threshold=2,
        max_items=10,
    )

    report = run(runner)

    assert fetcher.calls == ["1001", "1002"]
    assert report.failed == 2
    assert report.stop_reason == "failure_threshold"
    assert [error["code"] for error in report.errors] == ["fetch_failed", "fetch_failed"]


def test_runner_resets_failure_counter_after_success():
    fetcher = FakeFetcher(
        failures={"1002"},
        payloads={"1001": payload_for("1001"), "1003": payload_for("1003")},
    )
    runner = build_runner(
        [target("1001"), target("1002"), target("1003")],
        fetcher,
        FakeStore(),
        failure_threshold=2,
    )

    report = run(runner)

    assert fetcher.calls == ["1001", "1002", "1003"]
    assert report.failed == 1
    assert report.stop_reason == "completed"


def test_runner_stops_on_runtime_limit_before_next_fetch():
    ticks = iter([0.0, 0.0, 100.0])
    fetcher = FakeFetcher(
        payloads={"1001": payload_for("1001"), "1002": payload_for("1002")}
    )
    runner = build_runner(
        [target("1001"), target("1002")],
        fetcher,
        FakeStore(),
        max_runtime_seconds=50,
        clock=lambda: next(ticks),
    )

    report = run(runner)

    assert fetcher.calls == ["1001"]
    assert report.stop_reason == "runtime_limit"
    assert report.fetched == 1


def test_runner_records_parse_failure_without_storing():
    fetcher = FakeFetcher(payloads={"1001": payload_for("9999")})
    store = FakeStore()
    runner = build_runner([target("1001")], fetcher, store)

    report = run(runner)

    assert store.calls == []
    assert report.failed == 1
    assert report.errors[0]["code"] == "detail_parse_error"


def test_runner_counts_duplicate_observation_as_skipped():
    fetcher = FakeFetcher(payloads={"1001": payload_for("1001")})
    runner = build_runner([target("1001")], fetcher, FakeStore(inserted=False))

    report = run(runner)

    assert report.fetched == 1
    assert report.inserted == 0
    assert report.skipped == 1


def test_runner_reports_source_error():
    source = FakeSource([])
    source.error = WatchlistSourceError("清单读取失败")
    runner = WatchlistRunner(
        source,
        FakeFetcher(),
        FakeStore(),
        now=lambda: "now",
    )

    report = run(runner)

    assert report.stop_reason == "source_error"
    assert report.fetched == 0
    assert report.errors[0]["code"] == "watchlist_source_error"


def test_runner_reports_empty_targets_when_none_tracking():
    runner = build_runner(
        [target("1001", disposition="candidate")], FakeFetcher(), FakeStore()
    )

    report = run(runner)

    assert report.stop_reason == "empty_targets"
    assert report.targets_total == 0


def test_runner_report_is_json_serializable():
    fetcher = FakeFetcher(payloads={"1001": payload_for("1001")})
    report = run(build_runner([target("1001")], fetcher, FakeStore()))

    json.dumps(report.to_dict(), ensure_ascii=False)