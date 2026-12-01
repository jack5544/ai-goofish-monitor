import pytest

from src.services.visual_relevance import VisualScore, decide_visual_relevance


def _score(value: float) -> VisualScore:
    return VisualScore(value, "fake-visual-v1", ("sha256:reference",))


def test_high_visual_similarity_is_kept():
    result = decide_visual_relevance(_score(0.82), threshold=0.75, text_matched=False)

    assert result["decision"] == "keep"
    assert result["score"] == 0.82
    assert result["model_version"] == "fake-visual-v1"


def test_low_visual_similarity_with_text_match_requires_review():
    result = decide_visual_relevance(_score(0.2), threshold=0.75, text_matched=True)

    assert result["decision"] == "review"
    assert result["reason"] == "text_visual_conflict"


def test_low_visual_similarity_without_text_match_is_excluded():
    result = decide_visual_relevance(_score(0.2), threshold=0.75, text_matched=False)

    assert result["decision"] == "exclude"


def test_missing_provider_fails_open_as_not_scored():
    result = decide_visual_relevance(
        None,
        threshold=0.75,
        text_matched=False,
        not_scored_reason="model_not_installed",
    )

    assert result == {
        "schema": "visual-relevance.v1",
        "decision": "not_scored",
        "reason": "model_not_installed",
        "threshold": 0.75,
        "text_matched": False,
    }


@pytest.mark.parametrize("value", [-0.01, 1.01])
def test_score_rejects_out_of_range_values(value):
    with pytest.raises(ValueError, match="score"):
        _score(value)


@pytest.mark.parametrize("threshold", [-0.01, 1.01])
def test_threshold_rejects_out_of_range_values(threshold):
    with pytest.raises(ValueError, match="threshold"):
        decide_visual_relevance(_score(0.5), threshold=threshold, text_matched=False)
