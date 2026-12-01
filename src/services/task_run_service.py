"""Durable run and analysis queue records shared by the console and its workers."""
from __future__ import annotations

import json
import time
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from uuid import uuid4

from src.infrastructure.persistence.sqlite_connection import init_schema, sqlite_connection
from src.services.ai_pricing_service import AIPricingService
from src.services.ai_usage_service import _normalized_usage
from src.services.wallet_service import format_rmb


RUN_LEASE_SECONDS = 45
RUN_HEARTBEAT_SECONDS = 10


def _now():
    return datetime.now(timezone.utc).isoformat()


def _clear_run_flag(conn, run_id):
    conn.execute(
        """UPDATE tasks SET is_running = 0 WHERE EXISTS (
           SELECT 1 FROM task_runs r WHERE r.id = ? AND r.task_id = tasks.id AND r.owner_id = tasks.owner_id)""",
        (run_id,),
    )


def _mark_interrupted_operations(conn, run_id):
    conn.execute(
        """UPDATE ai_settlements SET state = 'pending'
           WHERE state = 'sending' AND operation_id IN (SELECT id FROM ai_operations WHERE run_id = ?)""",
        (run_id,),
    )
    conn.execute(
        "UPDATE ai_operations SET state = 'pending_reconciliation' WHERE run_id = ? AND state = 'sending'",
        (run_id,),
    )


def _recover_expired_runs(conn, now):
    rows = conn.execute(
        "SELECT id FROM task_runs WHERE state IN ('queued', 'running') AND lease_until <= ?", (now,),
    ).fetchall()
    for row in rows:
        conn.execute(
            """UPDATE task_runs SET state = 'interrupted', error_code = 'worker_lease_expired', finished_at = ?
               WHERE id = ?""",
            (_now(), row["id"]),
        )
        _mark_interrupted_operations(conn, row["id"])
        _clear_run_flag(conn, row["id"])


def recover_expired_runs():
    with sqlite_connection() as conn:
        init_schema(conn)
        conn.execute("BEGIN IMMEDIATE")
        _recover_expired_runs(conn, time.time())
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=90)).isoformat()
        conn.execute(
            """UPDATE ai_settlements SET state = 'pending' WHERE state = 'sending' AND operation_id IN (
               SELECT o.id FROM ai_operations o
               WHERE o.run_id IS NULL AND o.created_at < ?
                 AND NOT EXISTS (SELECT 1 FROM ai_attempts a WHERE a.operation_id = o.id AND a.created_at >= ?))""",
            (cutoff, cutoff),
        )
        conn.execute(
            """UPDATE ai_operations SET state = 'pending_reconciliation' WHERE state = 'sending'
               AND id IN (SELECT operation_id FROM ai_settlements WHERE state = 'pending')"""
        )
        active = conn.execute("SELECT task_id FROM task_runs WHERE state IN ('queued', 'running')").fetchall()
        conn.commit()
    return {row["task_id"] for row in active}


def new_run(owner, task_id):
    run_id = uuid4().hex
    with sqlite_connection() as conn:
        init_schema(conn)
        conn.execute("BEGIN IMMEDIATE")
        now = time.time()
        _recover_expired_runs(conn, now)
        cursor = conn.execute(
            """INSERT OR IGNORE INTO task_runs(id, owner_id, task_id, state, started_at, lease_until)
               VALUES (?, ?, ?, 'queued', ?, ?)""",
            (run_id, owner, task_id, _now(), now + RUN_LEASE_SECONDS),
        )
        conn.commit()
    return run_id if cursor.rowcount else None


def start_run(run_id, owner, task_id):
    now = time.time()
    with sqlite_connection() as conn:
        cursor = conn.execute(
            """UPDATE task_runs SET state = 'running', lease_until = ?
               WHERE id = ? AND owner_id = ? AND task_id = ? AND state = 'queued' AND lease_until > ?""",
            (now + RUN_LEASE_SECONDS, run_id, owner, task_id, now),
        )
        conn.commit()
        return cursor.rowcount == 1


def renew_run(run_id):
    now = time.time()
    with sqlite_connection() as conn:
        cursor = conn.execute(
            "UPDATE task_runs SET lease_until = ? WHERE id = ? AND state = 'running' AND lease_until > ?",
            (now + RUN_LEASE_SECONDS, run_id, now),
        )
        conn.commit()
        return cursor.rowcount == 1


def finish_run(run_id, status, error=None, *, items=0):
    if not run_id:
        return
    with sqlite_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        changed = conn.execute(
            """UPDATE task_runs SET state = ?, error_code = ?, item_count = ?, finished_at = ?
               WHERE id = ? AND state IN ('queued', 'running')""",
            (status, error, items, _now(), run_id),
        ).rowcount
        if changed:
            _mark_interrupted_operations(conn, run_id)
            _clear_run_flag(conn, run_id)
        conn.commit()


