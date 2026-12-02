import pytest

from src.services.demand_filter import (
    apply_requirement_decision, explicit_requested_size, grounded_requirements, title_contradicts_requested_size,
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
