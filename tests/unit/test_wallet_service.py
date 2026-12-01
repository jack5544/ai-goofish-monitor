from concurrent.futures import ThreadPoolExecutor
import sqlite3

import pytest

from src.infrastructure.persistence.sqlite_connection import sqlite_connection
from src.services.user_service import InvalidVerification, UserService
from src.services.wallet_service import WalletError, WalletService, format_rmb, parse_funding_amount


def test_registration_counts_budget_under_concurrency(tmp_path, monkeypatch):
    # Cost of hashing is unrelated to the 101 SQLite registration transactions.
    monkeypatch.setattr("src.services.user_service._derive_password", lambda *_: "fixture")
    db = str(tmp_path / "wallet.sqlite3")
    users = UserService(db)

    def register(i):
        email = f"user{i}@example.invalid"
        code = users.issue_verification(email)
        grant = users.verify_registration(email, code, "fixture-password")
        assert users.issue_verification(email) is None
        with pytest.raises(InvalidVerification):
            users.verify_registration(email, code, "fixture-password")
        return grant

    for i in range(99):
        assert register(i) == 3_000_000
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(register, (99, 100))) == [0, 3_000_000]

    with sqlite_connection(db) as conn:
        assert tuple(conn.execute("SELECT COUNT(*), SUM(amount) FROM registration_grants").fetchone()) == (101, 300_000_000)
        assert conn.execute("SELECT SUM(balance) FROM wallets").fetchone()[0] == 300_000_000
        assert conn.execute("SELECT COUNT(*) FROM wallet_entries").fetchone()[0] == 100


def test_registration_rolls_back_identity_and_token_on_ledger_failure(tmp_path, monkeypatch):
    db = str(tmp_path / "rollback.sqlite3")
    users = UserService(db)
    email = "rollback@example.invalid"
    code = users.issue_verification(email)

    def broken(*args):
        raise RuntimeError("ledger failure")

    with monkeypatch.context() as patch:
        patch.setattr("src.services.user_service.grant_registration", broken)
        with pytest.raises(RuntimeError, match="ledger failure"):
            users.verify_registration(email, code, "fixture-password")
    assert users.authenticate(email, "fixture-password") is None
    assert users.verify_registration(email, code, "fixture-password") == 3_000_000


def test_manual_funding_concurrency_and_immutable_audit(tmp_path):
    db = str(tmp_path / "funding.sqlite3")
    users = UserService(db)
    for email in ("a@example.invalid", "b@example.invalid"):
        users.verify_registration(email, users.issue_verification(email), "fixture-password")
    ws = WalletService(db)
    a, b = [u["id"] for u in ws.users(20, 0)]
    pa = ws.preview(a, "administrator", "recharge", amount="0.01", receipt="Ref-1")
    pb = ws.preview(b, "administrator", "recharge", amount="0.01", receipt="ref-1")

    def commit(preview):
        try:
            return ws.confirm(preview["id"], "administrator")
        except WalletError as exc:
            return exc.code

    with ThreadPoolExecutor(2) as pool:
        outcomes = list(pool.map(commit, (pa, pb)))
    winner = next(row for row in outcomes if isinstance(row, dict))
    assert outcomes.count("receipt_duplicate") == 1
    assert ws.confirm(winner["id"], "administrator") == winner
    assert winner["amount"] == "0.01" and winner["balance_after"] == "3.01"
    assert winner["actor"] == "administrator"
    with sqlite_connection(db) as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM wallet_entries WHERE id = ?", (winner["id"],))


def test_stale_expired_preview_and_correction(tmp_path):
    db = str(tmp_path / "correct.sqlite3")
    users = UserService(db)
    email = "correct@example.invalid"
    users.verify_registration(email, users.issue_verification(email), "fixture-password")
    now = [1000]
    ws = WalletService(db, clock=lambda: now[0])
    uid = ws.users(1, 0)[0]["id"]
    expired = ws.preview(uid, "administrator", "gift", amount="3.20", reason="gift")
    now[0] += 301
    with pytest.raises(WalletError) as caught:
        ws.confirm(expired["id"], "administrator")
    assert caught.value.code == "preview_expired"
    stale = ws.preview(uid, "administrator", "gift", amount="3.20", reason="gift")
    other = ws.preview(uid, "administrator", "compensation", amount="1.25", reason="support")
    entry = ws.confirm(other["id"], "administrator")
    with pytest.raises(WalletError) as caught:
        ws.confirm(stale["id"], "administrator")
    assert caught.value.code == "preview_stale"
    correction = ws.preview(uid, "administrator", "correction", reason="duplicate", reversed_entry_id=entry["id"])
    corrected = ws.confirm(correction["id"], "administrator")
    assert corrected["amount"] == "-1.25" and corrected["reversed_entry_id"] == entry["id"]
    assert ws.snapshot(uid)["balance"] == "3.00"
    with pytest.raises(WalletError) as caught:
        ws.preview(uid, "administrator", "correction", reason="duplicate", reversed_entry_id=entry["id"])
    assert caught.value.code == "entry_already_reversed"


def test_rmb_precision_and_invalid_input():
    assert parse_funding_amount("12.34") == 12_340_000
    assert format_rmb(5) == "0.000005"
    assert format_rmb(-500_000) == "-0.50"
    for bad in ("0", "-1", "1.000", "NaN", "1e8", "1,000", "1\\x"):
        with pytest.raises(WalletError):
            parse_funding_amount(bad)
