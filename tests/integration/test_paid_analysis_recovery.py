import asyncio
import json
from unittest.mock import AsyncMock

import httpx
from openai import AsyncOpenAI

from src import ai_handler
from src.infrastructure.persistence.sqlite_connection import sqlite_connection
from src.infrastructure.persistence.storage_names import build_result_filename, task_storage_key
from src.services.ai_pricing_service import AIPricingService
from src.services.item_analysis_dispatcher import ItemAnalysisDispatcher, ItemAnalysisJob
from src.services.result_storage_service import save_result_record
from src.services.task_run_service import finish_run, new_run, start_run, task_costs
from src.services.user_service import UserService
from src.services.wallet_service import WalletService


def test_read_back_after_projection_failure_balance_pause_and_recharge(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_DATABASE_FILE", str(tmp_path / "collection.sqlite3"))
    base = "https://fixture.example.invalid/v1"
    model = "metered"
    pricing = AIPricingService()
    pricing.save(base, model, "administrator", input_rate="1500", output_rate="0", input_token_bound=1000)
    users = UserService()
    email = "customer@example.invalid"
    users.verify_registration(email, users.issue_verification(email), "fixture-password")
    wallet = WalletService()
    owner = wallet.users(1, 0)[0]["id"]
    storage = task_storage_key("fixture", owner, 12)
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        content = '{"prompt_version":"v1","is_recommended":false,"reason":"unmatched","risk_tags":[],"criteria_analysis":{"seller_type":"个人"}}'
        return httpx.Response(200, headers={"x-request-id": f"req-{len(requests)}"}, json={
            "id": f"answer-{len(requests)}", "object": "chat.completion", "created": 1, "model": model,
            "usage": {"prompt_tokens": 500, "completion_tokens": 25, "total_tokens": 525},
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
        })

    async def scenario():
        async with AsyncOpenAI(
            api_key="fixture", base_url=base, max_retries=0,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
        ) as client:
            monkeypatch.setattr(ai_handler, "client", client)
            monkeypatch.setattr(ai_handler, "MODEL_NAME", model)

            async def persist(record, _):
                return await save_result_record(record, storage, replace_decision=True)

            def dispatcher(saver):
                return ItemAnalysisDispatcher(
                    concurrency=1, skip_ai_analysis=False, seller_loader=AsyncMock(return_value={}),
                    image_downloader=AsyncMock(return_value=[]), ai_analyzer=ai_handler.get_ai_analysis,
                    notifier=AsyncMock(), saver=saver,
                )

            def product(run, item_id):
                return ItemAnalysisJob(
                    keyword="fixture", task_name="Fixture", decision_mode="ai", analyze_images=False,
                    prompt_text="Use the fixture criteria.", keyword_rules=(), seller_id=None,
                    zhima_credit_text=None, registration_duration_text="", run_id=run, owner_id=owner, task_id=12,
                    demand_fingerprint="demand-v1", final_record={
                        "商品信息": {"商品ID": item_id, "商品标题": f"Fixture {item_id}", "当前售价": "¥100"},
                    },
                )

            async def failed_save(record, _):
                raise OSError("fixture insert failure after received and settled")

            run_a = new_run(owner, 12)
            assert start_run(run_a, owner, 12)
            first = dispatcher(failed_save)
            first.submit(product(run_a, "item-a"))
            first.submit(product(run_a, "item-b"))
            first.submit(product(run_a, "item-a"))
            await first.join()
            assert first.error_code == "insufficient_balance"
            finish_run(run_a, "paused_balance", first.error_code)
            assert len(requests) == 1
            assert wallet.snapshot(owner)["available"] == "1.875"
            with sqlite_connection() as conn:
                assert conn.execute("SELECT COUNT(*) FROM result_items").fetchone()[0] == 0
                assert conn.execute("SELECT COUNT(*) FROM analysis_jobs WHERE state = 'queued'").fetchone()[0] == 2

            funding = wallet.preview(owner, "administrator", "recharge", amount="2.00", receipt="fixture-paid")
            wallet.confirm(funding["id"], "administrator")
            run_b = new_run(owner, 12)
            assert start_run(run_b, owner, 12)
            second = dispatcher(persist)
            assert second.resume(owner, 12, "demand-v1", run_b) == {"item-a", "item-b"}
            await second.join()
            assert second.error_code is None
            assert second.completed_count == 2
            finish_run(run_b, "completed", items=second.completed_count)
            assert len(requests) == 2
            assert wallet.snapshot(owner)["available"] == "2.75"
            run_c = new_run(owner, 12)
            assert start_run(run_c, owner, 12)
            third = dispatcher(persist)
            assert third.resume(owner, 12, "demand-v1", run_c) == {"item-a", "item-b"}
            await third.join()
            assert third.completed_count == 0
            finish_run(run_c, "completed")
            assert len(requests) == 2
            summary = task_costs(owner, 12, base_url=base, model=model)
            assert [(row["id"], row["state"], row["charged"]) for row in summary["runs"]] == [
                (run_c, "completed", "0.00"), (run_b, "completed", "1.125"), (run_a, "paused_balance", "1.125"),
            ]
            assert summary["runs"][0]["estimate"] is None
            assert summary["runs"][1]["estimate"]["amount"] == "1.125"

    asyncio.run(scenario())
    with sqlite_connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM ai_attempts").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM wallet_entries WHERE kind = 'ai_charge'").fetchone()[0] == 2
        rows = conn.execute(
            "SELECT item_id, is_recommended FROM result_items WHERE result_filename = ? ORDER BY item_id",
            (build_result_filename(storage),),
        ).fetchall()
        assert [tuple(row) for row in rows] == [("item-a", 0), ("item-b", 0)]
