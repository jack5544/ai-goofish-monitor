import asyncio

from src.services.item_analysis_dispatcher import ItemAnalysisDispatcher, ItemAnalysisJob
from src.services.reference_batch import PHOTO_REQUIREMENT


def test_reference_batch_finishes_text_before_images_and_only_retries_uncertain(tmp_path):
    events = []
    saved = {}

    async def analyzer(record, images, prompt, **kwargs):
        item = record["商品信息"]
        item_id = item["商品ID"]
        events.append(("vlm" if images else "text", item_id))
        if not images:
            assert PHOTO_REQUIREMENT not in prompt
            assert "卖家信息" not in record
            assert "商品图片列表" not in item
            status = "mismatch" if item_id == "rejected" else "match"
            source, proof = "listing_text", item["商品描述"]
        else:
            assert len(images) == 1
            assert set(item) == {"商品ID"}
            assert len(kwargs["reference_image_paths"]) == 1
            status = "unknown" if images[0].endswith("main.jpg") else "match"
            source, proof = "listing_photo", "深紫色高帮鞋"
        return {"criteria_analysis": {"checks": [
            {"id": 1, "status": status, "source": source, "evidence": proof},
        ]}}

    async def download(item_id, urls, task):
        assert len(urls) == 1
        events.append(("download", item_id))
        path = tmp_path / urls[0]
        path.touch()
        return [str(path)]

    async def saver(record, keyword):
        saved[record["商品信息"]["商品ID"]] = record["ai_analysis"]["is_recommended"]
        return True

    async def unused(*args):
        raise AssertionError("seller lookup is not part of reference review")

    async def notify(item, reason):
        events.append(("notify", item["商品ID"]))

    async def run():
        import inspect
        from types import SimpleNamespace

        options = {}
        if "visual_reference_store" in inspect.signature(ItemAnalysisDispatcher).parameters:
            options["visual_reference_store"] = SimpleNamespace(path=lambda ref: ref)
        dispatcher = ItemAnalysisDispatcher(
            concurrency=2, skip_ai_analysis=False, seller_loader=unused, image_downloader=download,
            ai_analyzer=analyzer, notifier=notify, saver=saver, **options,
        )
        for item_id, text in (("rejected", "茄子喷 41码"), ("matches", "茄子喷 44码")):
            dispatcher.submit(ItemAnalysisJob(
                keyword="茄子喷", task_name="茄子喷", decision_mode="ai", analyze_images=True,
                prompt_text="旧提示词", keyword_rules=(),
                final_record={"商品信息": {
                    "商品ID": item_id, "商品描述": text, "商品主图链接": "main.jpg",
                    "商品图片列表": ["main.jpg", "second.jpg", "third.jpg"],
                }},
                seller_id=None, zhima_credit_text=None, registration_duration_text="",
                ai_reference_enabled=True, visual_reference_images=("ref.jpg",),
                demand_requirements=("42.5到45码", PHOTO_REQUIREMENT), batch_reference=True, text_demand="42.5到45码",
            ))
        await asyncio.sleep(0)
        assert not events
        await dispatcher.join()

    asyncio.run(run())
    assert set(events[:2]) == {("text", "rejected"), ("text", "matches")}
    assert events[2:] == [
        ("download", "matches"), ("vlm", "matches"), ("download", "matches"),
        ("vlm", "matches"), ("notify", "matches"),
    ]
    assert saved == {"rejected": False, "matches": True}
    assert not list(tmp_path.iterdir())


def test_range_rough_filter_keeps_in_range_and_unknown_titles():
    from src.services.demand_filter import requested_size_bounds, title_contradicts_requested_size

    requested = requested_size_bounds("42.5到45码的都可以，万江发货不考虑")
    assert title_contradicts_requested_size("茄子喷 41码", requested)
    assert not title_contradicts_requested_size("茄子喷 44码", requested)
    assert not title_contradicts_requested_size("茄子喷，尺码见详情", requested)
    assert requested_size_bounds("42.5到45码或者46码") is None
