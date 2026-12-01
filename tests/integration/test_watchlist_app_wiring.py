from __future__ import annotations


def test_watchlist_router_is_registered_in_app():
    from src.app import app

    paths = set(app.openapi()["paths"])

    assert "/api/watchlist/status" in paths
    assert "/api/watchlist/run" in paths
    assert "/api/watchlist/observations" in paths


def test_selection_library_router_is_registered_in_app():
    from src.app import app

    paths = set(app.openapi()["paths"])

    assert "/api/selection-library/config" in paths
    assert "/api/selection-library/library" in paths
    assert "/api/selection-library/products/{product_id}/condition-report" in paths
    assert "/api/selection-library/media/{asset_id}" in paths