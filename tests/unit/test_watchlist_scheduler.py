from __future__ import annotations

import asyncio

import pytest

from src.infrastructure.config.settings import WatchlistSettings
from src.services.watchlist_service import (
    WatchlistBusyError,
    WatchlistDisabledError,
    WatchlistScheduler,
    maybe_start_watchlist_scheduler,
)


class FakeScheduler:
    def __init__(self) -> None:
        self.running = False
        self.started = 0
        self.shutdowns = 0
        self.jobs: list[tuple] = []

    def start(self) -> None:
        self.started += 1
        self.running = True

    def add_job(self, func, trigger, **kwargs) -> None:
        self.jobs.append((func, trigger, kwargs))

    def shutdown(self, wait: bool = False) -> None:
        self.shutdowns += 1
        self.running = False


class FakeService:
    def __init__(self, error=None) -> None:
        self.error = error
        self.calls = 0

    async def run_once(self):
        self.calls += 1
        if self.error:
            raise self.error
        return {"stop_reason": "completed"}


def make_scheduler(service=None, interval_minutes=30):
    fake = FakeScheduler()
    return WatchlistScheduler(
        service or FakeService(), interval_minutes=interval_minutes, scheduler=fake
    ), fake


def test_start_registers_bounded_interval_job():
    scheduler, fake = make_scheduler(interval_minutes=15)

    scheduler.start()

    assert fake.started == 1
    assert len(fake.jobs) == 1
    func, trigger, kwargs = fake.jobs[0]
    assert func == scheduler._run
    assert trigger == "interval"
    assert kwargs == {
        "minutes": 15,
        "id": "watchlist_run",
        "replace_existing": True,
        "max_instances": 1,
        "coalesce": True,
    }


def test_job_swallows_busy_and_disabled_errors():
    for error in (WatchlistBusyError(), WatchlistDisabledError()):
        service = FakeService(error)
        scheduler, _ = make_scheduler(service)
        scheduler.start()

        asyncio.run(scheduler._run())

        assert service.calls == 1


def test_job_propagates_unexpected_errors():
    service = FakeService(RuntimeError("boom"))
    scheduler, _ = make_scheduler(service)
    scheduler.start()

    with pytest.raises(RuntimeError):
        asyncio.run(scheduler._run())


def test_rejects_non_positive_interval():
    with pytest.raises(ValueError):
        WatchlistScheduler(FakeService(), interval_minutes=0, scheduler=FakeScheduler())


def test_stop_only_shuts_down_started_scheduler():
    scheduler, fake = make_scheduler()

    scheduler.stop()
    assert fake.shutdowns == 0

    scheduler.start()
    scheduler.stop()
    assert fake.shutdowns == 1
    assert fake.running is False


def test_maybe_start_does_nothing_when_disabled():
    settings = WatchlistSettings(_env_file=None, enabled=False)
    fake = FakeScheduler()

    result = maybe_start_watchlist_scheduler(FakeService(), settings, scheduler=fake)

    assert result is None
    assert fake.started == 0


def test_maybe_start_uses_configured_interval_when_enabled():
    settings = WatchlistSettings(
        _env_file=None, enabled=True, interval_minutes=7
    )
    fake = FakeScheduler()

    result = maybe_start_watchlist_scheduler(FakeService(), settings, scheduler=fake)

    assert isinstance(result, WatchlistScheduler)
    assert fake.started == 1
    assert fake.jobs[0][2]["minutes"] == 7