"""Text evidence and source images for two-stage reference review."""
from src.services.demand_filter import apply_requirement_decision, strict_item_prompt


PHOTO_REQUIREMENT = "候选商品实拍支持用户参考图所示的目标款式"


TEXT_FIELDS = (
    "商品标题", "商品描述", "商品现价", "当前售价", "商品规格", "发货地区",
    "商品成色", "商品ID",
)


async def screen_reference_text(analyze, record, description, requirements, keyword):
    requirements = tuple(check for check in requirements if check != PHOTO_REQUIREMENT) or (description,)
    item = record.get("商品信息") or {}
    text_record = {"商品信息": {key: item[key] for key in TEXT_FIELDS if key in item}}
    prompt = strict_item_prompt(description, requirements) + (
        "\n这是文字初筛。仅从本商品的文字提取证据，缺证据填 unknown。"
        "款式允许文字提供同款候选证据，实际款式和配色由后续视觉阶段核对。每项证据引用一段连续的原文。"
    )
    prompt += f"\n搜索目标是「{keyword}」。文字明确属于其他商品时，判为 mismatch。"
    result = await analyze(text_record, [], prompt)
    if result:
        apply_requirement_decision(
            result, requirements, text_record, product_image_count=0, has_reference_check=False,
        )
    return result


def reference_candidate_urls(item):
    urls = [item.get("商品主图链接"), *(item.get("商品图片列表") or ())]
    return list(dict.fromkeys(url for url in urls if url))[:2]


def visual_result_uncertain(result):
    checks = ((result or {}).get("criteria_analysis") or {}).get("checks")
    return (
        isinstance(checks, list) and len(checks) == 1 and isinstance(checks[0], dict)
        and checks[0].get("status") == "unknown"
    )
