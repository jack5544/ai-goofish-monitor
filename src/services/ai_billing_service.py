"""Atomic reservation, receipt recovery and settlement for paid AI operations."""
from __future__ import annotations

import hashlib
import json
import time
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP

from src.services.ai_pricing_service import Usage
from src.services.wallet_service import WalletError, _held, _post, _touch_wallet, _wallet


def operation_key(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def request_image_count(value):
    if isinstance(value, (list, tuple)):
        return sum(request_image_count(part) for part in value)
    if isinstance(value, dict):
        if value.get("type") in ("image_url", "input_image"):
            return 1
        return sum(request_image_count(part) for part in value.values())
    return 0


def request_bound(card, params):
    output = params.get("max_output_tokens", params.get("max_tokens"))
    if not card or not card.input_token_bound or type(output) is not int or not 0 < output <= 10**12:
        raise WalletError("billing_configuration_required", "请联系管理员核对模型费率和供应商用量上界。")
    images = request_image_count(params)
    cached = card.input_token_bound if Decimal(card.cached_rate or card.input_rate) > Decimal(card.input_rate) else 0
    usage = Usage(card.input_token_bound, output, cached, images)
    exact = card.exact_micro_cost(usage, had_images=bool(images))
    amount = int((exact * card.multiplier_bps / 10_000).to_integral_value(rounding=ROUND_CEILING))
    if amount > 2**63 - 1:
        raise WalletError("billing_configuration_required", "供应商费率和用量上界超出可记账范围。")
    return amount, output, images


def operation_record(conn, owner_id, key):
    return conn.execute(
        "SELECT * FROM ai_settlements WHERE owner_id = ? AND operation_key = ? AND state != 'released'",
        (owner_id, key),
    ).fetchone()


def pending_error():
    return WalletError("ai_pending_reconciliation", "该 AI 请求正在核对，暂停重复发送。")


def reserve(conn, operation, card, params):
    if not operation.operation_key:
        raise WalletError("billing_operation_required", "缺少 AI 请求的业务标识。")
    if operation.run_id:
        active = conn.execute(
            "SELECT 1 FROM task_runs WHERE id = ? AND owner_id = ? AND task_id = ? AND state = 'running' AND lease_until > ?",
            (operation.run_id, operation.owner_id, operation.task_id, time.time()),
        ).fetchone()
        if active is None:
            raise WalletError("task_run_interrupted", "任务运行已经中断。")
    amount, output, images = request_bound(card, params)
    existing = operation_record(conn, operation.owner_id, operation.operation_key)
    if existing and existing["operation_id"] != operation.id:
        raise pending_error()
    if existing and (existing["state"] != "sending" or has_unresolved_attempt(conn, operation.id)):
        raise pending_error()
    held = existing["held"] if existing else 0
    if amount > held:
        wallet = _wallet(conn, operation.owner_id)
        if wallet["balance"] - _held(conn, operation.owner_id)[0] < amount - held:
            raise WalletError("insufficient_balance", "可用余额不足，补充余额后可以继续。")
        _touch_wallet(conn, operation.owner_id)
    if existing:
        conn.execute("UPDATE ai_settlements SET held = MAX(held, ?), reserved = MAX(reserved, ?) WHERE operation_id = ?",
                     (amount, amount, operation.id))
    else:
        conn.execute(
            """INSERT INTO ai_settlements(operation_id, owner_id, operation_key, state, held, reserved)
               VALUES (?, ?, ?, 'sending', ?, ?)""",
            (operation.id, operation.owner_id, operation.operation_key, amount, amount),
        )
    return output, images


def has_unresolved_attempt(conn, operation_id):
    return conn.execute(
        """SELECT 1 FROM ai_attempts a WHERE a.operation_id = ? AND (
           a.state IN ('sending', 'unknown') OR (a.state = 'received' AND a.supplier_cost IS NULL)
           OR EXISTS (SELECT 1 FROM ai_attempt_risks r WHERE r.attempt_id = a.id)) LIMIT 1""",
        (operation_id,),
    ).fetchone() is not None


def write_receipt(conn, operation_id, attempt_id, result):
    record = conn.execute("SELECT state FROM ai_settlements WHERE operation_id = ?", (operation_id,)).fetchone()
    if record["state"] not in ("sending", "pending"):
        raise pending_error()
    pending = record["state"] == "pending" or has_unresolved_attempt(conn, operation_id)
    conn.execute(
        """UPDATE ai_settlements SET result_json = ?, state = ?
           WHERE operation_id = ? AND state IN ('sending', 'pending')""",
        (json.dumps(result, ensure_ascii=False, allow_nan=False), "pending" if pending else "receipt", operation_id),
    )
    conn.execute(
        "UPDATE ai_operations SET selected_attempt_id = ?, state = ? WHERE id = ?",
        (attempt_id, "pending_reconciliation" if pending else "succeeded", operation_id),
    )


def finalize(conn, record):
    if record["state"] == "settled":
        if record["result_json"] is None:
            raise WalletError("ai_no_valid_result", "该次请求已核对，暂无可恢复的分析结果。")
        return json.loads(record["result_json"])
    if record["state"] != "receipt":
        raise pending_error()
    operation_id = record["operation_id"]
    row = conn.execute(
        """SELECT a.supplier_exact, p.multiplier_bps
           FROM ai_operations o JOIN ai_attempts a ON a.id = o.selected_attempt_id
           JOIN ai_price_versions p ON p.id = o.price_version_id WHERE o.id = ?""",
        (operation_id,),
    ).fetchone()
    charge = int((Decimal(row["supplier_exact"]) * row["multiplier_bps"] / 10_000).to_integral_value(rounding=ROUND_HALF_UP))
    if charge > record["held"]:
        raise pending_error()
    conn.execute(
        "UPDATE ai_settlements SET state = 'settled', held = 0, charged = ? WHERE operation_id = ?",
        (charge, operation_id),
    )
    if charge:
        _post(conn, operation_id, record["owner_id"], "ai_charge", -charge, "system")
    elif record["held"]:
        _touch_wallet(conn, record["owner_id"])
    return json.loads(record["result_json"])


def close_unaccepted(conn, record, *, pending):
    if record["state"] != "sending":
        return
    conn.execute(
        "UPDATE ai_settlements SET state = ?, held = ? WHERE operation_id = ?",
        ("pending" if pending else "released", record["held"] if pending else 0, record["operation_id"]),
    )
    if record["held"] and not pending:
        _touch_wallet(conn, record["owner_id"])
