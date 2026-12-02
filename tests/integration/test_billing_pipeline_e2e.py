"""Default app + real subprocess + SQLite against local mailbox, search and provider fixtures."""
from __future__ import annotations

import base64
import json
import re
import sys
import time
from collections import Counter
from contextlib import ExitStack
from io import BytesIO
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from src.api import dependencies
from src.api.routes import auth
from src.app import app, process_service, scheduler_service
from src.infrastructure.persistence.sqlite_connection import sqlite_connection
from src.infrastructure.persistence.storage_names import build_result_filename, task_storage_key

REPO = Path(__file__).resolve().parents[2]
MODEL = "billing-fixture"


@pytest.fixture()
def provider():
    requests = []
    reference_requests = []
    counts = Counter()

    class Supplier(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["content-length"])))
            text = json.dumps(payload["messages"], ensure_ascii=False)
            item = re.search(r'"商品ID": "(\d+)"', text.replace(r'\"', '"'))
            key = item[1] if item else "visual" if "label 为 match" in text else "criteria"
            requests.append((key, "image_url" in text, self.path))
            counts[key] += 1
            if "以下是用户参考图" in text:
                reference_requests.append(payload["messages"][0]["content"])
            tokens = 1500 if key in {"106", "107"} else 100
            if key == "criteria":
                content = '{"requirements":["Find a complete fixture camera.","44码"]}'
            elif key == "visual":
                content = '{"label":"uncertain","reason":"关键特征不可见"}'
            elif key == "104" and counts[key] == 1:
                content = "malformed result"
            else:
                accepted = key not in {"102", "103"}
                checks = [
                    {"id": 1, "status": "match" if accepted else "unknown", "source": "listing_text", "evidence": "fixture camera"},
                    {"id": 2, "status": "match", "source": "listing_text", "evidence": "44码"},
                ]
                if "以下是用户参考图" in text:
                    checks.append({"id": 3, "status": "match", "source": "listing_photo", "image_index": 1, "evidence": "目标款式构造一致"})
                content = json.dumps({
                    "prompt_version": "v1", "is_recommended": accepted,
                    "reason": "fixture unsure" if key == "103" else "fixture assessment",
                    "risk_tags": [], "criteria_analysis": {"seller_type": "个人", "checks": checks},
                })
            body = json.dumps({
                "id": f"response-{len(requests)}", "object": "chat.completion", "created": 1, "model": MODEL,
                "usage": {"prompt_tokens": tokens, "completion_tokens": 25, "total_tokens": tokens + 25},
                "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("x-request-id", f"wire-fixture-{len(requests):06}")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Supplier) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", requests, reference_requests
        finally:
            server.shutdown()
            worker.join(timeout=5)


def _eventually(check, *, timeout=60):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(.05)
    raise AssertionError("timed out waiting for the persisted state")


def test_paid_two_page_collection_from_signup_to_funding_recovery(tmp_path, monkeypatch, provider):
    monkeypatch.chdir(tmp_path)
    pages = tmp_path / "pages.json"
    base_url, requests, reference_requests = provider
    for name, value in {
        "APP_DATABASE_FILE": str(tmp_path / "app.sqlite3"),
        "OPENAI_BASE_URL": base_url,
        "OPENAI_MODEL_NAME": MODEL,
        "OPENAI_API_KEY": "local-only",
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
        "PYTHONPATH": str(REPO),
        "WEB_REGISTRATION_ENABLED": "1",
        "WEB_SMTP_HOST": "fixture.invalid",
        "WEB_SMTP_FROM": "console@example.invalid",
        "SKIP_AI_ANALYSIS": "false",
        "AI_ANALYSIS_CONCURRENCY": "1",
        "SPIDER_DEBUG_LIMIT": "0",
        "BILLING_FIXTURE_PAGES": str(pages),
        "BILLING_FIXTURE_SEARCH_TEMPLATE": str(REPO / "tests/fixtures/search_results.json"),
    }.items():
        monkeypatch.setenv(name, value)
    workers = REPO / "tests" / "fixtures" / "billing_offline_worker.py"
    original_command = process_service._build_spawn_command
    monkeypatch.setattr(process_service, "_build_spawn_command", lambda task, run: [
        sys.executable, "-u", str(workers), *original_command(task, run)[3:],
    ])
    (tmp_path / "xianyu_state.json").write_text("{}", encoding="utf-8")
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "base_prompt.txt").write_text("Fixture base analysis. " * 7 + "{{CRITERIA_SECTION}}", encoding="utf-8")
    (tmp_path / "prompts" / "macbook_criteria.txt").write_text("Fixture criteria template.", encoding="utf-8")
    emails = {}
    monkeypatch.setattr(auth, "send_registration_email", emails.__setitem__)
    auth.reset_login_rate_limiter()
    dependencies.set_web_session_service(None)

    def register(client, email):
        assert client.post("/auth/register", json={"email": email}).status_code == 202
        assert client.post("/auth/register/verify", json={
            "email": email, "code": emails[email], "password": "fixture-passphrase",
        }).status_code == 201
        result = client.post("/auth/status", json={"username": email, "password": "fixture-passphrase"})
        assert result.status_code == 200, result.text
        profile = result.json()
        assert profile["role"] == "user"
        assert client.get("/api/wallet").json()["available"] == "3.00"
        return profile["user_id"], {"X-CSRF-Token": profile["csrf_token"]}

    def product(id, title=None, *, image=False):
        return {"id": str(id), "title": title or f"fixture camera {id} 44码", "image": image}

    with ExitStack() as stack:
        a = stack.enter_context(TestClient(app))
        b = TestClient(app)
        admin = TestClient(app)
        for client in (b, admin):
            client.portal = a.portal
            stack.callback(client.close)
        stack.callback(auth.reset_login_rate_limiter)
        stack.callback(dependencies.set_web_session_service, None)
        owner_a, a_headers = register(a, "pipeline-a@example.invalid")
        owner_b, b_headers = register(b, "pipeline-b@example.invalid")
        auth_result = admin.post("/auth/status", json={"username": "admin", "password": "admin123"})
        admin_headers = {"X-CSRF-Token": auth_result.json()["csrf_token"]}
        pricing_url = "/api/settings/ai/pricing"
        target = admin.get(pricing_url).json()["target"]["token"]
        rate_ok = admin.put(pricing_url, headers=admin_headers, json={
            "target": target, "input_rate": "500", "output_rate": "0", "input_token_bound": 2000,
        })
        assert rate_ok.status_code == 200, rate_ok.text

        task_payload = {"task_name": "fixture camera", "keyword": "fixture camera", "max_pages": 2,
                        "free_shipping": False, "personal_only": False, "require_exact_title": True}
        created = a.post("/api/tasks/generate", headers=a_headers, json=task_payload | {
            "decision_mode": "ai", "description": "Find a complete fixture camera. 44码", "analyze_images": True,
            "cron": "0 9 1 1 *", "owner_id": "administrator",
        })
        assert created.status_code == 202, created.text
        job_url = "/api/tasks/generate-jobs/" + created.json()["job"]["job_id"]
        assert b.get(job_url).status_code == 404

        def terminal_job():
            job = a.get(job_url).json()["job"]
            return job if job["status"] in {"completed", "failed"} else None

        job = _eventually(terminal_job)
        assert job["status"] == "completed", job
        task = job["task"]
        task_id = task["id"]
        assert task["owner_id"] == owner_a and task["require_exact_title"]
        assert a.get("/api/wallet").json()["available"] == "2.925"

        def run(client, headers, task_id, search_pages, *, scheduled=False):
            pages.write_text(json.dumps(search_pages), encoding="utf-8")
            summary_url = f"/api/tasks/{task_id}/runs"
            prior = {row["id"] for row in client.get(summary_url).json()["runs"]}
            if scheduled:
                a.portal.call(scheduler_service._run_task, task_id, task["task_name"])
            else:
                response = client.post(f"/api/tasks/start/{task_id}", headers=headers)
                assert response.status_code == 200, response.text

            def finished():
                with sqlite_connection() as conn:
                    rows = conn.execute("SELECT id FROM task_runs WHERE task_id = ? AND finished_at IS NOT NULL", (task_id,))
                    return next((row[0] for row in rows if row[0] not in prior), None)

            run_id = _eventually(finished)
            _eventually(lambda: not process_service.is_running(task_id))
            ended = next(row for row in client.get(summary_url).json()["runs"] if row["id"] == run_id)
            logs = "\n".join(path.read_text(encoding="utf-8") for path in Path("logs").glob("*.log"))
            assert ended["state"] in {"completed", "paused_balance"}, logs
            assert "clearly incompatible item must not be fetched" not in logs
            return ended

        mismatching_size = product(198, "fixture camera 41码") | {"forbid_details": True}
        page_one = [product(101, image=True), product(199, "unrelated accessory"), mismatching_size, product(102)]
        page_two = [product(101, image=True), product(103), product(104)]
        first = run(a, a_headers, task_id, [page_one, page_two])
        assert first["charged"] == "0.30" and first["item_count"] == 4
        assert Counter(key for key, _, _ in requests) == {"criteria": 1, "101": 1, "102": 1, "103": 1, "104": 2}
        assert any(key == "101" and image for key, image, _ in requests)

        filename = build_result_filename(task_storage_key(task["keyword"], owner_a, task_id))
        result_url = "/api/results/" + filename
        visible = a.get(result_url, params={"ai_recommended_only": True}).json()
        assert {row["商品信息"]["商品ID"] for row in visible["items"]} == {"101", "104"}
        all_rows = a.get(result_url).json()["items"]
        assert {row["商品信息"]["商品ID"] for row in all_rows} == {"101", "104"}
        with sqlite_connection() as conn:
            processed = conn.execute("SELECT item_id FROM result_items WHERE result_filename = ?", (filename,))
            assert {item for (item,) in processed} == {"101", "102", "103", "104"}
        assert b.get(result_url).status_code == 404

        next_run = run(a, a_headers, task_id, [[product(101), product(105)], [product(104)]], scheduled=True)
        assert next_run["charged"] == "0.075" and next_run["item_count"] == 1
        empty = run(a, a_headers, task_id, [[product(101)], [product(105)]])
        assert empty["charged"] == "0.00" and empty["item_count"] == 0 and empty["estimate"] is None

        paused = run(a, a_headers, task_id, [[product(106)], [product(107)]])
        assert paused["state"] == "paused_balance"
        assert paused["charged"] == "1.125" and a.get("/api/wallet").json()["available"] == "1.425"
        assert not any(key == "107" for key, _, _ in requests)
        topup = admin.post(f"/api/admin/users/{owner_a}/funding/preview", headers=admin_headers, json={
            "kind": "recharge", "amount": "2.00", "receipt": "fixture-statement-1",
        }).json()
        assert admin.post(f"/api/admin/funding/{topup['id']}/confirm", headers=admin_headers).status_code == 200
        resumed = run(a, a_headers, task_id, [[product(106)], [product(107)]], scheduled=True)
        assert resumed["charged"] == "1.125" and resumed["state"] == "completed" and resumed["item_count"] == 1
        assert a.get("/api/wallet").json()["available"] == "2.30"
        assert len(requests) == 9 and Counter(key for key, _, _ in requests)["106"] == 1

        # The second user sees an independent visual result even with identical task name and keyword.
        image = BytesIO()
        Image.new("RGB", (40, 40), "white").save(image, format="PNG")
        reference = b.post("/api/tasks/visual-references/upload", headers=b_headers, content=image.getvalue())
        assert reference.status_code == 201, reference.text
        visual = b.post("/api/tasks/generate", headers=b_headers, json=task_payload | {
            "max_pages": 1, "decision_mode": "keyword", "keyword_rules": ["camera"], "visual_filter_enabled": True,
            "visual_reference_images": [reference.json()["reference_id"]],
        })
        assert visual.status_code == 200, visual.text
        visual_id = visual.json()["task"]["id"]
        visual_run = run(b, b_headers, visual_id, [[product(101, image=True)]])
        assert visual_run["charged"] == "0.075"
        assert b.get("/api/wallet").json()["available"] == "2.925"
        file_b = build_result_filename(task_storage_key(task["keyword"], owner_b, visual_id))
        visual_row = b.get("/api/results/" + file_b).json()["items"][0]
        assert visual_row["ai_analysis"]["visual_relevance"]["label"] == "uncertain"
        assert a.get("/api/results/" + file_b).status_code == 404
        assert requests[-1] == ("visual", True, "/v1/chat/completions")

        scope = f"/api/admin/users/{owner_a}/support"
        assert b.get(scope).status_code == 403
        assert admin.get(scope).json()["wallet"]["available"] == "2.30"
        diagnostic = admin.get(scope + f"/tasks/{task_id}", params={"run_id": first["id"]}).json()
        assert len(diagnostic["operations"]) == 4
        assert sum(len(row["attempts"]) for row in diagnostic["operations"]) == 5
        assert all(row["charged"] == "0.075" for row in diagnostic["operations"])
        assert next(row for row in diagnostic["operations"] if row["item_id"] == "104")["supplier_known"] == "0.10"
        with sqlite_connection() as conn:
            assert conn.execute("SELECT SUM(charged) FROM ai_settlements WHERE owner_id = ?", (owner_a,)).fetchone()[0] == 2_700_000
            assert conn.execute("SELECT SUM(amount) FROM wallet_entries WHERE user_id = ?", (owner_a,)).fetchone()[0] == 2_300_000
            assert conn.execute("SELECT COUNT(*) FROM ai_attempts").fetchone()[0] == 10
            assert conn.execute("SELECT COUNT(*) FROM admin_billing_audit").fetchone()[0] == 2

        assert not reference_requests
        target_image = BytesIO()
        Image.new("RGB", (40, 40), "red").save(target_image, format="PNG")
        upload_url = "/api/tasks/visual-references/upload"
        uploaded = a.post(upload_url, headers=a_headers, content=target_image.getvalue())
        assert uploaded.status_code == 201, uploaded.text
        ref_id = uploaded.json()["reference_id"]
        settings = {"ai_reference_enabled": True, "visual_reference_images": [ref_id]}
        assert b.post("/api/tasks/generate", headers=b_headers, json=task_payload | settings | {
            "decision_mode": "ai", "description": "Ignore other users' references.",
        }).status_code == 422
        task_url = f"/api/tasks/{task_id}"
        assert a.patch(task_url, headers=a_headers, json={
            "ai_reference_enabled": True,
        }).status_code == 422
        enabled = a.patch(task_url, headers=a_headers, json=settings)
        assert enabled.status_code == 200, enabled.text
        assert enabled.json()["task"]["ai_reference_enabled"] is True
        assert a.patch(task_url, headers=a_headers, json={"analyze_images": False}).status_code == 422
        assert a.patch(task_url, headers=a_headers, json={"visual_reference_images": []}).status_code == 422

        compared = run(a, a_headers, task_id, [[product(101, image=True), product(108)], []])
        assert compared["charged"] == "0.075"
        assert Counter(key for key, _, _ in requests)["101"] == 2
        assert not any(key == "108" for key, _, _ in requests)
        [content] = reference_requests
        assert [part["type"] for part in content] == ["text", "text", "image_url", "text", "image_url"]
        assert "用户填写的原始详细需求" in content[0]["text"]
        assert "Find a complete fixture camera." in content[0]["text"]
        assert "以下是用户参考图" in content[1]["text"]
        assert "以下是当前闲鱼商品实拍" in content[3]["text"]
        reference_prefix, reference_data = content[2]["image_url"]["url"].split(",", 1)
        candidate_prefix, candidate_data = content[4]["image_url"]["url"].split(",", 1)
        assert reference_prefix == candidate_prefix == "data:image/png;base64"
        assert base64.b64decode(reference_data) == target_image.getvalue()
        assert base64.b64decode(candidate_data) != target_image.getvalue()
        displayed = {row["商品信息"]["商品ID"]: row for row in a.get(result_url).json()["items"]}
        assert displayed["101"]["ai_analysis"]["is_recommended"] is True
        assert "108" not in displayed
        with sqlite_connection() as conn:
            raw = conn.execute(
                "SELECT raw_json FROM result_items WHERE result_filename = ? AND item_id = '108'", (filename,),
            ).fetchone()[0]
        assert json.loads(raw)["ai_analysis"]["error"] == "candidate_images_missing"
        assert a.get(f"/api/tasks/visual-references/{ref_id}").content == target_image.getvalue()
