from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.infrastructure.config.settings import WatchlistSettings


def test_watchlist_settings_default_to_disabled(monkeypatch):
    for name in (
        "WATCHLIST_ENABLED",
        "WATCHLIST_INTERVAL_MINUTES",
        "WATCHLIST_MAX_ITEMS",
        "WATCHLIST_MIN_DELAY_SECONDS",
        "WATCHLIST_MAX_DELAY_SECONDS",
        "WATCHLIST_MAX_RUNTIME_SECONDS",
        "WATCHLIST_FAILURE_THRESHOLD",
        "WATCHLIST_TARGETS_FILE",
        "WATCHLIST_HEADLESS",
    ):
        monkeypatch.delenv(name, raising=False)

    settings = WatchlistSettings(_env_file=None)

    assert settings.enabled is False
    assert settings.interval_minutes == 360
    assert settings.max_items == 20
    assert settings.min_delay_seconds == 3.0
    assert settings.max_delay_seconds == 6.0
    assert settings.max_runtime_seconds == 900
    assert settings.failure_threshold == 3
    assert settings.targets_file == "watch_targets.json"
    assert settings.headless is False


def test_watchlist_settings_read_environment_overrides(monkeypatch):
    monkeypatch.setenv("WATCHLIST_ENABLED", "true")
    monkeypatch.setenv("WATCHLIST_INTERVAL_MINUTES", "60")
    monkeypatch.setenv("WATCHLIST_MAX_ITEMS", "5")
    monkeypatch.setenv("WATCHLIST_MIN_DELAY_SECONDS", "1.5")
    monkeypatch.setenv("WATCHLIST_MAX_DELAY_SECONDS", "2.5")
    monkeypatch.setenv("WATCHLIST_MAX_RUNTIME_SECONDS", "120")
    monkeypatch.setenv("WATCHLIST_FAILURE_THRESHOLD", "2")
    monkeypatch.setenv("WATCHLIST_TARGETS_FILE", "/data/targets.json")
    monkeypatch.setenv("WATCHLIST_HEADLESS", "true")

    settings = WatchlistSettings(_env_file=None)

    assert settings.enabled is True
    assert settings.interval_minutes == 60
    assert settings.max_items == 5
    assert settings.min_delay_seconds == 1.5
    assert settings.max_delay_seconds == 2.5
    assert settings.max_runtime_seconds == 120
    assert settings.failure_threshold == 2
    assert settings.targets_file == "/data/targets.json"
    assert settings.headless is True


def test_watchlist_settings_source_defaults_to_local(monkeypatch):
    for name in (
        "WATCHLIST_SOURCE",
        "WATCHLIST_BACKEND_BASE_URL",
        "WATCHLIST_SERVICE_TOKEN",
        "WATCHLIST_SPACE_IDS",
        "WATCHLIST_MAX_TARGETS",
        "WATCHLIST_PAGE_SIZE",
        "WATCHLIST_CONNECT_TIMEOUT",
        "WATCHLIST_READ_TIMEOUT",
        "WATCHLIST_TOTAL_TIMEOUT",
    ):
        monkeypatch.delenv(name, raising=False)

    settings = WatchlistSettings(_env_file=None)

    assert settings.source == "local"
    assert settings.backend_base_url == ""
    assert settings.service_token == ""
    assert settings.parse_space_ids() == []
    assert settings.max_targets == 100
    assert settings.page_size == 20
    assert settings.connect_timeout_seconds == 3.0
    assert settings.read_timeout_seconds == 10.0
    assert settings.total_timeout_seconds == 15.0


def test_watchlist_settings_read_v2_source_overrides(monkeypatch):
    monkeypatch.setenv("WATCHLIST_SOURCE", "self_built")
    monkeypatch.setenv("WATCHLIST_BACKEND_BASE_URL", "http://selection:8011")
    monkeypatch.setenv("WATCHLIST_SERVICE_TOKEN", "secret")
    monkeypatch.setenv("WATCHLIST_SPACE_IDS", "1, 2,2")
    monkeypatch.setenv("WATCHLIST_MAX_TARGETS", "7")
    monkeypatch.setenv("WATCHLIST_PAGE_SIZE", "3")
    monkeypatch.setenv("WATCHLIST_CONNECT_TIMEOUT", "1.5")
    monkeypatch.setenv("WATCHLIST_READ_TIMEOUT", "4.5")
    monkeypatch.setenv("WATCHLIST_TOTAL_TIMEOUT", "9.5")

    settings = WatchlistSettings(_env_file=None)

    assert settings.source == "self_built"
    assert settings.backend_base_url == "http://selection:8011"
    assert settings.service_token == "secret"
    assert settings.parse_space_ids() == ["1", "2"]
    assert settings.max_targets == 7
    assert settings.page_size == 3
    assert settings.connect_timeout_seconds == 1.5
    assert settings.read_timeout_seconds == 4.5
    assert settings.total_timeout_seconds == 9.5


