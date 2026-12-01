from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from src.infrastructure.config.settings import SelectionBridgeSettings
from src.services.selection_bridge_service import (
    BRIDGE_SCHEMA_VERSION,
    ConfirmRequest,
    PreviewRequest,
    SelectedItem,
    SelectionBridgeError,
    SelectionBridgeService,
    SelectionTarget,
    SourceQuery,
    StatusQueryRequest,
    build_bridge_record,
    canonical_item_link,
    compute_fact_hash,
    display_fingerprint,
    normalize_observed_at,
    parse_price,
)

FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "selection_bridge_v1.json"
TARGET = SelectionTarget(
    space_id="space-a",
    profile_id="profile-1",
    keyword_id="keyword-1",
    expected_profile_version=3,
)


def make_config(**overrides):
    values = dict(
        enabled=True,
        backend_base_url="http://selection.test",
        source_instance_id="console-test-01",
        service_token="test-service-token",
        allowed_space_ids="space-a,space-b",
        deep_link_origin="http://selection.test",
        source_timezone="Asia/Shanghai",
        image_ref_limit=3,
    )
    values.update(overrides)
    return SelectionBridgeSettings(**values)


def make_record(
    *,
    item_id: str = "1001",
    title: str = "Sony A7M4",
    price: str = "¥10000",
    link: str | None = "https://www.goofish.com/item?id=1001",
    crawl_time: str = "2026-01-01T10:00:00",
    task: str = "Sony A7M4",
    keyword: str = "sony a7m4",
    images: list[str] | None = None,
    ai: dict | None = None,
) -> dict:
    return {
        "爬取时间": crawl_time,
        "任务名称": task,
        "搜索关键字": keyword,
        "商品信息": {
            "商品ID": item_id,
            "商品标题": title,
            "当前售价": price,
            "商品链接": link,
            "商品图片列表": images if images is not None else ["https://img.example/1.jpg"],
        },
        "ai_analysis": ai
        if ai is not None
        else {
            "analysis_source": "ai",
            "is_recommended": True,
            "keyword_hit_count": 2,
            "reason": "成色不错",
        },
    }


def fingerprint_for(record: dict) -> str:
    product = record["商品信息"]
    return display_fingerprint(
        product["商品ID"], product["商品标题"], product["当前售价"], product["商品链接"]
    )


def make_preview_request(records: list[dict], target: SelectionTarget = TARGET) -> PreviewRequest:
    return PreviewRequest(
        result_set="sony a7m4_full_data.jsonl",
        query=SourceQuery(limit=20),
        selected=[
            SelectedItem(item_id=record["商品信息"]["商品ID"], display_fingerprint=fingerprint_for(record))
            for record in records
        ],
        target=target,
        request_id="req-0001",
    )


def preview_reply(payload: dict, *, valid: bool = True) -> dict:
    rows = [
        {"row_key": record["row_key"], "item_id": record["item_id"], "valid": valid}
        for record in payload["records"]
    ]
    valid_count = len(rows) if valid else 0
    return {
        "schema_version": BRIDGE_SCHEMA_VERSION,
        "preview_id": "preview-0001",
        "preview_hash": "b" * 64,
        "expires_at": "2026-01-01T03:30:00+00:00",
        "target": payload["target"],
        "counts": {"total": len(rows), "valid": valid_count, "invalid": len(rows) - valid_count},
        "rows": rows,
    }


def make_service(handler, *, records=None, config=None, query_calls=None):
    async def default_query(filename, **kwargs):
        if query_calls is not None:
            query_calls.append((filename, kwargs))
        return len(records or []), list(records or [])

    return SelectionBridgeService(
        config or make_config(),
        transport=httpx.MockTransport(handler),
        result_query=default_query,
    )


# ---------------------------------------------------------------------------
# 规范化
# ---------------------------------------------------------------------------

def test_parse_price_variants():
    assert parse_price("¥10000") == ("single", "10000")
    assert parse_price("¥1,000.50") == ("single", "1000.5")
    assert parse_price("¥1.2万") == ("single", "12000")
    assert parse_price("¥1000-¥2000") == ("range", None)
    assert parse_price("面议") == ("unknown", None)
    assert parse_price(None) == ("unknown", None)


