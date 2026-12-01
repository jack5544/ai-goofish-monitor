"""Administrator-only read models and audited resolution of paid operations."""
from __future__ import annotations

import re
from datetime import datetime, timezone

from src.infrastructure.config.env_manager import env_manager
from src.infrastructure.persistence.sqlite_connection import init_schema, sqlite_connection
from src.services.task_run_service import recover_expired_runs, task_costs
from src.services.wallet_service import WalletError, WalletService, _touch_wallet, format_rmb


def _audit(conn, actor, owner, action, *, task_id=None, run_id=None, operation_id=None):
    conn.execute(
        """INSERT INTO admin_billing_audit(actor, owner_id, action, task_id, run_id, operation_id, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (actor, owner, action, task_id, run_id, operation_id, datetime.now(timezone.utc).isoformat()),
    )


def audit_wallet_read(actor, owner):
    with sqlite_connection() as conn:
        _audit(conn, actor, owner, "wallet_read")
        conn.commit()


def admin_user_support(owner, actor, *, limit, offset):
    recover_expired_runs()
    wallet = WalletService().snapshot(owner, limit=0)
    with sqlite_connection() as conn:
        rows = conn.execute(
            """SELECT id, task_name, keyword, decision_mode, enabled, is_running, cron,
                      max_pages, analyze_images, visual_filter_enabled, require_exact_title
               FROM tasks WHERE owner_id = ? ORDER BY id DESC LIMIT ? OFFSET ?""",
            (owner, limit, offset),
        ).fetchall()
        jobs = conn.execute(
            """SELECT j.id, json_extract(j.job_json, '$.status') AS state,
                      json_extract(j.job_json, '$.error_code') AS error_code,
                      o.id AS operation_id, s.state AS settlement_state
               FROM paid_generation_jobs j
               LEFT JOIN ai_operations o ON o.owner_id = j.owner_id AND o.job_id = j.id
               LEFT JOIN ai_settlements s ON s.operation_id = o.id
               WHERE j.owner_id = ? AND j.task_id IS NULL ORDER BY j.rowid DESC LIMIT 20""",
            (owner,),
        ).fetchall()
        _audit(conn, actor, owner, "support_user")
        conn.commit()
    wallet.pop("entries")
    return {"wallet": wallet, "tasks": [dict(row) for row in rows], "generation_jobs": [dict(row) for row in jobs]}


def admin_task_support(owner, task_id, actor, *, run_id, limit, offset):
    with sqlite_connection() as conn:
        init_schema(conn)
        task = conn.execute(
            """SELECT id, task_name, keyword, decision_mode, enabled, is_running, cron,
                      max_pages, analyze_images, visual_filter_enabled, require_exact_title
               FROM tasks WHERE owner_id = ? AND id = ?""", (owner, task_id),
        ).fetchone()
    if task is None:
        raise WalletError("task_not_found", "找不到该用户的任务。", 404)
    summary = task_costs(
        owner, task_id, base_url=env_manager.get_value("OPENAI_BASE_URL", ""),
        model=env_manager.get_value("OPENAI_MODEL_NAME", ""),
    )
    with sqlite_connection() as conn:
        conn.execute("BEGIN")
        if run_id is not None and not conn.execute(
            "SELECT 1 FROM task_runs WHERE id = ? AND owner_id = ? AND task_id = ?",
            (run_id, owner, task_id),
        ).fetchone():
            raise WalletError("run_not_found", "找不到该任务的运行记录。", 404)
        operations = conn.execute(
            """SELECT o.id, o.purpose, o.state, o.run_id, o.job_id, o.item_id,
                      o.price_version_id, o.provider_host, o.model, o.selected_attempt_id,
                      o.created_at, o.finished_at, s.held, s.reserved, s.charged, s.state AS settlement_state,
                      r.resolution
               FROM ai_operations o JOIN ai_settlements s ON s.operation_id = o.id
               LEFT JOIN ai_reconciliations r ON r.operation_id = o.id
               WHERE o.owner_id = ? AND o.task_id = ? AND (? IS NULL OR o.run_id = ?)
               ORDER BY o.created_at DESC, o.id DESC LIMIT ? OFFSET ?""",
            (owner, task_id, run_id, run_id, limit, offset),
        ).fetchall()
        views = [_operation(conn, row) for row in operations]
        # The write is part of the audited read, so no diagnostics are returned unless it commits.
        conn.commit()
        _audit(conn, actor, owner, "support_run" if run_id else "support_task", task_id=task_id, run_id=run_id)
        conn.commit()
    return {"task": dict(task), "summary": summary, "operations": views}


def _masked(identifier):
    if not identifier:
        return None
    suffix = re.sub(r"[^A-Za-z0-9]", "", identifier)[-5:]
    return f"…{suffix}" if suffix else "…"


def _operation(conn, operation):
    records = conn.execute(
        """SELECT a.id, a.ordinal, a.protocol, a.state, a.had_images, a.input_tokens, a.output_tokens,
                  a.cached_tokens, a.images, a.supplier_cost, a.request_id, a.response_id, a.error_kind,
                  a.http_status, r.risk_code
           FROM ai_attempts a LEFT JOIN ai_attempt_risks r ON r.attempt_id = a.id
           WHERE a.operation_id = ? ORDER BY a.ordinal""",
        (operation["id"],),
    ).fetchall()
    total = 0
    unknown = 0
    attempts = []
    for row in records:
        attempt = dict(row)
        attempt["request_ref"] = _masked(attempt.pop("request_id"))
        attempt["response_ref"] = _masked(attempt.pop("response_id"))
        cost = attempt.pop("supplier_cost")
        total += cost or 0
        unknown += cost is None and attempt["state"] != "rejected"
        attempt["supplier_cost"] = format_rmb(cost) if cost is not None else None
        attempts.append(attempt)
    result = dict(operation)
    for name in ("held", "reserved", "charged"):
        result[name] = format_rmb(result[name])
    result.update(supplier_known=format_rmb(total), unknown_attempts=unknown, attempts=attempts)
    return result


def resolve_pending(owner, operation_id, actor, resolution, evidence_ref):
    # References are opaque case/statement identifiers supplied after administrator review.
    with sqlite_connection() as conn:
        init_schema(conn)
        conn.execute("BEGIN IMMEDIATE")
        record = conn.execute(
            """SELECT s.state, s.result_json, s.held, o.task_id, o.run_id
               FROM ai_settlements s JOIN ai_operations o ON o.id = s.operation_id
               WHERE s.operation_id = ? AND s.owner_id = ? AND o.owner_id = ?""",
            (operation_id, owner, owner),
        ).fetchone()
        if record is None:
            raise WalletError("operation_not_found", "找不到此用户的调用记录。", 404)
        prior = conn.execute(
            "SELECT * FROM ai_reconciliations WHERE operation_id = ?", (operation_id,),
        ).fetchone()
        if prior is not None:
            if (prior["resolution"], prior["evidence_ref"]) != (resolution, evidence_ref):
                raise WalletError("reconciliation_conflict", "该调用已有核对结论。")
            return dict(prior)
        if record["state"] != "pending":
            raise WalletError("reconciliation_conflict", "当前调用状态与核对结论不一致。")
        if resolution == "confirmed_not_run" and (record["result_json"] is not None or conn.execute(
            "SELECT 1 FROM ai_attempts WHERE operation_id = ? AND state = 'received' LIMIT 1", (operation_id,),
        ).fetchone()):
            raise WalletError("reconciliation_conflict", "供应商响应已记录，无法标为未执行。")
        new_state = "released" if resolution == "confirmed_not_run" else "settled"
        conn.execute(
            "UPDATE ai_settlements SET state = ?, held = 0 WHERE operation_id = ?",
            (new_state, operation_id),
        )
        conn.execute(
            "UPDATE ai_operations SET state = 'reconciled' WHERE id = ?", (operation_id,),
        )
        if record["held"]:
            _touch_wallet(conn, owner)
        conn.execute(
            """INSERT INTO ai_reconciliations(operation_id, actor, resolution, evidence_ref, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            (operation_id, actor, resolution, evidence_ref, datetime.now(timezone.utc).isoformat()),
        )
        _audit(conn, actor, owner, "reconcile", task_id=record["task_id"], run_id=record["run_id"],
               operation_id=operation_id)
        result = conn.execute("SELECT * FROM ai_reconciliations WHERE operation_id = ?", (operation_id,)).fetchone()
        conn.commit()
        return dict(result)
