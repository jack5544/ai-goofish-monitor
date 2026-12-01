"""RMB wallet. Every balance change and its immutable receipt share one transaction."""
from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from uuid import uuid4

from src.infrastructure.persistence.sqlite_connection import init_schema, sqlite_connection
from src.services.web_session_service import hash_secret

MICRO = 1_000_000
TRIAL_AMOUNT = 3 * MICRO
TRIAL_BUDGET = 300 * MICRO
PREVIEW_TTL = 300


class WalletError(ValueError):
    def __init__(self, code: str, message: str, status: int = 409):
        super().__init__(message)
        self.code = code
        self.status = status


def format_rmb(amount: int) -> str:
    sign = "-" if amount < 0 else ""
    whole, fraction = divmod(abs(amount), MICRO)
    return f"{sign}{whole}.{fraction:06d}".rstrip("0").ljust(len(f"{sign}{whole}.") + 2, "0")


def parse_funding_amount(text: str) -> int:
    if not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,2})?", text):
        raise WalletError("invalid_amount", "请输入合法的人民币金额，最多两位小数。", 422)
    whole, _, cents = text.partition(".")
    amount = int(whole) * MICRO + int(cents.ljust(2, "0")) * 10_000
    if not amount:
        raise WalletError("invalid_amount", "入账金额必须大于零。", 422)
    return amount


def _wallet(conn, user_id):
    row = conn.execute(
        """SELECT u.id, u.email, u.verified_at, COALESCE(w.balance, 0) AS balance,
                  COALESCE(w.version, 0) AS version
           FROM platform_users u LEFT JOIN wallets w ON w.user_id = u.id WHERE u.id = ?""",
        (user_id,),
    ).fetchone()
    if row is None:
        raise WalletError("user_not_found", "找不到该用户。", 404)
    return row


def _held(conn, user_id):
    row = conn.execute(
        """SELECT COALESCE(SUM(s.held), 0),
                  COALESCE(SUM(CASE WHEN s.state = 'pending' OR (s.state = 'sending' AND EXISTS (
                      SELECT 1 FROM ai_attempts a WHERE a.operation_id = s.operation_id
                      AND a.state = 'unknown')) THEN s.held ELSE 0 END), 0)
           FROM ai_settlements s WHERE s.owner_id = ?""",
        (user_id,),
    ).fetchone()
    return row[0], row[1]


def _touch_wallet(conn, user_id):
    conn.execute(
        """INSERT INTO wallets(user_id, balance, version) VALUES (?, 0, 1)
           ON CONFLICT(user_id) DO UPDATE SET version = version + 1""",
        (user_id,),
    )


