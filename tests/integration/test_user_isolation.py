
"""The default console routes enforce identity even when object IDs are known."""
from contextlib import ExitStack
from io import BytesIO

from PIL import Image

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from src.api import dependencies as deps
from src.api.routes import auth
from src.app import app
from src.infrastructure.persistence.sqlite_connection import sqlite_connection
from src.infrastructure.persistence.storage_names import build_result_filename, task_storage_key
from src.services.result_storage_service import _save_result_record_sync, load_processed_item_ids


@pytest.fixture
def console_clients(tmp_path, monkeypatch, api_context):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_DATABASE_FILE", str(tmp_path / "app.sqlite3"))
    monkeypatch.setenv("WEB_REGISTRATION_ENABLED", "1")
    monkeypatch.setenv("WEB_SMTP_HOST", "fixture.invalid")
    monkeypatch.setenv("WEB_SMTP_FROM", "console@example.invalid")
    deliveries = {}
    monkeypatch.setattr(auth, "send_registration_email", deliveries.__setitem__)
    auth.reset_login_rate_limiter()
    deps.set_web_session_service(None)

    try:
        with ExitStack() as stack:
            # No lifespan scheduler or real crawler. The real application/router/auth
            # composition and SQLite repositories remain in use.
            for dependency, factory in api_context["app"].dependency_overrides.items():
                monkeypatch.setitem(app.dependency_overrides, dependency, factory)
            clients = []
            for _ in range(3):
                client = TestClient(app)
                stack.callback(client.close)
                clients.append(client)
            yield (*clients, deliveries)
    finally:
        deps.set_web_session_service(None)
        auth.reset_login_rate_limiter()


def signup(client, deliveries, email):
    assert client.post("/auth/register", json={"email": email, "role": "admin"}).status_code == 202
    assert client.post("/auth/status", json={"username": email, "password": "fixture-passphrase"}).status_code == 401
    verification = {"email": email, "code": deliveries[email], "password": "fixture-passphrase", "role": "admin"}
    assert client.post("/auth/register/verify", json=verification).status_code == 201
    assert client.post("/auth/register/verify", json=verification).status_code == 400
    login = client.post("/auth/status", json={"username": email.upper(), "password": "fixture-passphrase"})
    assert login.status_code == 200, login.text
    assert login.json()["role"] == "user"
    return login.json()["user_id"], {"X-CSRF-Token": login.json()["csrf_token"]}


def task_payload():
    return {"task_name": "Shared", "keyword": "camera", "decision_mode": "keyword", "keyword_rules": ["camera"]}


