from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image

from src.infrastructure.persistence.sqlite_connection import sqlite_connection
from src.services.ai_pricing_service import AIPricingService
from src.services.remote_visual_relevance import RemoteVisualProvider
from src.services.visual_relevance import VisualJudgment, decide_remote_visual_relevance


@pytest.mark.asyncio
async def test_remote_visual_judgment_preserves_evidence_without_similarity_score(tmp_path, monkeypatch):
    db_path = str(tmp_path / "visual.sqlite3")
    monkeypatch.setenv("APP_DATABASE_FILE", db_path)
    url = "https://vision.example.invalid/v1"
    card = AIPricingService(db_path).save(url, "vision", "administrator", input_rate="2", output_rate="3")
    reference = tmp_path / "reference.png"
    candidate = tmp_path / "candidate.jpg"
    Image.new("RGB", (64, 64)).save(reference)
    Image.new("RGB", (64, 64)).save(candidate, format="WEBP")
    create = AsyncMock(return_value=SimpleNamespace(
        model="vision-version",
        usage={"prompt_tokens": 100, "completion_tokens": 10},
        choices=[SimpleNamespace(message=SimpleNamespace(
            content='{"label":"mismatch","reason":"鞋面配色不同"}'
        ))],
    ))
    client = Mock()
    client.with_options.return_value.chat.completions.create = create
    client.with_options.return_value.base_url = url
    provider = RemoteVisualProvider(client, "vision")

    result = await provider.score(
        reference_image_paths=[str(reference)], candidate_image_path=str(candidate)
    )
    content = create.call_args.kwargs["messages"][0]["content"]
    assert content[0]["image_url"]["url"].startswith("data:image/png;")
    assert content[1]["image_url"]["url"].startswith("data:image/webp;")
    decision = decide_remote_visual_relevance(result, text_matched=True)
    assert decision["decision"] == "review"
    assert decision["reason"] == "鞋面配色不同"
    assert decision["model_version"] == "vision-version"
    assert "score" not in decision and "threshold" not in decision
    assert decide_remote_visual_relevance(result, text_matched=False)["decision"] == "review"
    with sqlite_connection(db_path) as conn:
        row = conn.execute("SELECT purpose, price_version_id, had_images, supplier_cost FROM ai_operations JOIN ai_attempts ON ai_operations.id = operation_id").fetchone()
    assert tuple(row) == ("visual_comparison", card.id, 1, 230)


def test_remote_match_with_uncertain_reason_is_downgraded_to_review():
    result = VisualJudgment(
        label="match",
        reason="候选图是 Switch 游戏，完全非鞋类，关键特征不可见，应为 uncertain。",
        model_version="vision-version",
        reference_hashes=("sha256:reference",),
    )

    decision = decide_remote_visual_relevance(result, text_matched=False)

    assert decision["decision"] == "review"
    assert decision["label"] == "uncertain"
    assert decision["provider_label"] == "match"
