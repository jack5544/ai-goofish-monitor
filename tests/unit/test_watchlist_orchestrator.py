from __future__ import annotations

import asyncio
import json

import pytest

from src.infrastructure.config.settings import WatchlistSettings
from src.services.watchlist_service import (
    RunReport,
    WatchlistBusyError,
    WatchlistDisabledError,
    WatchlistService,
)


def make_settings(**overrides):
    overrides.setdefault("targets_file", "targets.json")
    return WatchlistSettings(_env_file=None, **overrides)


class FakeRunner:
    def __init__(self, report=None, error=None, before_return=None):
        self.report = report or RunReport(
            run_id="run-1",
            started_at="2026-11-08T10:00:00+08:00",
            finished_at="2026-11-08T10:00:05+08:00",
            fetched=1,
            inserted=1,
        )
        self.error = error
        self.before_return = before_return
        self.calls = 0

    async def run_once(self):
        self.calls += 1
        if self.before_return:
            await self.before_return()
        if self.error:
            raise self.error
        return self.report


class FakeStore:
    def __init__(self, rows=None):
        self.rows = rows or []
        self.limits = []

    def list_recent(self, limit=50):
        self.limits.append(limit)
        return self.rows[:limit]


def test_status_reports_disabled_defaults():
    service = WatchlistService(make_settings(), store=FakeStore())

    status = service.status()

    assert status["enabled"] is False
    assert status["running"] is False
    assert status["last_run"] is None
    assert status["targets_file"] == "targets.json"
    assert status["max_items"] == 20
    assert status["interval_minutes"] == 360


def test_run_once_rejects_disabled_feature():
    service = WatchlistService(
        make_settings(enabled=False),
        store=FakeStore(),
        runner_factory=lambda: FakeRunner(),
    )

    with pytest.raises(WatchlistDisabledError):
        asyncio.run(service.run_once())


def test_run_once_executes_runner_and_records_last_run():
    runner = FakeRunner()
    service = WatchlistService(
        make_settings(enabled=True), store=FakeStore(), runner_factory=lambda: runner
    )

    report = asyncio.run(service.run_once())

    assert runner.calls == 1
    assert report["run_id"] == "run-1"
    assert report["inserted"] == 1
    assert service.status()["last_run"] == report
    assert service.status()["running"] is False


def test_run_once_rejects_concurrent_run():
    async def scenario():
        started = asyncio.Event()
        release = asyncio.Event()

        async def hold():
            started.set()
            await release.wait()

        runner = FakeRunner(before_return=hold)
        service = WatchlistService(
            make_settings(enabled=True),
            store=FakeStore(),
            runner_factory=lambda: runner,
        )
        first = asyncio.create_task(service.run_once())
        await started.wait()

        with pytest.raises(WatchlistBusyError):
            await service.run_once()

        release.set()
        await first

    asyncio.run(scenario())


def test_run_once_clears_running_after_failure():
    service = WatchlistService(
        make_settings(enabled=True),
        store=FakeStore(),
        runner_factory=lambda: FakeRunner(error=RuntimeError("boom")),
    )

    with pytest.raises(RuntimeError):
        asyncio.run(service.run_once())

    status = service.status()
    assert status["running"] is False
    assert status["last_run"] is None


def test_run_once_uses_configured_limits():
    captured = {}

    def factory():
        captured["limits"] = service.runner_limits()
        return FakeRunner()

    service = WatchlistService(
        make_settings(
            enabled=True,
            max_items=5,
            min_delay_seconds=1.5,
            max_delay_seconds=2.5,
            max_runtime_seconds=120,
            failure_threshold=2,
        ),
        store=FakeStore(),
        runner_factory=factory,
    )

    asyncio.run(service.run_once())

    assert captured["limits"] == {
        "max_items": 5,
        "min_delay_seconds": 1.5,
        "max_delay_seconds": 2.5,
        "max_runtime_seconds": 120,
        "failure_threshold": 2,
    }


def test_observations_delegates_to_store_with_limit():
    store = FakeStore(rows=[{"id": 2}, {"id": 1}])
    service = WatchlistService(make_settings(), store=store)

    rows = service.observations(limit=1)

    assert rows == [{"id": 2}]
    assert store.limits == [1]


def test_status_reports_local_source_and_hides_token():
    service = WatchlistService(
        make_settings(service_token="tok-secret"), store=FakeStore()
    )

    status = service.status()

    assert status["source"] == "local"
    assert status["max_targets"] == 100
    assert "tok-secret" not in json.dumps(status, ensure_ascii=False)
    assert "service_token" not in status


def test_run_once_self_built_source_without_config_reports_source_error():
    service = WatchlistService(
        make_settings(
            enabled=True,
            source="self_built",
            backend_base_url="http://selection.test",
            service_token="",
            space_ids="1",
        ),
        store=FakeStore(),
    )

    report = asyncio.run(service.run_once())

    assert report["stop_reason"] == "source_error"
    assert report["errors"][0]["code"] == "watchlist_source_error"
    assert report["fetched"] == 0


def test_status_is_json_serializable():
    service = WatchlistService(make_settings(), store=FakeStore())

    json.dumps(service.status(), ensure_ascii=False)