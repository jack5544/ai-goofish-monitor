"""
商品分析分发器
将卖家资料采集、图片下载、AI 分析和结果保存移出主抓取链路。
"""
import asyncio
import copy
import os
from dataclasses import dataclass, replace
from typing import Awaitable, Callable, Optional

from src.keyword_rule_engine import build_search_text, evaluate_keyword_rules
from src.services.demand_filter import REFERENCE_STYLE, apply_requirement_decision, reference_style_prompt
from src.services.reference_batch import reference_candidate_urls, screen_reference_text, visual_result_uncertain
from src.services.visual_relevance import (
    VisualJudgment, VisualRelevanceProvider, decide_remote_visual_relevance, decide_visual_relevance,
)
from src.services.ai_billing_service import operation_key
from src.services.task_run_service import analysis_jobs, finish_analysis_job, store_analysis_job
from src.services.wallet_service import WalletError
from src.services.ai_usage_service import usage_operation
from src.services.web_session_service import ADMIN_USER_ID


SellerLoader = Callable[[str], Awaitable[dict]]
ImageDownloader = Callable[[str, list[str], str], Awaitable[list[str]]]
AIAnalyzer = Callable[..., Awaitable[Optional[dict]]]
Notifier = Callable[[dict, str], Awaitable[None]]
Saver = Callable[[dict, str], Awaitable[bool]]


@dataclass(frozen=True)
class ItemAnalysisJob:
    keyword: str
    task_name: str
    decision_mode: str
    analyze_images: bool
    prompt_text: str
    keyword_rules: tuple[str, ...]
    final_record: dict
    seller_id: Optional[str]
    zhima_credit_text: Optional[str]
    registration_duration_text: str
    visual_filter_enabled: bool = False
    visual_reference_images: tuple[str, ...] = ()
    visual_similarity_threshold: float = 0.75
    owner_id: str = ADMIN_USER_ID
    task_id: int | None = None
    run_id: str | None = None
    demand_fingerprint: str | None = None
    ai_reference_enabled: bool = False
    demand_requirements: tuple[str, ...] = ()
    reference_style_only: bool = False
    batch_reference: bool = False
    text_demand: str = ""
    text_rejection: Optional[dict] = None