def test_verified_users_isolate_tasks_results_and_other_routes(console_clients):
    a, b, admin, deliveries = console_clients
    assert admin.get("/api/tasks").status_code == 401
    with pytest.raises(WebSocketDisconnect):
        with admin.websocket_connect("/ws"):
            pass

    owner_a, headers_a = signup(a, deliveries, "a@example.invalid")
    owner_b, headers_b = signup(b, deliveries, "b@example.invalid")
    assert owner_a != owner_b
    assert a.get("/auth/session").json()["user_id"] == owner_a
    assert a.post("/api/tasks/generate", json=task_payload()).status_code == 403
    assert a.post("/api/tasks/", headers=headers_a, json={**task_payload(), "decision_mode": "ai",
                  "description": "camera"}).status_code == 422
    assert a.get("/api/settings/ai").status_code == 403
    assert a.get("/static/current.png").status_code == 403
    assert a.get("/api/tasks/visual-references/irrelevant").status_code == 404
    png = BytesIO()
    Image.new("RGB", (2, 2)).save(png, format="PNG")
    upload = a.post("/api/tasks/visual-references/upload", headers=headers_a, content=png.getvalue())
    assert upload.status_code == 201, upload.text
    image_url = "/api/tasks/visual-references/" + upload.json()["reference_id"]
    assert a.get(image_url).content == png.getvalue()
    assert b.get(image_url).status_code == 404
    assert a.post("/api/tasks/generate", headers=headers_a, json={
        **task_payload(), "account_strategy": "fixed", "account_state_file": "state/some.json",
    }).status_code == 403

    tasks = []
    for client, owner, headers in [(a, owner_a, headers_a), (b, owner_b, headers_b)]:
        created = client.post("/api/tasks/generate", headers=headers, json={**task_payload(), "owner_id": "administrator"})
        assert created.status_code == 200, created.text
        task = created.json()["task"]
        assert task["owner_id"] == owner
        tasks.append(task)

    task_a, task_b = tasks
    assert task_a["id"] != task_b["id"]
    assert [row["id"] for row in a.get("/api/tasks").json()] == [task_a["id"]]
    assert a.get(f'/api/tasks/{task_b["id"]}').status_code == 404
    assert a.patch(f'/api/tasks/{task_b["id"]}', headers=headers_a, json={"enabled": False}).status_code == 404
    assert a.get(f'/api/logs/tail?task_id={task_b["id"]}').status_code == 403
    assert a.post(f'/api/tasks/start/{task_b["id"]}', headers=headers_a).status_code == 404
    assert a.post(f'/api/tasks/start/{task_a["id"]}', headers=headers_a).status_code == 200

    keys = [task_storage_key(t["keyword"], t["owner_id"], t["id"]) for t in tasks]
    for key in keys:
        assert not load_processed_item_ids(key)
        assert _save_result_record_sync({
            "搜索关键字": "camera", "任务名称": "Shared", "爬取时间": "2026-12-01T08:00:00",
            "商品信息": {"商品ID": "1", "商品标题": "camera", "商品链接": "https://example.invalid/item/1"},
        }, key)
        assert load_processed_item_ids(key) == {"1"}

    f_a, f_b = map(build_result_filename, keys)
    assert a.get("/api/results/files").json() == {"files": [f_a]}
    assert a.get(f"/api/results/{f_a}").json()["total_items"] == 1
    assert a.get(f"/api/results/files/{f_a}").status_code == 200
    assert a.get(f"/api/results/files/{f_b}").status_code == 404
    assert a.get(f"/api/results/{f_b}/export").status_code == 404
    assert a.delete(f"/api/results/files/{f_b}", headers=headers_a).status_code == 404
    assert b.get(f"/api/results/{f_b}").json()["total_items"] == 1
    owned = a.post("/api/tasks/generate", headers=headers_a, json=task_payload()).json()["task"]
    other_key = task_storage_key(owned["keyword"], owner_a, owned["id"])
    assert _save_result_record_sync({
        "搜索关键字": "camera", "任务名称": "Shared", "爬取时间": "2026-12-01T09:00:00",
        "商品信息": {"商品ID": "2", "商品标题": "camera", "商品链接": "https://example.invalid/item/2"},
    }, other_key)
    dashboard = a.get("/api/dashboard/summary").json()
    assert dashboard["summary"]["scanned_items"] == 2
    assert {row["task_id"]: row["filename"] for row in dashboard["task_summaries"]} == {
        task_a["id"]: f_a, owned["id"]: build_result_filename(other_key),
    }

    assert admin.post("/auth/status", json={"username": "admin", "password": "admin123"}).status_code == 200
    assert admin.get("/api/results/files").json() == {"files": []}
    assert admin.get("/api/tasks").json() == []
    assert admin.get(f"/api/results/{f_b}").status_code == 404


def test_disabled_and_expired_registration(console_clients, monkeypatch):
    a, _, _, deliveries = console_clients
    monkeypatch.setenv("WEB_REGISTRATION_ENABLED", "0")
    assert a.get("/auth/registration").json() == {"enabled": False}
    assert a.post("/auth/register", json={"email": "expired@example.invalid"}).status_code == 404
    monkeypatch.setenv("WEB_REGISTRATION_ENABLED", "1")
    email = "expired@example.invalid"
    assert a.post("/auth/register", json={"email": email}).status_code == 202
    with sqlite_connection() as conn:
        conn.execute("UPDATE email_verifications SET expires_at = 0 WHERE email = ?", (email,))
        conn.commit()
    assert a.post("/auth/register/verify", json={
        "email": email, "code": deliveries[email], "password": "fixture-passphrase",
    }).status_code == 400