def store_analysis_job(key, fingerprint, job):
    with sqlite_connection() as conn:
        cursor = conn.execute(
            """INSERT OR IGNORE INTO analysis_jobs(owner_id, task_id, operation_key, fingerprint, item_id, payload, state)
               VALUES (?, ?, ?, ?, ?, ?, 'queued')""",
            (job.owner_id, job.task_id, key, fingerprint, str(job.final_record["商品信息"]["商品ID"]),
             json.dumps(asdict(job), ensure_ascii=False)),
        )
        conn.commit()
        return cursor.rowcount > 0


def analysis_jobs(owner, task_id, fingerprint):
    with sqlite_connection() as conn:
        rows = conn.execute(
            """SELECT operation_key, item_id, payload, state FROM analysis_jobs
               WHERE owner_id = ? AND task_id = ? AND fingerprint = ? ORDER BY rowid""",
            (owner, task_id, fingerprint),
        ).fetchall()
    waiting = [json.loads(row["payload"]) for row in rows if row["state"] == "queued"]
    return {row["item_id"] for row in rows}, waiting


def finish_analysis_job(owner, key, state):
    with sqlite_connection() as conn:
        conn.execute(
            "UPDATE analysis_jobs SET state = ? WHERE owner_id = ? AND operation_key = ? AND state = 'queued'",
            (state, owner, key),
        )
        conn.commit()


def _attempts_for_task(conn, owner, task_id):
    return conn.execute(
        """SELECT o.run_id, o.purpose, o.price_version_id, o.model, o.provider_key, a.input_tokens,
                  a.usage_json, a.had_images, s.state, s.held, s.charged
           FROM ai_operations o JOIN ai_settlements s ON s.operation_id = o.id
           LEFT JOIN ai_attempts a ON a.id = o.selected_attempt_id
           WHERE o.owner_id = ? AND o.task_id = ?""",
        (owner, task_id),
    ).fetchall()


def _estimate(card, round_rows, rows):
    if not card:
        return None
    workloads = {}
    samples = {}
    for row in round_rows:
        if row["state"] == "settled":
            key = (row["purpose"], row["had_images"])
            workloads[key] = workloads.get(key, 0) + 1
    for row in rows:
        key = (row["purpose"], row["had_images"])
        if row["state"] != "settled" or key not in workloads:
            continue
        if (row["provider_key"], row["model"]) != (card.provider_key, card.model):
            continue
        had_images = bool(row["had_images"])
        usage = _normalized_usage(json.loads(row["usage_json"] or "{}"), card, had_images=had_images)
        exact = card.exact_micro_cost(usage, had_images=had_images) if usage is not None else None
        if exact is not None:
            samples.setdefault(key, []).append(exact)
    if not workloads or workloads.keys() - samples.keys():
        return None
    estimate = sum(sum(samples[key], Decimal(0)) / len(samples[key]) * count for key, count in workloads.items())
    amount = int((estimate * card.multiplier_bps / 10_000).to_integral_value(rounding=ROUND_HALF_UP))
    return {"amount": format_rmb(amount), "sample_count": sum(map(len, samples.values())),
            "price_version_id": card.id}


def task_costs(owner, task_id, *, base_url, model, limit=10):
    recover_expired_runs()
    card = AIPricingService().active(base_url, model)
    with sqlite_connection() as conn:
        conn.execute("BEGIN")
        runs = conn.execute(
            """SELECT id, state, error_code, item_count, started_at, finished_at FROM task_runs
               WHERE owner_id = ? AND task_id = ? ORDER BY started_at DESC LIMIT ?""",
            (owner, task_id, limit),
        ).fetchall()
        attempts = _attempts_for_task(conn, owner, task_id)
    by_run = {}
    for row in attempts:
        by_run.setdefault(row["run_id"], []).append(row)
    views = []
    for run in runs:
        group = by_run.get(run["id"], [])
        charged = sum(row["charged"] for row in group)
        held = sum(row["held"] for row in group)
        pending = sum(row["held"] for row in group if row["state"] == "pending"
                      or (row["state"] == "sending" and run["finished_at"]))
        views.append(dict(run) | {"charged": format_rmb(charged), "held": format_rmb(held),
                                  "pending": format_rmb(pending), "estimate": _estimate(card, group, attempts)})
    generation = by_run.get(None, [])
    return {"runs": views, "criteria_charged": format_rmb(sum(row["charged"] for row in generation))}