def test_observed_time_uses_configured_timezone_and_offsets():
    assert normalize_observed_at("2026-01-01T10:00:00", "Asia/Shanghai") == (
        "2026-01-01T02:00:00+00:00",
        "2026-01-01T10:00:00",
        "Asia/Shanghai",
    )
    assert normalize_observed_at("2026-01-01T10:00:00+08:00", "Asia/Shanghai")[0] == (
        "2026-01-01T02:00:00+00:00"
    )
    assert normalize_observed_at("", "Asia/Shanghai") == (None, None, None)
    assert normalize_observed_at("not-a-time", "Asia/Shanghai") == (None, "not-a-time", None)


def test_canonical_link_accepts_goofish_only():
    assert canonical_item_link("https://www.goofish.com/item?id=1001&spm=x", "1001") == (
        "https://www.goofish.com/item?id=1001",
        None,
    )
    assert canonical_item_link("https://www.goofish.com/item?id=1001", "2002") == (
        None,
        "item_link_mismatch",
    )
    assert canonical_item_link("https://evil.example/item?id=1001", "1001") == (
        None,
        "invalid_link",
    )
    assert canonical_item_link(None, "1001") == (None, "missing_link")


def test_fact_hash_ignores_ai_advice_and_hidden_state():
    record = make_record()
    first = build_bridge_record(
        record,
        result_set="sony a7m4_full_data.jsonl",
        source_instance_id="console-test-01",
        source_timezone="Asia/Shanghai",
        image_ref_limit=3,
    )

    record["ai_analysis"] = {"analysis_source": "keyword", "is_recommended": False}
    record["_effective_hidden"] = True
    record["_hidden_reason"] = "rule"
    second = build_bridge_record(
        record,
        result_set="sony a7m4_full_data.jsonl",
        source_instance_id="console-test-01",
        source_timezone="Asia/Shanghai",
        image_ref_limit=3,
    )

    assert first["fact_hash"] == second["fact_hash"]
    assert first["row_key"] == second["row_key"]
    assert compute_fact_hash(first) == first["fact_hash"]

    record["商品信息"]["商品标题"] = "Sony A7M4 改价"
    third = build_bridge_record(
        record,
        result_set="sony a7m4_full_data.jsonl",
        source_instance_id="console-test-01",
        source_timezone="Asia/Shanghai",
        image_ref_limit=3,
    )
    assert third["fact_hash"] != first["fact_hash"]
    assert third["row_key"] != first["row_key"]


def test_golden_fixture_matches_shared_contract():
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    assert fixture["schema_version"] == BRIDGE_SCHEMA_VERSION

    for case in fixture["records"]:
        built = build_bridge_record(
            case["source"],
            result_set=case["result_set"],
            source_instance_id=fixture["source_instance_id"],
            source_timezone=fixture["source_timezone"],
            image_ref_limit=fixture["image_ref_limit"],
        )
        expected = case["expected"]
        assert built == expected["bridge_record"], case["name"]
        assert built["fact_hash"] == expected["fact_hash"], case["name"]
        assert built["row_key"] == expected["row_key"], case["name"]
        assert fingerprint_for(case["source"]) == expected["display_fingerprint"], case["name"]


# ---------------------------------------------------------------------------
# 预览：可见性重验与转发
# ---------------------------------------------------------------------------

def test_preview_rejects_hidden_or_missing_selection(monkeypatch):
    record = make_record()
    calls = []

    def handler(request):
        raise AssertionError("backend must not be called")

    service = make_service(handler, records=[record], query_calls=calls)
    request = make_preview_request([record])
    # 伪造一个不在当前页的 item_id
    request.selected[0].item_id = "9999"

    with pytest.raises(SelectionBridgeError) as excinfo:
        asyncio.run(service.create_preview(request))

    assert excinfo.value.status_code == 409
    assert excinfo.value.details["conflicts"][0]["reason"] == "not_visible_in_page"