def test_runtime_notifications_follow_session_owner(console_clients, monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock

    from src.api.routes import websocket
    from src.services.web_session_service import SESSION_COOKIE_NAME

    a, b, _, deliveries = console_clients
    owner_a, _ = signup(a, deliveries, "events-a@example.invalid")
    signup(b, deliveries, "events-b@example.invalid")
    sockets = [AsyncMock(), AsyncMock()]
    active = {sock: client.cookies.get(SESSION_COOKIE_NAME) for sock, client in zip(sockets, (a, b))}
    monkeypatch.setattr(websocket, "active_connections", active)

    event = {"id": 9, "is_running": True}
    asyncio.run(websocket.broadcast_message("task_status_changed", event, owner_id=owner_a))
    sockets[0].send_json.assert_awaited_once_with({"type": "task_status_changed", "data": event})
    sockets[1].send_json.assert_not_awaited()

    assert a.post("/auth/logout").status_code == 204
    asyncio.run(websocket.broadcast_message("task_status_changed", event, owner_id=owner_a))
    sockets[0].close.assert_awaited_once_with(code=1008)
    assert sockets[0] not in active
    sockets[1].send_json.assert_not_awaited()


def test_manual_funding_moves_balance_through_default_routes(console_clients):
    a, b, admin, deliveries = console_clients
    a_id, a_csrf = signup(a, deliveries, "wallet-a@example.invalid")
    b_id, _ = signup(b, deliveries, "wallet-b@example.invalid")
    assert a.get("/api/wallet").json()["balance"] == "3.00"
    assert a.get("/api/wallet").json()["entries"][0]["kind"] == "registration_gift"
    assert a.get(f"/api/admin/users/{b_id}/wallet").status_code == 403
    url = f"/api/admin/users/{a_id}/funding/preview"
    body = {"kind": "recharge", "amount": "12.30", "receipt": "wallet-demo-01"}
    assert a.post(url, json=body, headers=a_csrf).status_code == 403
    login = admin.post("/auth/status", json={"username": "admin", "password": "admin123"})
    headers = {"X-CSRF-Token": login.json()["csrf_token"]}
    assert {row["id"] for row in admin.get("/api/admin/users").json()["users"]} == {a_id, b_id}
    assert admin.post(url, json=body).status_code == 403
    created = admin.post(url, json=body, headers=headers)
    assert created.status_code == 201, created.text
    proposal = created.json()
    assert proposal["balance_before"] == "3.00" and proposal["balance_after"] == "15.30"
    assert a.get("/api/wallet").json()["balance"] == "3.00"
    confirm = f"/api/admin/funding/{proposal['id']}/confirm"
    assert a.post(confirm, headers=a_csrf).status_code == 403
    posted = admin.post(confirm, headers=headers)
    assert posted.status_code == 200, posted.text
    assert posted.json() == admin.post(confirm, headers=headers).json()
    new = a.get("/api/wallet", params={"user_id": b_id}).json()
    assert new["balance"] == "15.30"
    assert [row["amount"] for row in new["entries"]] == ["12.30", "3.00"]
    assert "receipt" not in new["entries"][0]
    assert b.get("/api/wallet").json()["balance"] == "3.00"

def test_provider_prices_are_admin_only_and_match_saved_supplier(console_clients, monkeypatch):
    a, _, admin, deliveries = console_clients
    signup(a, deliveries, "price-member@example.invalid")
    settings = "/api/settings/ai/pricing"
    monkeypatch.setenv("OPENAI_BASE_URL", "https://meter.example.invalid/v1?opaque=fixture")
    monkeypatch.setenv("OPENAI_MODEL_NAME", "model-fixture")
    assert a.get(settings).status_code == 403
    response = admin.post("/auth/status", json={"username": "admin", "password": "admin123"})
    headers = {"X-CSRF-Token": response.json()["csrf_token"]}
    target = admin.get(settings).json()["target"]["token"]
    payload = {"target": target, "input_rate": "2.35", "output_rate": "15", "cached_rate": "0.05"}
    assert admin.put(settings, json=payload).status_code == 403
    first = admin.put(settings, headers=headers, json=payload)
    assert first.status_code == 200, first.text
    card = first.json()["pricing"]
    assert card["model"] == "model-fixture"
    assert card["provider_host"] == "meter.example.invalid"
    assert card["input_rate"] == "2.35" and card["multiplier_bps"] == 15000
    assert "opaque" not in first.text and "provider_key" not in card
    assert admin.get(settings).json() == first.json()
    monkeypatch.setenv("OPENAI_MODEL_NAME", "another-model")
    assert admin.get(settings).json()["pricing"] is None
    assert admin.put(settings, headers=headers, json=payload).status_code == 409
    assert admin.get(settings).json()["pricing"] is None


def test_paid_generation_and_criteria_edit_use_owned_persistent_receipts(console_clients, monkeypatch):
    import json
    import time
    from pathlib import Path

    import httpx
    from openai import AsyncOpenAI

    from src.infrastructure.external.ai_client import AIClient
    from src.services.ai_pricing_service import AIPricingService
    from src.services.task_generation_service import TaskGenerationService

    a, b, _, deliveries = console_clients
    owner, headers = signup(a, deliveries, "paid-a@example.invalid")
    signup(b, deliveries, "paid-b@example.invalid")
    base = "https://fixture.example.invalid/v1"
    model = "metered"
    monkeypatch.setenv("OPENAI_BASE_URL", base)
    monkeypatch.setenv("OPENAI_MODEL_NAME", model)
    AIPricingService().save(base, model, "administrator", input_rate="10", output_rate="20", input_token_bound=10_000)
    prompts = Path("prompts")
    prompts.mkdir()
    (prompts / "macbook_criteria.txt").write_text("Standard fixture example.", encoding="utf-8")
    calls = []

    def respond(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, headers={"x-request-id": f"req-{len(calls)}"}, json={
            "id": f"answer-{len(calls)}", "object": "chat.completion", "created": 1, "model": model,
            "usage": {"prompt_tokens": 100, "completion_tokens": 25, "total_tokens": 125},
            "choices": [{"index": 0, "message": {"role": "assistant", "content": f"Only accept fixture {len(calls)}."},
                         "finish_reason": "stop"}],
        })

    def init_transport(client):
        return AsyncOpenAI(api_key="fixture", base_url=base, max_retries=0, http_client=httpx.AsyncClient(
            transport=httpx.MockTransport(respond),
        ))

    monkeypatch.setattr(AIClient, "_initialize_client", init_transport)
    monkeypatch.setattr(AIClient, "_load_settings", lambda client: setattr(
        client, "settings", type("FixtureSettings", (), {
            "model_name": model, "enable_response_format": False, "enable_thinking": False,
        })(),
    ))
    generated = a.post("/api/tasks/generate", headers=headers, json={
        **task_payload(), "decision_mode": "ai", "description": "Find my fixture camera.", "owner_id": "administrator",
    })
    assert generated.status_code == 202, generated.text
    job_id = generated.json()["job"]["job_id"]
    url = "/api/tasks/generate-jobs/" + job_id
    assert b.get(url).status_code == 404
    for _ in range(100):
        job = a.get(url).json()["job"]
        if job["status"] in ("failed", "completed"):
            break
        time.sleep(.025)
    assert job["status"] == "completed", job
    task = job["task"]
    assert task["owner_id"] == owner
    assert (prompts / "users" / owner) == Path(task["ai_prompt_criteria_file"]).parent
    assert Path(task["ai_prompt_criteria_file"]).read_text(encoding="utf-8") == "Only accept fixture 1."
    import asyncio
    restored = asyncio.run(TaskGenerationService().get_job(job_id, owner_id=owner))
    assert restored.status == "completed" and restored.task.id == task["id"]

    task_url = f"/api/tasks/{task['id']}"
    edited = a.patch(task_url, headers=headers, json={"description": "Require a different fixture model."})
    assert edited.status_code == 200, edited.text
    repeat = a.patch(task_url, headers=headers, json={"description": "Require a different fixture model."})
    assert repeat.status_code == 200, repeat.text
    assert len(calls) == 2
    assert Path(edited.json()["task"]["ai_prompt_criteria_file"]).read_text(encoding="utf-8") == "Only accept fixture 2."
    assert b.get(task_url + "/runs").status_code == 404
    assert a.get(task_url + "/runs").json() == {"runs": [], "criteria_charged": "0.0045"}
    assert a.get("/api/wallet").json()["available"] == "2.9955"
    assert b.get("/api/wallet").json()["available"] == "3.00"
    with sqlite_connection() as conn:
        rows = conn.execute("SELECT purpose, job_id, owner_id, task_id FROM ai_operations ORDER BY rowid").fetchall()
    assert [tuple(row) for row in rows] == [
        ("criteria_generation", job_id, owner, task["id"]), ("criteria_edit", None, owner, task["id"]),
    ]


def test_admin_user_support_keeps_scope_audit_and_pending_receipt(console_clients):
    from types import SimpleNamespace

    from src.services.ai_pricing_service import AIPricingService
    from src.services.ai_request_compat import create_ai_response_sync
    from src.services.ai_usage_service import usage_operation
    from src.services.task_run_service import finish_run, new_run, start_run
    from src.services.wallet_service import WalletError

    a, b, admin, deliveries = console_clients
    owner_a, csrf_a = signup(a, deliveries, "support-a@example.invalid")
    owner_b, csrf_b = signup(b, deliveries, "support-b@example.invalid")
    task_a = a.post("/api/tasks/generate", headers=csrf_a, json=task_payload()).json()["task"]
    task_b = b.post("/api/tasks/generate", headers=csrf_b, json=task_payload()).json()["task"]
    login = admin.post("/auth/status", json={"username": "admin", "password": "admin123"})
    admin_csrf = {"X-CSRF-Token": login.json()["csrf_token"]}
    base = "https://supplier.example.invalid/v1"
    AIPricingService().save(base, "fixture", "administrator", input_rate="10", output_rate="20", input_token_bound=1000)
    run = new_run(owner_a, task_a["id"])
    assert start_run(run, owner_a, task_a["id"])

    def response(**parameters):
        return SimpleNamespace(
            id="response-private-00001", _request_id="req-private-00001", model="fixture",
            usage={"prompt_tokens": 100, "completion_tokens": 25},
        )

    client = SimpleNamespace(base_url=base, chat=SimpleNamespace(completions=SimpleNamespace(create=response)))
    params = {"model": "fixture", "max_tokens": 50, "messages": [{"content": "private-prompt-fixture"}]}
    with usage_operation("item_analysis", owner_id=owner_a, task_id=task_a["id"], run_id=run,
                         item_id="1", operation_key="one") as operation:
        create_ai_response_sync(client, "chat_completions", params)
        operation.accept({"reason": "private-result-fixture", "is_recommended": False})

    def lost(**parameters):
        raise TimeoutError("Bearer private-secret-fixture")

    client.chat.completions.create = lost
    with pytest.raises(WalletError), usage_operation(
        "item_analysis", owner_id=owner_a, task_id=task_a["id"], run_id=run, item_id="2", operation_key="two",
    ):
        create_ai_response_sync(client, "chat_completions", params)
    finish_run(run, "pending_reconciliation", "ai_pending_reconciliation")

    base_path = f"/api/admin/users/{owner_a}/support"
    assert a.get(base_path).status_code == 403 and b.get(base_path).status_code == 403
    summary = admin.get(base_path).json()
    users = {row["id"]: row for row in admin.get("/api/admin/users").json()["users"]}
    assert users[owner_a]["task_count"] == users[owner_b]["task_count"] == 1
    assert users[owner_a]["verified_at"] and users[owner_a]["state"] == "verified"
    assert users[owner_a]["available"] == "2.98125"
    assert [item["id"] for item in summary["tasks"]] == [task_a["id"]]
    assert summary["wallet"]["available"] == "2.98125"
    assert admin.get(f"/api/admin/users/{owner_a}/wallet").status_code == 200
    assert admin.get(base_path + f"/tasks/{task_b['id']}").status_code == 404
    detail_path = base_path + f"/tasks/{task_a['id']}"
    detail_response = admin.get(detail_path, params={"run_id": run})
    assert detail_response.status_code == 200
    for secret in ("private-prompt-fixture", "private-result-fixture", "private-secret-fixture", "req-private-00001"):
        assert secret not in detail_response.text
    detail = detail_response.json()
    assert detail["summary"]["runs"][0]["id"] == run
    expenses = detail["operations"]
    assert [(item["state"], item["charged"], item["supplier_known"]) for item in expenses] == [
        ("pending_reconciliation", "0.00", "0.00"), ("succeeded", "0.00225", "0.0015"),
    ]
    assert expenses[0]["unknown_attempts"] == 1 and expenses[1]["attempts"][0]["request_ref"] == "…00001"
    op_url = base_path + f"/operations/{expenses[0]['id']}/reconcile"
    payload = {"resolution": "platform_absorbed", "evidence_ref": "provider-case-123"}
    assert a.post(op_url, headers=csrf_a, json=payload).status_code == 403
    assert admin.post(op_url, json=payload).status_code == 403
    confirmed = admin.post(op_url, headers=admin_csrf, json=payload)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json() == admin.post(op_url, headers=admin_csrf, json=payload).json()
    assert admin.post(op_url, headers=admin_csrf, json=payload | {"evidence_ref": "different-case"}).status_code == 409
    assert a.get("/api/wallet").json()["available"] == "2.99775"
    with sqlite_connection() as conn:
        audit = conn.execute("SELECT action, owner_id FROM admin_billing_audit ORDER BY rowid").fetchall()
    assert [tuple(row) for row in audit] == [
        ("support_user", owner_a), ("wallet_read", owner_a), ("support_run", owner_a), ("reconcile", owner_a),
    ]
