import asyncio
from types import SimpleNamespace

import pytest

from src.infrastructure.persistence.sqlite_connection import sqlite_connection
from src.services.ai_pricing_service import AIPricingService
from src.services.ai_request_compat import create_ai_response_async, create_ai_response_sync

BASE = "https://supplier.example.invalid/v1"
MODEL = "demo"


def test_protocol_fallback_and_repair_keep_each_attempt_and_original_price(tmp_path, monkeypatch):
    from src.services.ai_usage_service import usage_operation

    db = str(tmp_path / "usage.sqlite3")
    monkeypatch.setenv("APP_DATABASE_FILE", db)
    pricing = AIPricingService(db)
    first = pricing.save(BASE, MODEL, "administrator", input_rate="10", output_rate="20", cached_rate="2")
    params = {"model": MODEL, "messages": [{"content": "private prompt"}]}

    async def reject(**kwargs):
        raise SimpleNamespaceError(404)

    async def respond(**kwargs):
        return SimpleNamespace(
            id="resp-log", _request_id="req-log", model=MODEL,
            usage={"input_tokens": 100, "output_tokens": 25, "input_tokens_details": {"cached_tokens": 50}},
        )

    client = SimpleNamespace(base_url=BASE, chat=SimpleNamespace(completions=SimpleNamespace(create=reject)),
                             responses=SimpleNamespace(create=respond))

    async def operation():
        with usage_operation("criteria_generation", job_id="job-1") as journal:
            with pytest.raises(SimpleNamespaceError):
                await create_ai_response_async(client, "chat_completions", params)
            await create_ai_response_async(client, "responses", params)
            pricing.save(BASE, MODEL, "administrator", input_rate="900", output_rate="1000")
            await create_ai_response_async(client, "responses", params)
            journal.accept()

    asyncio.run(operation())
    with sqlite_connection(db) as conn:
        op = dict(conn.execute("SELECT * FROM ai_operations").fetchone())
        rows = [dict(row) for row in conn.execute("SELECT * FROM ai_attempts ORDER BY ordinal")]
    assert op["job_id"] == "job-1" and op["owner_id"] == "administrator"
    assert op["price_version_id"] == first.id and op["selected_attempt_id"] == rows[-1]["id"]
    assert [row["state"] for row in rows] == ["rejected", "received", "received"]
    assert [row["supplier_cost"] for row in rows] == [None, 1100, 1100]
    assert rows[-1]["request_id"] == "req-log" and rows[-1]["response_id"] == "resp-log"
    assert "private prompt" not in str([op, rows])


def test_missing_usage_is_unknown_while_explicit_zero_is_countable(tmp_path, monkeypatch):
    from src.services.ai_usage_service import usage_operation
    db = str(tmp_path / "usage.sqlite3")
    monkeypatch.setenv("APP_DATABASE_FILE", db)
    AIPricingService(db).save(BASE, MODEL, "administrator", input_rate="10", output_rate="20")
    usage = iter((None, {"prompt_tokens": 0, "completion_tokens": 0}))
    client = SimpleNamespace(base_url=BASE, chat=SimpleNamespace(completions=SimpleNamespace(
        create=lambda **kwargs: SimpleNamespace(usage=next(usage), model=MODEL),
    )))
    for _ in range(2):
        with usage_operation("connection_test") as journal:
            create_ai_response_sync(client, "chat_completions", {"model": MODEL})
            journal.accept()
    with sqlite_connection(db) as conn:
        rows = conn.execute("SELECT state, supplier_cost FROM ai_attempts ORDER BY rowid").fetchall()
        states = conn.execute("SELECT state FROM ai_operations ORDER BY rowid").fetchall()
    assert [tuple(row) for row in rows] == [("received", None), ("received", 0)]
    assert [row[0] for row in states] == ["pending_reconciliation", "succeeded"]


class SimpleNamespaceError(Exception):
    def __init__(self, status):
        self.status_code = status
        super().__init__("private upstream error")


def test_ambiguous_cache_or_image_accounting_is_pending(tmp_path, monkeypatch):
    from src.services.ai_usage_service import usage_operation

    db = str(tmp_path / "usage.sqlite3")
    monkeypatch.setenv("APP_DATABASE_FILE", db)
    pricing = AIPricingService(db)
    pricing.save(BASE, MODEL, "administrator", input_rate="10", output_rate="20", cached_rate="2", image_rate="0.03")
    usage = iter((
        {"prompt_tokens": 100, "completion_tokens": 25},
        {"prompt_tokens": 100, "completion_tokens": 25, "prompt_tokens_details": {"cached_tokens": "0"}},
        {"prompt_tokens": 100, "completion_tokens": 25, "prompt_tokens_details": {"cached_tokens": 0}},
        {"prompt_tokens": 100, "completion_tokens": 25, "image_count": 1,
         "prompt_tokens_details": {"cached_tokens": 0, "image_tokens": 30}},
        {"prompt_tokens": 100, "completion_tokens": 25, "image_count": 1,
         "prompt_tokens_details": {"cached_tokens": 0, "image_tokens": 0}},
    ))
    client = SimpleNamespace(base_url=BASE, chat=SimpleNamespace(completions=SimpleNamespace(
        create=lambda **kwargs: SimpleNamespace(usage=next(usage), model=MODEL),
    )))
    for index in range(5):
        params = {"model": MODEL}
        if index >= 3:
            params["messages"] = [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "image"}}]}]
        with usage_operation("item_analysis") as journal:
            create_ai_response_sync(client, "chat_completions", params)
            journal.accept()
    with sqlite_connection(db) as conn:
        costs = conn.execute("SELECT supplier_cost FROM ai_attempts ORDER BY rowid").fetchall()
        states = conn.execute("SELECT state FROM ai_operations ORDER BY rowid").fetchall()
    assert [row[0] for row in costs] == [None, None, 1500, None, 31500]
    assert [row[0] for row in states] == [
        "pending_reconciliation", "pending_reconciliation", "succeeded", "pending_reconciliation", "succeeded",
    ]