def test_preview_rejects_content_drift():
    record = make_record()
    service = make_service(lambda request: pytest.fail("backend must not be called"), records=[record])
    request = make_preview_request([record])
    request.selected[0].display_fingerprint = "a" * 64

    with pytest.raises(SelectionBridgeError) as excinfo:
        asyncio.run(service.create_preview(request))

    assert excinfo.value.status_code == 409
    assert excinfo.value.details["conflicts"][0]["reason"] == "content_drift"


def test_preview_rejects_mixed_task_group():
    first = make_record(item_id="1001")
    second = make_record(item_id="1002", task="Other Task", link="https://www.goofish.com/item?id=1002")
    service = make_service(lambda request: pytest.fail("backend must not be called"), records=[first, second])

    request = make_preview_request([first, second])

    with pytest.raises(SelectionBridgeError) as excinfo:
        asyncio.run(service.create_preview(request))

    assert excinfo.value.status_code == 422
    assert excinfo.value.code == "mixed_task_group"


def test_preview_posts_canonical_snapshot_with_server_token_only():
    record = make_record()
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        payload = json.loads(request.content)
        return httpx.Response(201, json=preview_reply(payload))

    service = make_service(handler, records=[record])

    result = asyncio.run(service.create_preview(make_preview_request([record])))

    assert len(captured) == 1
    sent = captured[0]
    assert str(sent.url) == "http://selection.test/api/v1/monitor-import/previews"
    assert sent.headers["authorization"] == "Bearer test-service-token"
    assert sent.headers["x-source-instance-id"] == "console-test-01"

    payload = json.loads(sent.content)
    assert payload["schema_version"] == BRIDGE_SCHEMA_VERSION
    assert payload["source_instance_id"] == "console-test-01"
    assert payload["source_query"]["result_set"] == "sony a7m4_full_data.jsonl"
    assert payload["source_task_group"]["task_name"] == "Sony A7M4"
    assert payload["target"] == TARGET.model_dump()
    assert len(payload["records"]) == 1
    assert payload["records"][0]["item_id"] == "1001"
    assert payload["records"][0]["price_kind"] == "single"
    assert payload["records"][0]["source_observed_at"] == "2026-01-01T02:00:00+00:00"

    assert result["preview_id"] == "preview-0001"
    assert result["counts"] == {"total": 1, "valid": 1, "invalid": 0}
    assert result["rows"][0]["row_key"] == payload["records"][0]["row_key"]
    assert "test-service-token" not in json.dumps(result)


def test_preview_uses_same_query_and_page_as_browser():
    record = make_record()
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(201, json=preview_reply(json.loads(request.content)))

    service = make_service(handler, records=[record], query_calls=calls)
    request = make_preview_request([record])
    request.query.sort_by = "price"
    request.query.sort_order = "asc"
    request.query.page = 2
    request.query.limit = 50
    request.query.ai_recommended_only = True

    asyncio.run(service.create_preview(request))

    assert calls[0][0] == "sony a7m4_full_data.jsonl"
    assert calls[0][1] == {
        "ai_recommended_only": True,
        "keyword_recommended_only": False,
        "sort_by": "price",
        "sort_order": "asc",
        "page": 2,
        "limit": 50,
        "include_hidden": False,
    }


def test_preview_rejects_backend_contract_mismatch():
    record = make_record()

    def handler(request: httpx.Request) -> httpx.Response:
        reply = preview_reply(json.loads(request.content))
        reply["schema_version"] = "selection-bridge.v2"
        return httpx.Response(201, json=reply)

    service = make_service(handler, records=[record])

    with pytest.raises(SelectionBridgeError) as excinfo:
        asyncio.run(service.create_preview(make_preview_request([record])))

    assert excinfo.value.status_code == 502
    assert excinfo.value.code == "contract_mismatch"


def test_preview_rejects_unknown_row_key_from_backend():
    record = make_record()

    def handler(request: httpx.Request) -> httpx.Response:
        reply = preview_reply(json.loads(request.content))
        reply["rows"][0]["row_key"] = "c" * 64
        return httpx.Response(201, json=reply)

    service = make_service(handler, records=[record])

    with pytest.raises(SelectionBridgeError) as excinfo:
        asyncio.run(service.create_preview(make_preview_request([record])))

    assert excinfo.value.status_code == 502
    assert excinfo.value.code == "contract_mismatch"


