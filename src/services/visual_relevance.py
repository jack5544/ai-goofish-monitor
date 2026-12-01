"""本地视觉相关性评分合同与确定性决策。"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from typing import Protocol, Sequence


VISUAL_RELEVANCE_SCHEMA = "visual-relevance.v1"


@dataclass(frozen=True)
class VisualScore:
    score: float
    model_version: str
    reference_hashes: tuple[str, ...]

    def __post_init__(self) -> None:
        if not 0.0 <= self.score <= 1.0:
            raise ValueError("visual relevance score must be between 0 and 1")
        if not self.model_version.strip():
            raise ValueError("model_version is required")
        if not self.reference_hashes:
            raise ValueError("at least one reference hash is required")


class VisualRelevanceProvider(Protocol):
    async def score(
        self,
        *,
        reference_image_paths: Sequence[str],
        candidate_image_path: str,
    ) -> VisualScore | VisualJudgment: ...


@dataclass(frozen=True)
class VisualJudgment:
    label: str
    reason: str
    model_version: str
    reference_hashes: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.label not in {"match", "mismatch", "uncertain"} or not self.reason.strip():
            raise ValueError("invalid visual judgment")


_UNCERTAIN_MATCH_REASON_MARKERS = (
    "与目标无关",
    "与参考图无关",
    "非目标",
    "完全非鞋",
    "无法判断",
    "无法进行",
    "关键特征不可见",
    "应为uncertain",
    "应返回uncertain",
    "混款",
    "unrelated",
    "cannotdetermine",
    "uncertain",
    "mixedlisting",
)


def _match_reason_requires_review(reason: str) -> bool:
    normalized = "".join(reason.lower().split())
    return any(marker in normalized for marker in _UNCERTAIN_MATCH_REASON_MARKERS)


def decide_remote_visual_relevance(judgment: VisualJudgment, *, text_matched: bool) -> dict:
    # shortcut: single-image remote judgments can misclassify matching colorways.
    # Reconsider automatic exclusion after validation on independently labelled negatives.
    provider_label = judgment.label
    if provider_label == "match" and _match_reason_requires_review(judgment.reason):
        judgment = replace(judgment, label="uncertain")
    decision = "keep" if judgment.label == "match" else "review"
    result = {
        "schema": VISUAL_RELEVANCE_SCHEMA,
        "decision": decision,
        "text_matched": text_matched,
        **asdict(judgment),
    }
    if judgment.label != provider_label:
        result["provider_label"] = provider_label
    return result


def decide_visual_relevance(
    visual_score: VisualScore | None,
    *,
    threshold: float,
    text_matched: bool,
    not_scored_reason: str | None = None,
) -> dict:
    if not 0.0 <= threshold <= 1.0:
        raise ValueError("visual relevance threshold must be between 0 and 1")

    if visual_score is None:
        return {
            "schema": VISUAL_RELEVANCE_SCHEMA,
            "decision": "not_scored",
            "reason": not_scored_reason or "visual_scoring_unavailable",
            "threshold": threshold,
            "text_matched": text_matched,
        }

    if visual_score.score >= threshold:
        decision = "keep"
        reason = "visual_similarity_above_threshold"
    elif text_matched:
        decision = "review"
        reason = "text_visual_conflict"
    else:
        decision = "exclude"
        reason = "visual_similarity_below_threshold"

    return {
        "schema": VISUAL_RELEVANCE_SCHEMA,
        "decision": decision,
        "reason": reason,
        "threshold": threshold,
        "text_matched": text_matched,
        **asdict(visual_score),
    }