def test_watchlist_writeback_defaults_to_disabled(monkeypatch):
    for name in ("WATCHLIST_WRITEBACK_ENABLED", "WATCHLIST_WRITEBACK_BATCH_SIZE"):
        monkeypatch.delenv(name, raising=False)

    settings = WatchlistSettings(_env_file=None)

    assert settings.writeback_enabled is False
    assert settings.writeback_batch_size == 20


def test_watchlist_settings_read_writeback_overrides(monkeypatch):
    monkeypatch.setenv("WATCHLIST_WRITEBACK_ENABLED", "true")
    monkeypatch.setenv("WATCHLIST_WRITEBACK_BATCH_SIZE", "50")

    settings = WatchlistSettings(_env_file=None)

    assert settings.writeback_enabled is True
    assert settings.writeback_batch_size == 50


@pytest.mark.parametrize("value", ["0", "51"])
def test_watchlist_settings_reject_invalid_writeback_batch_size(monkeypatch, value):
    monkeypatch.setenv("WATCHLIST_WRITEBACK_BATCH_SIZE", value)

    with pytest.raises(ValidationError):
        WatchlistSettings(_env_file=None)


def test_watchlist_media_defaults_to_disabled(monkeypatch):
    for name in (
        "WATCHLIST_MEDIA_WRITEBACK_ENABLED",
        "WATCHLIST_MEDIA_MAX_ITEMS",
        "WATCHLIST_MEDIA_MAX_ATTEMPTS",
    ):
        monkeypatch.delenv(name, raising=False)

    settings = WatchlistSettings(_env_file=None)

    assert settings.media_writeback_enabled is False
    assert settings.media_max_items == 12
    assert settings.media_max_attempts == 3


def test_watchlist_settings_read_media_overrides(monkeypatch):
    monkeypatch.setenv("WATCHLIST_MEDIA_WRITEBACK_ENABLED", "true")
    monkeypatch.setenv("WATCHLIST_MEDIA_MAX_ITEMS", "200")
    monkeypatch.setenv("WATCHLIST_MEDIA_MAX_ATTEMPTS", "10")

    settings = WatchlistSettings(_env_file=None)

    assert settings.media_writeback_enabled is True
    assert settings.media_max_items == 200
    assert settings.media_max_attempts == 10


@pytest.mark.parametrize(
    "name,value",
    [
        ("WATCHLIST_MEDIA_MAX_ITEMS", "0"),
        ("WATCHLIST_MEDIA_MAX_ITEMS", "201"),
        ("WATCHLIST_MEDIA_MAX_ATTEMPTS", "0"),
        ("WATCHLIST_MEDIA_MAX_ATTEMPTS", "11"),
    ],
)
def test_watchlist_settings_reject_invalid_media_limits(monkeypatch, name, value):
    monkeypatch.setenv(name, value)

    with pytest.raises(ValidationError):
        WatchlistSettings(_env_file=None)


def test_watchlist_media_proxy_defaults_to_disabled(monkeypatch):
    monkeypatch.delenv("WATCHLIST_MEDIA_PROXY_ENABLED", raising=False)

    settings = WatchlistSettings(_env_file=None)

    assert settings.media_proxy_enabled is False


def test_watchlist_media_item_delay_defaults_to_ten_seconds(monkeypatch):
    monkeypatch.delenv("WATCHLIST_MEDIA_ITEM_DELAY_SECONDS", raising=False)

    settings = WatchlistSettings(_env_file=None)

    assert settings.media_item_delay_seconds == 10.0


def test_watchlist_settings_read_media_item_delay_override(monkeypatch):
    monkeypatch.setenv("WATCHLIST_MEDIA_ITEM_DELAY_SECONDS", "5.5")

    settings = WatchlistSettings(_env_file=None)

    assert settings.media_item_delay_seconds == 5.5


@pytest.mark.parametrize("value", ["-1", "61"])
def test_watchlist_settings_reject_invalid_media_item_delay(monkeypatch, value):
    monkeypatch.setenv("WATCHLIST_MEDIA_ITEM_DELAY_SECONDS", value)

    with pytest.raises(ValidationError):
        WatchlistSettings(_env_file=None)


def test_watchlist_settings_read_media_proxy_override(monkeypatch):
    monkeypatch.setenv("WATCHLIST_MEDIA_PROXY_ENABLED", "true")

    settings = WatchlistSettings(_env_file=None)

    assert settings.media_proxy_enabled is True


def test_watchlist_settings_reject_unknown_source(monkeypatch):
    monkeypatch.setenv("WATCHLIST_SOURCE", "remote")

    with pytest.raises(ValidationError):
        WatchlistSettings(_env_file=None)