def test_preview_rejects_disallowed_space_before_backend_call():
    record = make_record()
    target = SelectionTarget(
        space_id="space-x",
        profile_id="profile-1",
        keyword_id="keyword-1",
        expected_profile_version=1,
    )
    service = make_service(lambda request: pytest.fail("backend must not be called"), records=[record])

    with pytest.raises(SelectionBridgeError) as excinfo:
        asyncio.run(service.create_preview(make_preview_request([record], target=target)))

    assert excinfo.value.status_code == 403
    assert excinfo.value.code == "space_not_allowed"


# ---------------------------------------------------------------------------
# 错误映射与预算
# ---------------------------------------------------------------------------

def test_backend_auth_rejection_maps_to_gateway_error():
    record = make_record()
    service = make_service(
        lambda request: httpx.Response(401, json={"error": "nope"}),
        records=[record],
    )

    with pytest.raises(SelectionBridgeError) as excinfo:
        asyncio.run(service.create_preview(make_preview_request([record])))

    assert excinfo.value.status_code == 502
    assert excinfo.value.code == "backend_auth_rejected"
    assert "nope" not in excinfo.value.message


def test_backend_redirect_is_not_followed():
    record = make_record()
    service = make_service(
        lambda request: httpx.Response(302, headers={"location": "http://evil.test/"}),
        records=[record],
    )

    with pytest.raises(SelectionBridgeError) as excinfo:
        asyncio.run(service.create_preview(make_preview_request([record])))

    assert excinfo.value.status_code == 502
    assert excinfo.value.code == "backend_redirect"


def test_backend_timeout_maps_to_504():
    record = make_record()

    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    service = make_service(handler, records=[record])

    with pytest.raises(SelectionBridgeError) as excinfo:
        asyncio.run(service.create_preview(make_preview_request([record])))

    assert excinfo.value.status_code == 504
    assert excinfo.value.code == "backend_timeout"


def test_oversized_backend_response_is_rejected():
    record = make_record()
    service = make_service(
        lambda request: httpx.Response(200, json={"schema_version": BRIDGE_SCHEMA_VERSION, "spaces": []}),
        records=[record],
        config=make_config(response_body_limit_bytes=32),
    )

    with pytest.raises(SelectionBridgeError) as excinfo:
        asyncio.run(service.targets())

    assert excinfo.value.status_code == 413
    assert excinfo.value.code == "backend_response_too_large"


def test_empty_or_html_backend_body_is_not_success():
    record = make_record()
    service = make_service(
        lambda request: httpx.Response(200, content=b"<html>oops</html>", headers={"content-type": "text/html"}),
        records=[record],
    )

    with pytest.raises(SelectionBridgeError) as excinfo:
        asyncio.run(service.targets())

    assert excinfo.value.status_code == 502
    assert excinfo.value.code == "backend_response_invalid"


def test_disabled_bridge_refuses_work_without_calling_backend():
    service = SelectionBridgeService(
        make_config(enabled=False),
        transport=httpx.MockTransport(lambda request: pytest.fail("backend must not be called")),
    )

    with pytest.raises(SelectionBridgeError) as excinfo:
        asyncio.run(service.targets())

    assert excinfo.value.status_code == 503
    assert excinfo.value.code == "bridge_disabled"


# ---------------------------------------------------------------------------
# 确认 / 回执 / 状态查询
# ---------------------------------------------------------------------------

def receipt_payload(action_id="action-0001", preview_id="preview-0001", space_id="space-a"):
    return {
        "schema_version": BRIDGE_SCHEMA_VERSION,
        "action_id": action_id,
        "preview_id": preview_id,
        "committed_at": "2026-01-01T02:05:00+00:00",
        "target": {**TARGET.model_dump(), "space_id": space_id},
        "counts": {
            "rows_total": 1,
            "rows_committed": 1,
            "rows_rejected": 0,
            "products_created": 1,
            "products_reused": 0,
            "relations_created": 1,
            "relations_existing": 0,
        },
        "items": [
            {
                "row_key": "d" * 64,
                "source_item_id": "1001",
                "product_id": "product-1",
                "outcome": "new_product",
                "rejected_reason": None,
            }
        ],
    }


