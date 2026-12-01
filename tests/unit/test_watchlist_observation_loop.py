from scripts.run_watchlist_observation_loop import report_is_successful


def successful_report(**overrides):
    payload = {
        "targets_total": 1,
        "fetched": 1,
        "inserted": 1,
        "skipped": 0,
        "failed": 0,
        "stop_reason": "completed",
        "errors": [],
    }
    payload.update(overrides)
    return payload


def test_report_success_accepts_inserted_or_idempotent_skipped():
    assert report_is_successful(successful_report())
    assert report_is_successful(successful_report(inserted=0, skipped=1))


def test_report_success_rejects_failure_or_nonterminal_result():
    assert not report_is_successful(successful_report(failed=1))
    assert not report_is_successful(successful_report(stop_reason="runtime_limit"))
    assert not report_is_successful(successful_report(errors=[{"code": "boom"}]))
