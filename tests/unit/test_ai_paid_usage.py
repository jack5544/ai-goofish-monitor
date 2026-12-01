from types import SimpleNamespace

import pytest

from src.infrastructure.persistence.sqlite_connection import sqlite_connection
from src.services.ai_pricing_service import AIPricingService
from src.services.ai_request_compat import create_ai_response_sync
from src.services.ai_usage_service import usage_operation
from src.services.user_service import UserService
from src.services.wallet_service import WalletError, WalletService

BASE = "https://fixture.example.invalid/v1"
PARAMS = {"model": "fixture", "max_tokens": 50}


@pytest.fixture()
def account(tmp_path, monkeypatch):
    db = str(tmp_path / "paid.sqlite3")
    monkeypatch.setenv("APP_DATABASE_FILE", db)
    users = UserService(db)
    email = "member@example.invalid"
    users.verify_registration(email, users.issue_verification(email), "fixture-password")
    wallet = WalletService(db)
    owner = wallet.users(10, 0)[0]["id"]
    return db, wallet, owner


def provider(handler):
    return SimpleNamespace(base_url=BASE, chat=SimpleNamespace(completions=SimpleNamespace(create=handler)))


def test_valid_negative_is_settled_once_and_replayed(account):
    db, wallet, owner = account
    AIPricingService().save(BASE, "fixture", "administrator", input_rate="10", output_rate="20", input_token_bound=10_000)
    calls = []

    def received(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(usage={"prompt_tokens": 100, "completion_tokens": 25})

    def process():
        with usage_operation("item_analysis", owner_id=owner, operation_key="item-1") as operation:
            replay = operation.replay()
            if replay is not None:
                return replay
            create_ai_response_sync(provider(received), "chat_completions", PARAMS)
            return operation.accept({"is_recommended": False})

    assert process() == process() == {"is_recommended": False}
    assert len(calls) == 1
    snapshot = wallet.snapshot(owner)
    assert snapshot["balance"] == snapshot["available"] == "2.99775"
    assert snapshot["held"] == snapshot["pending"] == "0.00"
    assert [(row["kind"], row["amount"]) for row in snapshot["entries"]] == [
        ("ai_charge", "-0.00225"), ("registration_gift", "3.00"),
    ]
    with sqlite_connection(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM ai_attempts").fetchone()[0] == 1


def test_after_send_timeout_is_held_and_may_never_resend(account):
    _, wallet, owner = account
    AIPricingService().save(BASE, "fixture", "administrator", input_rate="10", output_rate="20", input_token_bound=10_000)
    sent = []

    def timeout(**kwargs):
        sent.append(kwargs)
        raise TimeoutError("fixture lost response")

    with pytest.raises(WalletError, match="核对"), usage_operation("criteria_edit", owner_id=owner, operation_key="edit-1"):
        create_ai_response_sync(provider(timeout), "chat_completions", PARAMS)
    with pytest.raises(WalletError, match="核对"), usage_operation(
        "criteria_edit", owner_id=owner, operation_key="edit-1",
    ) as operation:
        operation.replay()
    assert len(sent) == 1
    snapshot = wallet.snapshot(owner)
    assert snapshot["pending"] == snapshot["held"] == "0.1515"
    assert snapshot["available"] == "2.8485" and snapshot["balance"] == "3.00"


def test_no_verified_bound_never_sends(account):
    _, wallet, owner = account
    AIPricingService().save(BASE, "fixture", "administrator", input_rate="10", output_rate="20")
    sent = []
    with pytest.raises(WalletError) as exc, usage_operation(
        "item_analysis", owner_id=owner, operation_key="item-1",
    ):
        create_ai_response_sync(provider(lambda **kw: sent.append(kw)), "chat_completions", PARAMS)
    assert exc.value.code == "billing_configuration_required"
    assert sent == [] and wallet.snapshot(owner)["held"] == "0.00"


def test_definitive_rejection_releases_and_can_be_retried(account):
    db, wallet, owner = account
    AIPricingService().save(BASE, "fixture", "administrator", input_rate="10", output_rate="20", input_token_bound=10_000)

    class Rejected(Exception):
        status_code = 400

    def reject(**kwargs):
        raise Rejected()

    with pytest.raises(Rejected), usage_operation("criteria_edit", owner_id=owner, operation_key="edit"):
        create_ai_response_sync(provider(reject), "chat_completions", PARAMS)
    assert wallet.snapshot(owner)["available"] == "3.00"
    with usage_operation("criteria_edit", owner_id=owner, operation_key="edit") as operation:
        assert operation.replay() is None
        create_ai_response_sync(provider(lambda **kwargs: SimpleNamespace(
            usage={"prompt_tokens": 100, "completion_tokens": 25},
        )), "chat_completions", PARAMS)
        operation.accept("valid criteria")
    with sqlite_connection(db) as conn:
        assert [row[0] for row in conn.execute("SELECT state FROM ai_settlements ORDER BY rowid")] == ["released", "settled"]
    assert wallet.snapshot(owner)["available"] == "2.99775"


def test_parallel_operations_cannot_spend_the_same_available_balance(account):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    db, wallet, owner = account
    AIPricingService().save(BASE, "fixture", "administrator", input_rate="1500", output_rate="0", input_token_bound=1000)
    holding = Event()
    release = Event()
    sends = []

    def respond(**kwargs):
        sends.append(kwargs)
        holding.set()
        assert release.wait(5)
        return SimpleNamespace(usage={"prompt_tokens": 100, "completion_tokens": 25})

    def execute(key):
        with usage_operation("item_analysis", owner_id=owner, operation_key=key) as operation:
            create_ai_response_sync(provider(respond), "chat_completions", PARAMS)
            operation.accept({"is_recommended": False})

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(execute, "first")
        try:
            assert holding.wait(5)
            assert wallet.snapshot(owner)["available"] == "0.75"
            with pytest.raises(WalletError) as exc:
                pool.submit(execute, "second").result(5)
            assert exc.value.code == "insufficient_balance"
        finally:
            release.set()
        first.result(5)
    assert len(sends) == 1 and wallet.snapshot(owner)["balance"] == "2.775"
    with sqlite_connection(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM ai_operations").fetchone()[0] == 1


def test_over_bound_attempt_is_pending_and_blocks_format_repair(account):
    db, wallet, owner = account
    AIPricingService().save(BASE, "fixture", "administrator", input_rate="10", output_rate="20", input_token_bound=1000)
    calls = []

    def over_bound(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(usage={"prompt_tokens": 100, "completion_tokens": 100})

    with pytest.raises(WalletError, match="核对"), usage_operation(
        "item_analysis", owner_id=owner, operation_key="over-bound",
    ):
        create_ai_response_sync(provider(over_bound), "chat_completions", PARAMS)
        create_ai_response_sync(provider(over_bound), "chat_completions", PARAMS)
    assert len(calls) == 1
    assert wallet.snapshot(owner)["balance"] == "3.00"
    assert wallet.snapshot(owner)["pending"] == "0.0165"
    with sqlite_connection(db) as conn:
        assert conn.execute("SELECT risk_code FROM ai_attempt_risks").fetchone()[0] == "usage_over_bound"
        assert conn.execute("SELECT supplier_cost FROM ai_attempts").fetchone()[0] == 3000


def test_worker_exit_after_sending_is_reconciled_after_lease_expires(account, monkeypatch):
    import os
    import subprocess
    import sys
    from pathlib import Path

    from src.services.task_run_service import new_run, recover_expired_runs, start_run, task_costs

    db, wallet, owner = account
    AIPricingService().save(BASE, "fixture", "administrator", input_rate="10", output_rate="20", input_token_bound=1000)
    run = new_run(owner, 42)
    assert start_run(run, owner, 42)
    script = """
import os, sys
from types import SimpleNamespace
from src.services.ai_request_compat import create_ai_response_sync
from src.services.ai_usage_service import usage_operation
client = SimpleNamespace(base_url=sys.argv[1], chat=SimpleNamespace(
    completions=SimpleNamespace(create=lambda **kwargs: os._exit(37)),
))
with usage_operation("item_analysis", owner_id=sys.argv[2], task_id=42, run_id=sys.argv[3], operation_key="crash"):
    create_ai_response_sync(client, "chat_completions", {"model": "fixture", "max_tokens": 50})
"""
    env = os.environ | {"PYTHONPATH": str(Path(__file__).resolve().parents[2])}
    child = subprocess.run([sys.executable, "-c", script, BASE, owner, run], env=env, timeout=15)
    assert child.returncode == 37
    assert recover_expired_runs() == {42}
    assert new_run(owner, 42) is None
    with sqlite_connection(db) as conn:
        conn.execute("UPDATE task_runs SET lease_until = 0 WHERE id = ?", (run,))
        conn.commit()
    assert recover_expired_runs() == set()
    assert wallet.snapshot(owner)["pending"] == "0.0165"
    summary = task_costs(owner, 42, base_url=BASE, model="fixture")
    assert summary["runs"][0]["state"] == "interrupted"
    assert summary["runs"][0]["pending"] == "0.0165"
    assert new_run(owner, 42)
    with pytest.raises(WalletError, match="核对"), usage_operation(
        "item_analysis", owner_id=owner, task_id=42, operation_key="crash",
    ) as operation:
        operation.replay()


def test_late_receipt_cannot_release_new_reservation_after_review(account):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from src.services.admin_billing_service import resolve_pending
    from src.services.task_run_service import finish_run, new_run, start_run

    db, wallet, owner = account
    AIPricingService().save(BASE, "fixture", "administrator", input_rate="10", output_rate="20", input_token_bound=1000)
    old_run = new_run(owner, 21)
    assert start_run(old_run, owner, 21)
    first_sent = Event()
    second_sent = Event()
    finish_first = Event()
    finish_second = Event()
    calls = []

    def hold(started, finished, **params):
        calls.append(params)
        started.set()
        assert finished.wait(10)
        return SimpleNamespace(usage={"prompt_tokens": 100, "completion_tokens": 25})

    def execute(run, started, finished):
        from functools import partial

        with usage_operation("item_analysis", owner_id=owner, task_id=21, run_id=run, operation_key="same") as journal:
            create_ai_response_sync(provider(partial(hold, started, finished)), "chat_completions", PARAMS)
            journal.accept({"is_recommended": False})

    with ThreadPoolExecutor(2) as pool:
        original = pool.submit(execute, old_run, first_sent, finish_first)
        try:
            assert first_sent.wait(5)
            finish_run(old_run, "interrupted", "fixture")
            with sqlite_connection(db) as conn:
                first = conn.execute("SELECT operation_id FROM ai_settlements").fetchone()[0]
            resolve_pending(owner, first, "administrator", "confirmed_not_run", "provider-case-1")
            new = new_run(owner, 21)
            assert start_run(new, owner, 21)
            retry = pool.submit(execute, new, second_sent, finish_second)
            assert second_sent.wait(5)
            finish_first.set()
            with pytest.raises(WalletError):
                original.result(timeout=5)
            assert wallet.snapshot(owner)["held"] == "0.0165"
            with sqlite_connection(db) as conn:
                states = conn.execute(
                    """SELECT ai_operations.state, ai_settlements.state FROM ai_operations
                       JOIN ai_settlements ON ai_operations.id = ai_settlements.operation_id
                       ORDER BY ai_operations.rowid"""
                ).fetchall()
                assert [tuple(row) for row in states] == [("reconciled", "released"), ("sending", "sending")]
        finally:
            finish_first.set()
            finish_second.set()
        retry.result(timeout=5)
    assert len(calls) == 2 and wallet.snapshot(owner)["balance"] == "2.99775"


def test_review_rejects_non_execution_when_provider_response_was_received(account):
    from src.services.admin_billing_service import resolve_pending

    _, wallet, owner = account
    AIPricingService().save(BASE, "fixture", "administrator", input_rate="10", output_rate="20", input_token_bound=1000)
    with usage_operation("criteria_edit", owner_id=owner, operation_key="received-without-usage") as journal:
        create_ai_response_sync(provider(lambda **kwargs: SimpleNamespace(usage=None)), "chat_completions", PARAMS)
    with pytest.raises(WalletError) as error:
        resolve_pending(owner, journal.id, "administrator", "confirmed_not_run", "fixture-case")
    assert error.value.code == "reconciliation_conflict"
    assert wallet.snapshot(owner)["pending"] == "0.0165"
    assert resolve_pending(owner, journal.id, "administrator", "platform_absorbed", "fixture-case")["operation_id"] == journal.id
    assert wallet.snapshot(owner)["available"] == "3.00"