def _post(conn, entry_id, user_id, kind, amount, actor, *, receipt=None, reason=None, reversed_entry_id=None):
    wallet = _wallet(conn, user_id)
    balance = wallet["balance"] + amount
    if balance < _held(conn, user_id)[0]:
        raise WalletError("insufficient_balance", "当前余额不足以冲正，请人工核对。")
    conn.execute(
        """INSERT INTO wallets(user_id, balance, version) VALUES (?, ?, 1)
           ON CONFLICT(user_id) DO UPDATE SET balance = excluded.balance, version = version + 1""",
        (user_id, balance),
    )
    conn.execute(
        """INSERT INTO wallet_entries(id, user_id, kind, amount, balance_after, actor,
                  receipt, reason, reversed_entry_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (entry_id, user_id, kind, amount, balance, actor, receipt, reason, reversed_entry_id,
         datetime.now(timezone.utc).isoformat()),
    )


def grant_registration(conn, user_id: str, email: str) -> int:
    """Run inside the same write transaction as creation of the verified user."""
    identity = hash_secret(email)
    if existing := conn.execute(
        "SELECT amount FROM registration_grants WHERE identity_hash = ?", (identity,)
    ).fetchone():
        return existing["amount"]
    spent = conn.execute("SELECT COALESCE(SUM(amount), 0) FROM registration_grants").fetchone()[0]
    amount = TRIAL_AMOUNT if spent + TRIAL_AMOUNT <= TRIAL_BUDGET else 0
    conn.execute(
        "INSERT INTO registration_grants(user_id, identity_hash, amount) VALUES (?, ?, ?)",
        (user_id, identity, amount),
    )
    if amount:
        _post(conn, uuid4().hex, user_id, "registration_gift", amount, "system")
    return amount


def _entry(row, *, admin=False):
    result = {key: row[key] for key in ("id", "kind", "created_at", "reversed_entry_id")}
    result.update(amount=format_rmb(row["amount"]), balance_after=format_rmb(row["balance_after"]))
    if admin:
        result.update({key: row[key] for key in ("user_id", "actor", "receipt", "reason")})
    return result


class WalletService:
    def __init__(self, db_path: str | None = None, *, clock=time.time):
        self.db_path = db_path
        self.clock = clock

    def users(self, limit, offset):
        with sqlite_connection(self.db_path) as conn:
            init_schema(conn)
            rows = conn.execute(
                """SELECT u.id, u.email, u.verified_at, COALESCE(w.balance, 0) AS balance,
                          (SELECT COUNT(*) FROM tasks t WHERE t.owner_id = u.id) AS task_count,
                          (SELECT COALESCE(SUM(s.held), 0) FROM ai_settlements s WHERE s.owner_id = u.id) AS held
                   FROM platform_users u LEFT JOIN wallets w ON w.user_id = u.id
                   ORDER BY u.verified_at DESC, u.id LIMIT ? OFFSET ?""",
                (limit, offset),
            ).fetchall()
            return [dict(
                id=row["id"], email=row["email"], verified_at=row["verified_at"], state="verified",
                balance=format_rmb(row["balance"]), held=format_rmb(row["held"]),
                available=format_rmb(row["balance"] - row["held"]), task_count=row["task_count"],
            ) for row in rows]

    def snapshot(self, user_id, *, admin=False, limit=50, offset=0):
        with sqlite_connection(self.db_path) as conn:
            init_schema(conn)
            conn.execute("BEGIN")
            wallet = _wallet(conn, user_id)
            grant = conn.execute("SELECT amount FROM registration_grants WHERE user_id = ?", (user_id,)).fetchone()
            entries = conn.execute(
                """SELECT * FROM wallet_entries WHERE user_id = ?
                   ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?""",
                (user_id, limit, offset),
            ).fetchall()
            held, pending = _held(conn, user_id)
            return dict(
                held=format_rmb(held), pending=format_rmb(pending), available=format_rmb(wallet["balance"] - held),
                balance=format_rmb(wallet["balance"]), version=wallet["version"],
                registration_gift=("not_applicable" if grant is None else "granted" if grant["amount"] else "exhausted"),
                entries=[_entry(entry, admin=admin) for entry in entries],
            )

    def preview(self, user_id, actor, kind, *, amount=None, receipt=None, reason=None, reversed_entry_id=None):
        with sqlite_connection(self.db_path) as conn:
            init_schema(conn)
            conn.execute("BEGIN IMMEDIATE")
            wallet = _wallet(conn, user_id)
            receipt = (receipt or "").strip().upper() or None
            reason = (reason or "").strip() or None
            if kind == "correction":
                if not reason or not reversed_entry_id or amount is not None or receipt:
                    raise WalletError("invalid_correction", "请选择原流水并填写冲正原因。", 422)
                original = conn.execute(
                    """SELECT amount FROM wallet_entries WHERE id = ? AND user_id = ?
                       AND kind IN ('recharge', 'gift', 'compensation')""",
                    (reversed_entry_id, user_id),
                ).fetchone()
                if not original:
                    raise WalletError("entry_not_found", "找不到可冲正的原流水。", 404)
                delta = -original["amount"]
            else:
                if reversed_entry_id or (kind == "recharge" and not receipt) or (
                    kind != "recharge" and (receipt or not reason)
                ):
                    raise WalletError("invalid_funding", "请填写对应的收款凭据或发放原因。", 422)
                delta = parse_funding_amount(amount or "")
            self._check_duplicate(conn, receipt, reversed_entry_id)
            if wallet["balance"] + delta < _held(conn, user_id)[0]:
                raise WalletError("insufficient_balance", "当前余额不足以冲正，请人工核对。")
            preview_id = uuid4().hex
            expires = int(self.clock()) + PREVIEW_TTL
            conn.execute(
                """INSERT INTO funding_previews VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (preview_id, user_id, kind, delta, wallet["version"], wallet["balance"],
                 actor, receipt, reason, reversed_entry_id, expires),
            )
            conn.commit()
            return dict(id=preview_id, user_id=user_id, email=wallet["email"], kind=kind,
                        amount=format_rmb(delta), receipt=receipt, reason=reason,
                        reversed_entry_id=reversed_entry_id,
                        balance_before=format_rmb(wallet["balance"]),
                        balance_after=format_rmb(wallet["balance"] + delta), expires_at=expires)

    @staticmethod
    def _check_duplicate(conn, receipt, reversed_entry_id):
        if receipt and conn.execute("SELECT 1 FROM wallet_entries WHERE receipt = ?", (receipt,)).fetchone():
            raise WalletError("receipt_duplicate", "此收款凭据已经入账。")
        if reversed_entry_id and conn.execute(
            "SELECT 1 FROM wallet_entries WHERE reversed_entry_id = ?", (reversed_entry_id,)
        ).fetchone():
            raise WalletError("entry_already_reversed", "该流水已经冲正。")

    def confirm(self, preview_id, actor):
        with sqlite_connection(self.db_path) as conn:
            init_schema(conn)
            conn.execute("BEGIN IMMEDIATE")
            preview = conn.execute("SELECT * FROM funding_previews WHERE id = ? AND actor = ?", (preview_id, actor)).fetchone()
            if preview is None:
                raise WalletError("preview_not_found", "找不到该入账预览。", 404)
            if existing := conn.execute("SELECT * FROM wallet_entries WHERE id = ?", (preview_id,)).fetchone():
                return _entry(existing, admin=True)
            if preview["expires_at"] <= int(self.clock()):
                raise WalletError("preview_expired", "预览已过期，请重新预览。")
            self._check_duplicate(conn, preview["receipt"], preview["reversed_entry_id"])
            if _wallet(conn, preview["user_id"])["version"] != preview["version"]:
                raise WalletError("preview_stale", "余额已有变化，请重新预览。")
            _post(conn, preview_id, preview["user_id"], preview["kind"], preview["amount"], actor,
                  receipt=preview["receipt"], reason=preview["reason"], reversed_entry_id=preview["reversed_entry_id"])
            result = _entry(conn.execute("SELECT * FROM wallet_entries WHERE id = ?", (preview_id,)).fetchone(), admin=True)
            conn.commit()
            return result
