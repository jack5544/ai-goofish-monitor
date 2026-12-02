"""
任务生成作业执行器
"""
import os
from pathlib import Path
from uuid import uuid4

import aiofiles

from src.domain.models.task import TaskCreate, TaskGenerateRequest
from src.prompt_utils import generate_criteria
from src.services.ai_billing_service import operation_key
from src.services.wallet_service import WalletError
from src.services.ai_usage_service import usage_operation
from src.services.web_session_service import ADMIN_USER_ID
from src.services.scheduler_service import SchedulerService
from src.services.task_generation_service import TaskGenerationService
from src.services.task_service import TaskService

def build_criteria_filename(keyword: str) -> str:
    safe_keyword = "".join(
        char for char in keyword.lower().replace(" ", "_")
        if char.isalnum() or char in "_-"
    ).rstrip()
    return f"prompts/{safe_keyword}_criteria.txt"


def build_task_create(req: TaskGenerateRequest, criteria_file: str) -> TaskCreate:
    return TaskCreate(
        task_name=req.task_name,
        enabled=True,
        keyword=req.keyword,
        description=req.description or "",
        analyze_images=req.analyze_images,
        max_pages=req.max_pages,
        personal_only=req.personal_only,
        min_price=req.min_price,
        max_price=req.max_price,
        cron=req.cron,
        ai_prompt_base_file="prompts/base_prompt.txt",
        ai_prompt_criteria_file=criteria_file,
        account_state_file=req.account_state_file,
        account_strategy=req.account_strategy,
        free_shipping=req.free_shipping,
        new_publish_option=req.new_publish_option,
        region=req.region,
        decision_mode=req.decision_mode or "ai",
        keyword_rules=req.keyword_rules,
        require_exact_title=req.require_exact_title,
        visual_filter_enabled=req.visual_filter_enabled,
        ai_reference_enabled=req.ai_reference_enabled,
        visual_reference_images=req.visual_reference_images,
        visual_similarity_threshold=req.visual_similarity_threshold,
    )


def owned_criteria_filename(owner_id: str, key: str) -> str:
    return f"prompts/users/{owner_id}/{key}_criteria.txt"


async def save_generated_criteria(output_filename: str, generated_criteria: str) -> None:
    if not generated_criteria or not generated_criteria.strip():
        raise RuntimeError("AI 未能生成分析标准，返回内容为空。")

    output = Path(output_filename)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(f".{uuid4().hex}.tmp")
    try:
        async with aiofiles.open(temporary, "w", encoding="utf-8") as file:
            await file.write(generated_criteria)
        os.replace(temporary, output)
    finally:
        temporary.unlink(missing_ok=True)


async def reload_scheduler(
    task_service: TaskService,
    scheduler_service: SchedulerService,
) -> None:
    tasks = await task_service.get_schedulable_tasks()
    await scheduler_service.reload_jobs(tasks)


async def advance_job(
    generation_service: TaskGenerationService,
    job_id: str,
    step_key: str,
    message: str,
) -> None:
    await generation_service.advance(job_id, step_key, message)


async def run_ai_generation_job(
    *,
    job_id: str,
    req: TaskGenerateRequest,
    task_service: TaskService,
    scheduler_service: SchedulerService,
    generation_service: TaskGenerationService,
) -> None:
    owner_id = task_service.owner_id or ADMIN_USER_ID
    paid = owner_id != ADMIN_USER_ID
    key = operation_key("criteria_generation", job_id)
    output_filename = owned_criteria_filename(owner_id, key) if paid else build_criteria_filename(req.keyword)
    try:
        await advance_job(
            generation_service,
            job_id,
            "prepare",
            "已接收请求，开始准备分析标准。",
        )

        async def report_progress(step_key: str, message: str) -> None:
            await advance_job(generation_service, job_id, step_key, message)

        with usage_operation(
            "criteria_generation", owner_id=owner_id, job_id=job_id, operation_key=key,
        ) as journal:
            generated_criteria = journal.replay()
            if generated_criteria is None:
                generated_criteria = await generate_criteria(
                    user_description=req.description or "",
                    reference_file_path="prompts/macbook_criteria.txt",
                    progress_callback=report_progress,
                )
                if generated_criteria and generated_criteria.strip():
                    journal.accept(generated_criteria)

        await advance_job(
            generation_service,
            job_id,
            "persist",
            f"正在保存分析标准到 {output_filename}。",
        )
        await save_generated_criteria(output_filename, generated_criteria)

        await advance_job(
            generation_service,
            job_id,
            "task",
            "分析标准已生成，正在创建任务记录。",
        )
        task = await task_service.create_task(build_task_create(req, output_filename), generation_job_id=job_id if paid else None)
        if not paid:
            journal.link_task(task.id)
        await reload_scheduler(task_service, scheduler_service)
        await generation_service.complete(job_id, task, f"任务“{req.task_name}”创建完成。")
    except WalletError as exc:
        await generation_service.fail(job_id, str(exc), error_code=exc.code)
    except Exception as exc:
        if not paid and os.path.exists(output_filename):
            os.remove(output_filename)
        await generation_service.fail(job_id, "AI 任务生成失败。" if paid else f"AI 任务生成失败: {exc}")
