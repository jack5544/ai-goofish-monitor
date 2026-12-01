import sqlite3

import pytest

from src.infrastructure.persistence.sqlite_connection import sqlite_connection
from src.services.ai_pricing_service import AIPricingService, Usage, normalize_rate, provider_identity


def test_price_versions_are_immutable_and_specific_to_supplier_model(tmp_path):
    db_path = str(tmp_path / "prices.sqlite3")
    pricing = AIPricingService(db_path)
    base = "https://gateway.example.invalid/v1"
    first = pricing.save(base, "model-a", "administrator", input_rate="12.50", output_rate="80", cached_rate="3.00")
    second = pricing.save(base, "model-a", "administrator", input_rate="25", output_rate="80", cached_rate="3")
    assert first.id != second.id
    assert pricing.active(base + "/", "model-a") == second
    assert pricing.active(base, "model-b") is None
    assert pricing.active("https://another.example.invalid/v1", "model-a") is None
    assert first.costs(Usage(200, 50, cached_tokens=100)) == (5550, 8325)
    assert second.costs(Usage(200, 50, cached_tokens=100)) == (6800, 10200)
    with sqlite_connection(db_path) as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE ai_price_versions SET input_rate = '0' WHERE id = ?", (first.id,))


def test_image_cost_requires_explicit_usage_only_if_separately_priced(tmp_path):
    pricing = AIPricingService(str(tmp_path / "prices.sqlite3"))
    args = ("https://s.example.invalid/v1", "vision", "administrator")
    included = pricing.save(*args, input_rate="1", output_rate="2")
    explicit = pricing.save(*args, input_rate="1", output_rate="2", image_rate="0.03")
    assert included.costs(Usage(10, 5, images=3), had_images=True) == (20, 30)
    assert explicit.costs(Usage(10, 5, images=3), had_images=True) == (90_020, 135_030)
    assert explicit.costs(Usage(10, 5), had_images=True) is None
    assert explicit.costs(Usage(10, 5), had_images=False) == (20, 30)


def test_price_precision_and_supplier_identity_avoid_secrets():
    assert provider_identity("https://fake:secret@s.example.invalid:443/v1/") == provider_identity("https://s.example.invalid/v1")
    first = provider_identity("https://s.example.invalid/v1?account=secret-a")
    second = provider_identity("https://s.example.invalid/v1?account=secret-b")
    assert first != second
    assert first[1] == second[1] == "s.example.invalid"
    assert "secret" not in first[0]
    for invalid in ("NaN", "-3", "1e-3", "1.000000000", ""):
        with pytest.raises(ValueError):
            normalize_rate(invalid)
    for invalid in (True, -1, 1.5):
        with pytest.raises(ValueError):
            Usage(invalid, 2)
    with pytest.raises(ValueError):
        Usage(1, 2, cached_tokens=3)


def test_provider_identity_matches_transports_dot_segments_and_idna():
    unicode_url = "https://bücher.example.invalid/a/../v1/"
    canonical = "https://xn--bcher-kva.example.invalid/v1"
    assert provider_identity(unicode_url) == provider_identity(canonical)
