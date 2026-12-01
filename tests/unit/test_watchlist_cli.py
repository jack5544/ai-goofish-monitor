from __future__ import annotations

import asyncio

import pytest

from src.infrastructure.config.settings import WatchlistSettings
from src.services.watchlist_cli import build_parser, run
from src.services.watchlist_service import WatchTarget


class FakeService:
    last = None

    def __init__(self, settings) -> None:
        self.settings = settings
        self.run_calls = 0
        self.load_calls = 0
        FakeService.last = self

    async def load_targets(self):
        self.load_calls += 1
        return [
            WatchTarget(
                space_id="1",
                product_id="10",
                source_item_id="1001",
                link="https://www.goofish.com/item?id=1001",
            )
        ]

    async def run_once(self):
        self.run_calls += 1
        return {"run_id": "run-1", "fetched": 1, "inserted": 1}


def test_dry_run_loads_targets_without_fetching_and_forces_enabled():
    args = build_parser().parse_args(
        ["--dry-run", "--max-items", "1", "--source", "local"]
    )
    settings = WatchlistSettings(_env_file=None, enabled=False)

    result = asyncio.run(run(args, settings=settings, service_factory=FakeService))

    service = FakeService.last
    assert service.settings.enabled is True
    assert service.settings.max_items == 1
    assert service.settings.source == "local"
    assert service.load_calls == 1
    assert service.run_calls == 0
    assert result == {
        "dry_run": True,
        "source": "local",
        "targets_total": 1,
        "targets": [
            {
                "space_id": "1",
                "product_id": "10",
                "source_item_id": "1001",
                "link": "https://www.goofish.com/item?id=1001",
                "disposition": "tracking",
                "next_due_at": None,
                "tracking_interval_hours": 2,
            }
        ],
    }


def test_run_delegates_to_service_with_overrides():
    args = build_parser().parse_args(["--source", "self_built"])
    settings = WatchlistSettings(_env_file=None, enabled=False, max_items=20)

    result = asyncio.run(run(args, settings=settings, service_factory=FakeService))

    service = FakeService.last
    assert service.settings.enabled is True
    assert service.settings.source == "self_built"
    assert service.settings.max_items == 20
    assert service.load_calls == 0
    assert service.run_calls == 1
    assert result == {"run_id": "run-1", "fetched": 1, "inserted": 1}


@pytest.mark.parametrize("value", ["0", "-1", "abc"])
def test_max_items_must_be_positive_integer(value):
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--max-items", value])


def test_unknown_source_is_rejected():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--source", "remote"])