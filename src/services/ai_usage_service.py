"""One journal operation per AI decision, with an entry for every outbound request."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from uuid import uuid4

from src.infrastructure.persistence.sqlite_connection import init_schema, sqlite_connection
from src.services.ai_billing_service import (
    close_unaccepted, finalize, has_unresolved_attempt, operation_record, pending_error, reserve, write_receipt,
)
from src.services.wallet_service import WalletError
from src.services.ai_pricing_service import AIPricingService, Usage, provider_identity
from src.services.web_session_service import ADMIN_USER_ID

_current = ContextVar("ai_usage_operation", default=None)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _field(value, key, default=None):
    return value.get(key, default) if isinstance(value, Mapping) else getattr(value, key, default)


def _counters(value, depth=0):
    if callable(getattr(value, "model_dump", None)):
        value = value.model_dump()
    elif hasattr(value, "__dict__"):
        value = vars(value)
    if depth > 3 or not isinstance(value, Mapping):
        return None
    result = {}
    for key, item in value.items():
        if not isinstance(key, str) or len(key) > 60:
            continue
        if type(item) is int and abs(item) <= 10**12:
            result[key] = item
        elif nested := _counters(item, depth + 1):
            result[key] = nested
    return result


def _normalized_usage(raw, card, *, had_images):
    if not raw:
        return None
    mode = "input" if "input_tokens" in raw else "prompt"
    details = raw.get(f"{mode}_tokens_details")
    cached = details.get("cached_tokens") if isinstance(details, dict) else None
    if cached is None:
        if card and card.cached_rate not in (None, card.input_rate) and raw.get(f"{mode}_tokens") != 0:
            return None
        cached = 0
    if had_images and card and card.image_rate is not None and isinstance(details, dict) and details.get("image_tokens", 0):
        # Token-inclusive and separate image accounting must not overlap.
        return None
    try:
        usage = Usage(
            raw.get(f"{mode}_tokens"), raw.get("output_tokens", raw.get("completion_tokens")),
            cached, raw.get("image_count"),
        )
    except ValueError:
        return None
    total = raw.get("total_tokens")
    if total is not None and total != usage.input_tokens + usage.output_tokens:
        return None
    return usage


def _has_images(value):
    if isinstance(value, (list, tuple)):
        return any(_has_images(part) for part in value)
    if isinstance(value, dict):
        return value.get("type") in ("image_url", "input_image") or any(_has_images(part) for part in value.values())
    return False


class UsageOperation:
    def __init__(self, purpose, owner_id, task_id, job_id, item_id, run_id, base_url, operation_key):
        self.id = uuid4().hex
        self.purpose = purpose
        self.owner_id = owner_id
        self.task_id = task_id
        self.job_id = job_id
        self.item_id = item_id
        self.run_id = run_id
        self.base_url = base_url
        self.operation_key = operation_key
        self.paid = owner_id != ADMIN_USER_ID
        self.output_bound = None
        self.image_bound = None
        self.ordinal = 0
        self.card = None
        self.last_received = None
        self.selected = None

    def replay(self):
        if not self.paid or not self.operation_key:
            return None
        with sqlite_connection() as conn:
            init_schema(conn)
            conn.execute("BEGIN IMMEDIATE")
            record = operation_record(conn, self.owner_id, self.operation_key)
            if record is None:
                return None
            result = finalize(conn, record)
            conn.commit()
            return result

    def attempt(self, client, mode, params):
        model = str(params.get("model") or "")
        base_url = str(getattr(client, "base_url", "") or self.base_url or "")
        try:
            provider_key, host = provider_identity(base_url)
        except ValueError:
            provider_key = host = None
        if self.ordinal == 0:
            self.card = AIPricingService().active(base_url, model) if provider_key else None
            self.provider_key, self.model = provider_key, model
        elif (self.provider_key, self.model) != (provider_key, model):
            raise ValueError("AI operation supplier/model changed between attempts")
        request_hash = hashlib.sha256(json.dumps(params, sort_keys=True, default=str).encode()).hexdigest()
        attempt_id = uuid4().hex
        with sqlite_connection() as conn:
            if self.ordinal == 0:
                init_schema(conn)
            if self.paid:
                conn.execute("BEGIN IMMEDIATE")
            if self.ordinal == 0:
                conn.execute(
                    """INSERT INTO ai_operations
                    (id, owner_id, purpose, task_id, job_id, item_id, run_id, provider_key,
                    provider_host, model, price_version_id, state, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'sending', ?)""",
                    (self.id, self.owner_id, self.purpose, self.task_id, self.job_id, self.item_id, self.run_id,
                     provider_key, host, model, self.card.id if self.card else None, _now()),
                )
            if self.paid:
                self.output_bound, self.image_bound = reserve(conn, self, self.card, params)
            conn.execute(
                """INSERT INTO ai_attempts(id, operation_id, ordinal, protocol, request_hash,
                   had_images, state, created_at) VALUES (?, ?, ?, ?, ?, ?, 'sending', ?)""",
                (attempt_id, self.id, self.ordinal + 1, mode, request_hash, int(_has_images(params)), _now()),
            )
            conn.commit()
        self.ordinal += 1
        self.last_received = None
        return attempt_id

    def received(self, attempt_id, response, params):
        raw = _counters(_field(response, "usage"))
        had_images = _has_images(params)
        usage = _normalized_usage(raw, self.card, had_images=had_images)
        exact = self.card.exact_micro_cost(usage, had_images=had_images) if self.card and usage else None
        costs = self.card.costs(usage, had_images=had_images) if exact is not None else None
        if costs and max(costs) > 2**63 - 1:
            costs = None
        over_bound = self.paid and usage is not None and (
            usage.input_tokens > self.card.input_token_bound or usage.output_tokens > self.output_bound
            or (usage.images is not None and usage.images > self.image_bound)
        )
        with sqlite_connection() as conn:
            conn.execute(
                """UPDATE ai_attempts SET state = 'received', usage_json = ?, input_tokens = ?,
                   output_tokens = ?, cached_tokens = ?, images = ?, supplier_cost = ?, supplier_exact = ?,
                   request_id = ?, response_id = ?, reported_model = ?, finished_at = ? WHERE id = ?""",
                (json.dumps(raw) if raw is not None else None,
                 usage.input_tokens if usage else None, usage.output_tokens if usage else None,
                 usage.cached_tokens if usage else None, usage.images if usage else None,
                 costs[0] if costs else None, str(exact) if costs else None,
                 _field(response, "_request_id"), _field(response, "id"), _field(response, "model"),
                 _now(), attempt_id),
            )
            if over_bound:
                conn.execute("INSERT INTO ai_attempt_risks VALUES (?, 'usage_over_bound')", (attempt_id,))
            conn.commit()
        self.last_received = attempt_id


    def failed(self, attempt_id, exc):
        status = getattr(exc, "status_code", None)
        state = "rejected" if type(status) is int and 400 <= status < 500 and status != 408 else "unknown"
        with sqlite_connection() as conn:
            conn.execute(
                """UPDATE ai_attempts SET state = ?, error_kind = ?, http_status = ?,
                   request_id = ?, finished_at = ? WHERE id = ?""",
                (state, type(exc).__name__, status if type(status) is int else None,
                 getattr(exc, "request_id", None), _now(), attempt_id),
            )
            conn.commit()

        return pending_error() if self.paid and state == "unknown" else None

    def accept(self, result=None):
        self.selected = self.last_received
        if not self.paid:
            return result
        if self.selected is None or result is None:
            raise WalletError("ai_no_valid_result", "该次 AI 请求未取得有效判断。")
        with sqlite_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            write_receipt(conn, self.id, self.selected, result)
            conn.commit()
        return self.replay()

    def link_task(self, task_id):
        if self.ordinal or self.paid:
            with sqlite_connection() as conn:
                conn.execute(
                    """UPDATE ai_operations SET task_id = ? WHERE owner_id = ?
                       AND (id = ? OR (job_id = ? AND purpose = 'criteria_generation'))""",
                    (task_id, self.owner_id, self.id, self.job_id),
                )
                conn.commit()

    def close(self):
        if not self.ordinal:
            return
        with sqlite_connection() as conn:
            if self.paid:
                conn.execute("BEGIN IMMEDIATE")
            pending = has_unresolved_attempt(conn, self.id)
            if self.paid:
                if conn.execute("SELECT 1 FROM ai_reconciliations WHERE operation_id = ?", (self.id,)).fetchone():
                    return
                record = conn.execute("SELECT * FROM ai_settlements WHERE operation_id = ?", (self.id,)).fetchone()
                pending = pending or record["state"] == "pending"
                close_unaccepted(conn, record, pending=pending)
            state = "pending_reconciliation" if pending else "succeeded" if self.selected else "failed"
            conn.execute(
                "UPDATE ai_operations SET state = ?, selected_attempt_id = ?, finished_at = ? WHERE id = ?",
                (state, self.selected, _now(), self.id),
            )
            conn.commit()


@contextmanager
def usage_operation(purpose, *, owner_id=ADMIN_USER_ID, task_id=None, job_id=None, item_id=None, run_id=None, base_url=None, operation_key=None):
    existing = _current.get()
    if existing is not None:
        yield existing
        return
    journal = UsageOperation(purpose, owner_id, task_id, job_id, item_id, run_id, base_url, operation_key)
    token = _current.set(journal)
    try:
        yield journal
    finally:
        _current.reset(token)
        journal.close()


def current_usage_operation():
    return _current.get()