class ItemAnalysisDispatcher:
    """用受控并发处理商品分析和落盘。"""

    def __init__(
        self,
        *,
        concurrency: int,
        skip_ai_analysis: bool,
        seller_loader: SellerLoader,
        image_downloader: ImageDownloader,
        ai_analyzer: AIAnalyzer,
        notifier: Notifier,
        saver: Saver,
        visual_relevance_provider: VisualRelevanceProvider | None = None,
    ) -> None:
        self._semaphore = asyncio.Semaphore(max(1, concurrency))
        self._skip_ai_analysis = skip_ai_analysis
        self._seller_loader = seller_loader
        self._image_downloader = image_downloader
        self._ai_analyzer = ai_analyzer
        self._notifier = notifier
        self._saver = saver
        self._visual_relevance_provider = visual_relevance_provider
        self._tasks: set[asyncio.Task] = set()
        self._reference_jobs: list[ItemAnalysisJob] = []
        self.completed_count = 0
        self.error_code = None

    def submit(self, job: ItemAnalysisJob) -> None:
        key = self._paid_key(job)
        if key and not store_analysis_job(key, job.demand_fingerprint, job):
            return
        self._enqueue(job)

    def resume(self, owner_id, task_id, fingerprint, run_id):
        seen, waiting = analysis_jobs(owner_id, task_id, fingerprint)
        for payload in waiting:
            self._enqueue(replace(ItemAnalysisJob(**payload), run_id=run_id))
        return seen

    def _enqueue(self, job):
        if job.batch_reference:
            self._reference_jobs.append(job)
            return
        task = asyncio.create_task(self._process_with_limit(job))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def join(self, *, run_reference_batch: bool = True) -> None:
        reference_jobs, self._reference_jobs = self._reference_jobs, []
        if run_reference_batch and reference_jobs:
            screened = await asyncio.gather(*(self._screen_reference_job(job) for job in reference_jobs))
            ready = [job for job in screened if job is not None]
            visual_count = sum(job.text_rejection is None for job in ready)
            print(f"   [两阶段筛选] 文字初筛 {len(reference_jobs)} 件，进入 VLM {visual_count} 件。")
            for job in ready:
                self._enqueue(replace(job, batch_reference=False))
        while self._tasks:
            await asyncio.gather(*tuple(self._tasks))

    async def _screen_reference_job(self, job: ItemAnalysisJob) -> ItemAnalysisJob | None:
        if job.reference_style_only:
            return job
        if self._skip_ai_analysis and job.owner_id == ADMIN_USER_ID:
            return job
        if self._skip_ai_analysis:
            self.error_code = "billing_configuration_required"
            return None
        key = self._paid_key(job)
        try:
            async with self._semaphore:
                item_id = (job.final_record.get("商品信息") or {}).get("商品ID")
                requirements = job.demand_requirements or (job.text_demand,)
                with usage_operation(
                    "item_analysis", owner_id=job.owner_id, task_id=job.task_id, run_id=job.run_id,
                    item_id=str(item_id or ""), operation_key=operation_key(key, "text-screen") if key else None,
                ) as journal:
                    result = journal.replay()
                    if result is None:
                        self._check_admission_paused()
                        result = await screen_reference_text(
                            self._ai_analyzer, job.final_record, job.text_demand, requirements, job.keyword,
                        )
                        if result:
                            journal.accept(result)
                if not result:
                    raise WalletError("analysis_failed", "商品文字初筛未完成。")
        except WalletError as exc:
            self.error_code = self.error_code or exc.code
            return None
        except Exception as exc:
            print(f"   [两阶段筛选] 文字初筛异常: {type(exc).__name__}")
            self.error_code = self.error_code or "analysis_failed"
            return None
        if not result.get("is_recommended"):
            return replace(job, reference_style_only=True, text_rejection=result)
        return replace(
            job, reference_style_only=True, prompt_text=reference_style_prompt(),
            demand_requirements=(REFERENCE_STYLE,),
        )

    async def _process_with_limit(self, job: ItemAnalysisJob) -> None:
        async with self._semaphore:
            key = self._paid_key(job)
            if key is None:
                await self._process_job(job)
                return
            try:
                projected = await self._process_job(job)
            except WalletError as exc:
                if exc.code == "ai_no_valid_result":
                    finish_analysis_job(job.owner_id, key, "failed")
                if self.error_code not in {"insufficient_balance", "billing_configuration_required"}:
                    self.error_code = exc.code
            except Exception as exc:
                print(f"   [任务] 付费分析执行异常: {type(exc).__name__}")
                self.error_code = self.error_code or "analysis_failed"
            else:
                if projected:
                    finish_analysis_job(job.owner_id, key, "completed")
                else:
                    self.error_code = self.error_code or "result_projection_failed"

    def _check_admission_paused(self):
        if self.error_code == "insufficient_balance":
            raise WalletError("insufficient_balance", "可用余额不足，补充余额后可以继续。")
        if self.error_code == "billing_configuration_required":
            raise WalletError("billing_configuration_required", "AI 分析配置待管理员处理。")

    @staticmethod
    def _paid_key(job):
        if job.owner_id == ADMIN_USER_ID or not job.demand_fingerprint:
            return None
        item_id = (job.final_record.get("商品信息") or {}).get("商品ID")
        if not item_id:
            raise WalletError("billing_operation_required", "商品缺少稳定标识。")
        return operation_key(job.task_id, job.demand_fingerprint, str(item_id).strip())

    async def _process_job(self, job: ItemAnalysisJob) -> bool:
        record = copy.deepcopy(job.final_record)
        item_data = record.get("商品信息", {}) or {}
        record["卖家信息"] = {} if job.reference_style_only else await self._load_seller_info(job)
        record["ai_analysis"] = await self._build_analysis_result(job, record)
        await self._apply_visual_relevance(job, record)
        saved = await self._saver(record, job.keyword)
        if saved:
            self.completed_count += 1
        await self._notify_if_recommended(item_data, record["ai_analysis"])
        return saved

    async def _load_seller_info(self, job: ItemAnalysisJob) -> dict:
        seller_info = {}
        if job.seller_id:
            try:
                seller_info = await self._seller_loader(job.seller_id)
            except Exception as exc:
                print(f"   [卖家] 采集卖家 {job.seller_id} 信息失败: {exc}")
        merged = copy.deepcopy(seller_info or {})
        merged["卖家芝麻信用"] = job.zhima_credit_text
        merged["卖家注册时长"] = job.registration_duration_text
        return merged

    async def _build_analysis_result(self, job: ItemAnalysisJob, record: dict) -> dict:
        if job.text_rejection is not None:
            return {**job.text_rejection, "analysis_source": "ai", "keyword_hit_count": 0}
        if job.decision_mode == "keyword":
            return self._build_keyword_result(job, record)
        if self._skip_ai_analysis and job.owner_id == ADMIN_USER_ID:
            if job.ai_reference_enabled or job.demand_requirements:
                return self._build_ai_error_result("AI 需求核对未执行，无法推荐。")
            return self._build_skip_ai_result()
        return await self._run_ai_analysis(job, record)

    async def _apply_visual_relevance(self, job: ItemAnalysisJob, record: dict) -> None:
        if not job.visual_filter_enabled or job.decision_mode != "keyword":
            return
        analysis = record["ai_analysis"]
        text_matched = bool(analysis.get("is_recommended"))
        if job.owner_id == ADMIN_USER_ID and (not job.visual_reference_images or self._visual_relevance_provider is None):
            analysis["visual_relevance"] = decide_visual_relevance(
                None,
                threshold=job.visual_similarity_threshold,
                text_matched=text_matched,
                not_scored_reason=(
                    "reference_images_missing"
                    if not job.visual_reference_images
                    else "model_not_installed"
                ),
            )
            return

        image_paths: list[str] = []
        try:
            item_data = record.get("商品信息", {}) or {}
            item_id = item_data.get("商品ID")
            with usage_operation(
                "visual_comparison", owner_id=job.owner_id, task_id=job.task_id, run_id=job.run_id,
                item_id=str(item_id) if item_id is not None else None, operation_key=self._paid_key(job),
            ) as journal:
                visual = journal.replay()
                if visual is None:
                    if journal.paid:
                        self._check_admission_paused()
                        if not job.visual_reference_images or self._visual_relevance_provider is None:
                            raise WalletError("billing_configuration_required", "视觉分析缺少参考图片或供应商配置。")
                    image_urls = item_data.get("商品图片列表", []) or []
                    if not image_urls:
                        if journal.paid:
                            raise WalletError("ai_no_valid_result", "商品缺少可比对的图片。")
                        raise ValueError("candidate_image_missing")
                    image_paths = await self._image_downloader(str(item_id or "unknown"), image_urls[:1], job.task_name)
                    if not image_paths:
                        raise ValueError("candidate_image_download_failed")
                    score = await self._visual_relevance_provider.score(
                        reference_image_paths=job.visual_reference_images, candidate_image_path=image_paths[0],
                    )
                    if isinstance(score, VisualJudgment):
                        visual = decide_remote_visual_relevance(score, text_matched=text_matched)
                    else:
                        visual = decide_visual_relevance(
                            score, threshold=job.visual_similarity_threshold, text_matched=text_matched,
                        )
                    if journal.paid:
                        journal.accept(visual)
        except WalletError:
            raise
        except Exception as exc:
            if job.owner_id != ADMIN_USER_ID:
                raise WalletError("analysis_failed", "图片比对未完成，可以在之后的运行中恢复。") from exc
            visual = decide_visual_relevance(
                None,
                threshold=job.visual_similarity_threshold,
                text_matched=text_matched,
                not_scored_reason=type(exc).__name__,
            )
        finally:
            self._cleanup_images(image_paths)

        analysis["visual_relevance"] = visual
        if visual["decision"] == "keep":
            analysis["is_recommended"] = True
        elif visual["decision"] == "exclude":
            analysis["is_recommended"] = False

    def _build_keyword_result(self, job: ItemAnalysisJob, record: dict) -> dict:
        search_text = build_search_text(record)
        return evaluate_keyword_rules(list(job.keyword_rules), search_text)

    def _build_skip_ai_result(self) -> dict:
        return {
            "analysis_source": "ai",
            "is_recommended": True,
            "reason": "商品已跳过AI分析，直接通知",
            "keyword_hit_count": 0,
        }

    def _build_ai_error_result(self, reason: str, *, error: str = "") -> dict:
        payload = {
            "analysis_source": "ai",
            "is_recommended": False,
            "reason": reason,
            "keyword_hit_count": 0,
        }
        if error:
            payload["error"] = error
        return payload

    async def _run_ai_analysis(self, job: ItemAnalysisJob, record: dict) -> dict:
        image_paths: list[str] = []
        try:
            item_id = (record.get("商品信息") or {}).get("商品ID")
            with usage_operation(
                "item_analysis", owner_id=job.owner_id, task_id=job.task_id, run_id=job.run_id,
                item_id=str(item_id) if item_id is not None else None, operation_key=self._paid_key(job),
            ) as journal:
                ai_result = journal.replay()
                if ai_result is None:
                    if journal.paid:
                        self._check_admission_paused()
                        if self._skip_ai_analysis or not job.prompt_text:
                            raise WalletError("billing_configuration_required", "AI 分析未启用或缺少分析标准。")
                    elif not job.prompt_text:
                        return self._build_ai_error_result("任务未配置AI prompt，跳过分析。")
                    if job.ai_reference_enabled and not job.visual_reference_images:
                        return self._build_ai_error_result(
                            "参考图不可用，无法核对商品。", error="reference_images_missing",
                        )
                    image_paths = await self._download_images(job, record)
                    if job.ai_reference_enabled:
                        if not image_paths:
                            return self._build_ai_error_result(
                                "闲鱼商品实拍不可用，无法与参考图核对。", error="candidate_images_missing",
                            )
                        model_record = {"商品信息": {"商品ID": item_id}} if job.reference_style_only else record
                        ai_result = await self._ai_analyzer(
                            model_record, image_paths, job.prompt_text,
                            reference_image_paths=job.visual_reference_images,
                        )
                        if job.reference_style_only and visual_result_uncertain(ai_result):
                            extra_urls = reference_candidate_urls(record.get("商品信息") or {})[1:]
                            if extra_urls:
                                self._cleanup_images(image_paths)
                                image_paths = await self._image_downloader(str(item_id), extra_urls, job.task_name)
                                if image_paths:
                                    ai_result = await self._ai_analyzer(
                                        model_record, image_paths, job.prompt_text,
                                        reference_image_paths=job.visual_reference_images,
                                    )
                    else:
                        ai_result = await self._ai_analyzer(record, image_paths, job.prompt_text)
                    if ai_result:
                        if job.demand_requirements:
                            apply_requirement_decision(
                                ai_result, job.demand_requirements, record, product_image_count=len(image_paths),
                                has_reference_check=job.ai_reference_enabled,
                                reference_style_only=job.reference_style_only,
                            )
                        journal.accept(ai_result)
            if not ai_result:
                if job.owner_id != ADMIN_USER_ID:
                    raise WalletError("billing_configuration_required", "AI 分析暂不可用。")
                return self._build_ai_error_result(
                    "AI analysis returned None after retries.",
                    error="AI analysis returned None after retries.",
                )
            ai_result.setdefault("analysis_source", "ai")
            ai_result.setdefault("keyword_hit_count", 0)
            return ai_result
        except WalletError:
            raise
        except Exception as exc:
            if job.owner_id != ADMIN_USER_ID:
                raise WalletError("analysis_failed", "商品分析未完成。") from exc
            return self._build_ai_error_result(
                f"AI分析异常: {exc}",
                error=str(exc),
            )
        finally:
            self._cleanup_images(image_paths)

    async def _download_images(self, job: ItemAnalysisJob, record: dict) -> list[str]:
        if not job.analyze_images:
            return []
        item_data = record.get("商品信息", {}) or {}
        image_urls = item_data.get("商品图片列表", [])
        if job.reference_style_only:
            image_urls = reference_candidate_urls(item_data)[:1]
        if not image_urls:
            return []
        return await self._image_downloader(
            item_data["商品ID"],
            image_urls,
            job.task_name,
        )

    def _cleanup_images(self, image_paths: list[str]) -> None:
        for img_path in image_paths:
            try:
                if os.path.exists(img_path):
                    os.remove(img_path)
            except Exception as exc:
                print(f"   [图片] 删除图片文件时出错: {exc}")

    async def _notify_if_recommended(self, item_data: dict, analysis_result: dict) -> None:
        if not analysis_result.get("is_recommended"):
            return
        try:
            await self._notifier(item_data, analysis_result.get("reason", "无"))
        except Exception as exc:
            print(f"   [通知] 发送推荐通知失败: {exc}")
