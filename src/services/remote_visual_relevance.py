"""Reference-image comparison through the console's configured vision API."""

import base64
import hashlib
import json
import io
from collections.abc import Sequence
from pathlib import Path

from PIL import Image

from src.ai_message_builder import build_user_message_content
from src.services.ai_request_compat import CHAT_COMPLETIONS_API_MODE, create_ai_response_async
from src.services.ai_usage_service import usage_operation
from src.services.visual_reference_store import MAX_REFERENCE_BYTES, MAX_REFERENCE_PIXELS
from src.services.visual_relevance import VisualJudgment


def image_content(path: Path) -> tuple[str, str]:
    with path.open("rb") as image:
        data = image.read(MAX_REFERENCE_BYTES + 1)
    if not data or len(data) > MAX_REFERENCE_BYTES:
        raise ValueError("invalid image size")
    with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as decoded:
        if min(decoded.size) < 32 or decoded.width * decoded.height > MAX_REFERENCE_PIXELS:
            raise ValueError("invalid image dimensions")
        decoded.load()
        mime = Image.MIME[decoded.format]
    encoded = base64.b64encode(data).decode("ascii")
    return f"data:{mime};base64,{encoded}", hashlib.sha256(data).hexdigest()


class RemoteVisualProvider:
    def __init__(self, client, model: str):
        self.client = client.with_options(timeout=45, max_retries=0)
        self.model = model

    async def score(self, *, reference_image_paths: Sequence[str], candidate_image_path: str) -> VisualJudgment:
        references = [image_content(Path(path)) for path in reference_image_paths]
        if not references:
            raise ValueError("missing reference images")
        candidate, _ = image_content(Path(candidate_image_path))
        prompt = (
            f"前 {len(references)} 张是目标款参考图，最后一张是候选商品主图。"
            "比对款式、结构、配色分布和标志位置。考虑光照、磨损和拍摄角度对外观的影响。"
            "有清晰的款式、结构或配色差异时返回 mismatch。展示图、混款、关键特征不可见时返回 uncertain。"
            "仅返回 JSON：label 为 match、mismatch 或 uncertain，reason 为简短中文视觉依据。"
            "只判断款式相关性，不判断真假或成色。"
        )
        params = {
            "model": self.model, "max_tokens": 300,
            "messages": [{"role": "user", "content": build_user_message_content(
                prompt, [url for url, _ in references] + [candidate],
            )}],
        }
        with usage_operation("visual_comparison") as journal:
            response = await create_ai_response_async(self.client, CHAT_COMPLETIONS_API_MODE, params)
            content = (response.choices[0].message.content or "").strip()
            if content.startswith("```") and content.endswith("```"):
                content = content.partition("\n")[2].removesuffix("```")
            result = json.loads(content)
            if not isinstance(result, dict) or not isinstance(result.get("reason"), str):
                raise ValueError("invalid visual judgment")
            judgment = VisualJudgment(
                label=result.get("label"),
                reason=result["reason"].strip(),
                model_version=response.model or self.model,
                reference_hashes=tuple(f"sha256:{digest}" for _, digest in references),
            )
            if not journal.paid:
                journal.accept()
            return judgment
