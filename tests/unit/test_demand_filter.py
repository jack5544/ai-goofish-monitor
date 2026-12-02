import pytest

from src.services.demand_filter import (
    REFERENCE_STYLE, apply_requirement_decision, explicit_requested_size, grounded_requirements, listing_matches_reference_text,
    reference_text_filter, title_contradicts_requested_size,
)


def test_generated_hard_requirements_must_be_exact_and_complete():
    demand = "44码 包含正品字段"
    assert grounded_requirements(demand, '{"requirements":["44码","包含正品字段"]}') == ("44码", "包含正品字段")
    assert grounded_requirements(demand, '{"requirements":["44码","全新","包含正品字段"]}') == ("44码", "包含正品字段")
    assert grounded_requirements(demand, '{"requirements":["44码"]}') == ("44码", "包含正品字段")
    assert grounded_requirements(demand, "卖家信用极好") == ("44码", "包含正品字段")
    alternative = "43码 或者 44码"
    assert grounded_requirements(alternative, '{"requirements":["43码","或者","44码"]}') == (alternative,)


@pytest.mark.parametrize(("title", "skip"), [
    ("AJ11 41码 正品保证，感兴趣私聊吧～", True),
    ("AJ11【３７．５码】", True),
    ("AJ11 44码 正品保证", False),
    ("AJ11 实拍未知尺码", False),
    ("AJ11 41/42码", False),
    ("AJ11 41、42码", False),
    ("AJ11 41码/42码", False),
    ("AJ11 41码 适合 44码", False),
])
def test_only_clear_size_conflicts_are_skipped(title, skip):
    requested = explicit_requested_size("44码 包含正品字段")
    assert requested == 44
    assert title_contradicts_requested_size(title, requested) is skip
    assert explicit_requested_size("不要44码") is None
    assert explicit_requested_size("44码以上") is None


@pytest.mark.parametrize(("title", "description", "matches"), [
    ("出一双AJ11大魔王，44，没盒子了", "", True),
    ("大魔王 AJ11", "尺码４４", True),
    ("AJ11 大魔王 EU44", "货号 AR0715-011", True),
    ("AJ11 大魔王 44码", "价格44元", True),
    ("AJ11 情人节 44码", "", False),
    ("AJ110 大魔王 44码", "", False),
    ("AJ11 大魔王 41码", "", False),
    ("AJ11 大魔王 44.5", "", False),
    ("AJ11 大魔王 144", "", False),
    ("AJ11 大魔王", "¥44，卖鞋", False),
    ("AJ11 大魔王 44元", "", False),
    ("AJ11 大魔王", "标价 44", False),
    ("AJ11 大魔王", "43-44码", False),
    ("AJ11 大魔王 43码", "44码", False),
    ("AJ11 大魔王 不是44码", "", False),
    ("AJ11 大魔王", "只有UK 44", False),
])
def test_reference_search_uses_only_listing_text(title, description, matches):
    conditions = reference_text_filter("aj11大魔王", "44码")
    assert conditions == (("aj11", "大魔王"), 44)
    assert listing_matches_reference_text(title, description, *conditions) is matches


def test_extra_requirements_keep_full_analysis():
    assert reference_text_filter("AJ11 大魔王", "44码 包含正品字段") is None
    assert reference_text_filter("AJ11 大魔王", "43码或44码") is None
    assert reference_text_filter("AJ11 大魔王", "尺码：４４码") == (("aj11", "大魔王"), 44)


@pytest.mark.parametrize(("source", "photo", "status", "count", "style_only", "approved"), [
    ("listing_photo", None, "match", 1, True, True),
    ("listing_photo", 0, "match", 1, True, True),
    ("listing_photo", 1, "match", 1, True, True),
    ("listing_photo", 2, "match", 1, True, False),
    ("listing_photo", False, "match", 1, True, False),
    ("listing_photo", None, "match", 0, True, False),
    ("listing_photo", 0, "match", 1, False, False),
    ("listing_photo", None, "match", 2, False, False),
    ("listing_photo", None, "mismatch", 1, True, False),
    ("listing_photo", None, "unknown", 1, True, False),
    ("listing_text", None, "match", 1, True, False),
])
def test_single_reference_photo_has_unambiguous_evidence(source, photo, status, count, style_only, approved):
    proof = "高帮鞋型、黑色鞋面和白色中底，侧面标志看不清"
    check = {"id": 1, "source": source, "status": status, "evidence": proof}
    if photo is not None:
        check["image_index"] = photo
    result = {"is_recommended": True, "criteria_analysis": {"checks": [check]}}
    apply_requirement_decision(
        result, (REFERENCE_STYLE,), {"商品信息": {"商品描述": proof}},
        product_image_count=count, has_reference_check=True, reference_style_only=style_only,
    )
    assert result["is_recommended"] is approved
    if approved:
        assert check["image_index"] == 1


def test_all_required_checks_need_evidence_from_the_current_product():
    record = {"商品信息":{"商品标题":"AJ11 44码","商品描述":"正品保证"}}
    requirements = ("44码", "包含正品字段", "参照上传图片")
    checks = [
        {"id":1,"status":"match","source":"listing_text","evidence":"44码"},
        {"id":2,"status":"match","source":"listing_text","evidence":"正品保证"},
        {"id":3,"status":"match","source":"listing_photo","image_index":1,"evidence":"高帮款式相符"},
    ]
    result = {"is_recommended":False,"criteria_analysis":{"checks":checks}}
    apply_requirement_decision(result,requirements,record,product_image_count=1,has_reference_check=True)
    assert result["is_recommended"] is True
    checks[1]["evidence"] = "卖家没有打算公开的文字"
    apply_requirement_decision(result,requirements,record,product_image_count=1,has_reference_check=True)
    assert result["is_recommended"] is False
    checks[1]["evidence"] = "正品保证"
    checks[0]["evidence"] = "AJ11"
    apply_requirement_decision(result,requirements,record,product_image_count=1,has_reference_check=True)
    assert result["is_recommended"] is False
    checks[0]["evidence"] = "44码"
    record["商品信息"]["商品描述"] = "不保证正品"
    checks[1]["evidence"] = "正品"
    apply_requirement_decision(result,requirements,record,product_image_count=1,has_reference_check=True)
    assert result["is_recommended"] is False
    record["商品信息"]["商品描述"] = "正品保证"
    checks[1]["evidence"] = "正品保证"
    checks[2]["image_index"] = 2
    result["is_recommended"] = True
    apply_requirement_decision(result,requirements,record,product_image_count=1,has_reference_check=True)
    assert result["is_recommended"] is False
    checks.pop()
    apply_requirement_decision(result,requirements,record,product_image_count=1,has_reference_check=True)
    assert result["is_recommended"] is False