def test_confirm_returns_validated_receipt():
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json=receipt_payload())

    service = make_service(handler, records=[])
    request = ConfirmRequest(
        client_action_id="action-0001",
        preview_hash="b" * 64,
        row_keys=["d" * 64],
        target=TARGET,
    )

    receipt = asyncio.run(service.confirm_preview("preview-0001", request))

    assert receipt["action_id"] == "action-0001"
    assert receipt["counts"]["rows_committed"] == 1
    assert str(captured[0].url).endswith(
        "/api/v1/monitor-import/previews/preview-0001/confirm"
    )


def test_confirm_maps_backend_conflict():
    service = make_service(
        lambda request: httpx.Response(409, json={"error": "conflict"}),
        records=[],
    )
    request = ConfirmRequest(
        client_action_id="action-0001",
        preview_hash="b" * 64,
        row_keys=["d" * 64],
        target=TARGET,
    )

    with pytest.raises(SelectionBridgeError) as excinfo:
        asyncio.run(service.confirm_preview("preview-0001", request))

    assert excinfo.value.status_code == 409
    assert excinfo.value.code == "backend_conflict"


def test_receipt_missing_is_distinguishable():
    service = make_service(lambda request: httpx.Response(404, json={"error": "missing"}), records=[])

    with pytest.raises(SelectionBridgeError) as excinfo:
        asyncio.run(service.get_receipt("action-0001"))

    assert excinfo.value.status_code == 404
    assert excinfo.value.code == "receipt_not_found"


def test_receipt_from_disallowed_space_is_rejected():
    service = make_service(
        lambda request: httpx.Response(200, json=receipt_payload(space_id="space-c")),
        records=[],
    )

    with pytest.raises(SelectionBridgeError) as excinfo:
        asyncio.run(service.get_receipt("action-0001"))

    assert excinfo.value.status_code == 403
    assert excinfo.value.code == "space_not_allowed"


def test_status_query_is_bounded_and_validates_states():
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={
                "schema_version": BRIDGE_SCHEMA_VERSION,
                "space_id": "space-a",
                "checked_at": "2026-01-01T02:06:00+00:00",
                "items": [
                    {"item_id": "1001", "state": "tracking", "product_id": "p1", "relation_version": 2},
                    {"item_id": "1002", "state": "none", "product_id": None, "relation_version": None},
                ],
            },
        )

    service = make_service(handler, records=[])
    result = asyncio.run(
        service.status_query(StatusQueryRequest(space_id="space-a", item_ids=["1001", "1002"]))
    )

    payload = json.loads(captured[0].content)
    assert payload["item_ids"] == ["1001", "1002"]
    assert [item["state"] for item in result["items"]] == ["tracking", "none"]


def test_status_query_rejects_unknown_state():
    service = make_service(
        lambda request: httpx.Response(
            200,
            json={
                "schema_version": BRIDGE_SCHEMA_VERSION,
                "space_id": "space-a",
                "checked_at": "2026-01-01T02:06:00+00:00",
                "items": [{"item_id": "1001", "state": "sold"}],
            },
        ),
        records=[],
    )

    with pytest.raises(SelectionBridgeError) as excinfo:
        asyncio.run(service.status_query(StatusQueryRequest(space_id="space-a", item_ids=["1001"])))

    assert excinfo.value.status_code == 502
    assert excinfo.value.code == "backend_response_invalid"


def test_targets_filters_to_allowed_spaces():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "schema_version": BRIDGE_SCHEMA_VERSION,
                "spaces": [
                    {"space_id": "space-a", "name": "A", "profiles": []},
                    {"space_id": "space-z", "name": "Z", "profiles": []},
                ],
            },
        )

    service = make_service(handler, records=[])
    result = asyncio.run(service.targets())

    assert [space["space_id"] for space in result["spaces"]] == ["space-a"]