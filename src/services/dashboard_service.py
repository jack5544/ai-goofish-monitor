"""
Dashboard 聚合服务
统一汇总任务、结果文件和最近活动，供首页概览使用。
"""
from __future__ import annotations

from typing import Any

from src.domain.models.task import Task
from src.infrastructure.persistence.storage_names import TENANT_RESULT_PREFIX, build_result_filename, task_storage_key
from src.services.web_session_service import ADMIN_USER_ID
from src.services.dashboard_payloads import (
    build_empty_summary,
    build_task_state_activities,
    normalize_text,
    serialize_timestamp,
    sort_key_by_activity_time,
    sort_key_by_latest_time,
    summarize_result_file,
)
from src.services.result_storage_service import list_result_filenames

MAX_RECENT_ACTIVITIES = 8


def _build_summary_metrics(tasks: list[Task], summary_list: list[dict[str, Any]], last_updated_at: Any) -> dict[str, Any]:
    return {
        "enabled_tasks": sum(1 for task in tasks if task.enabled),
        "running_tasks": sum(1 for task in tasks if task.is_running),
        "result_files": sum(1 for item in summary_list if item.get("filename")),
        "scanned_items": sum(int(item["total_items"]) for item in summary_list),
        "recommended_items": sum(int(item["recommended_items"]) for item in summary_list),
        "ai_recommended_items": sum(int(item["ai_recommended_items"]) for item in summary_list),
        "keyword_recommended_items": sum(int(item["keyword_recommended_items"]) for item in summary_list),
        "last_updated_at": serialize_timestamp(last_updated_at),
    }


async def build_dashboard_snapshot(tasks: list[Task], *, owner_id: str | None = None) -> dict[str, Any]:
    task_lookup = {normalize_text(task.keyword): task for task in tasks}
    owned_result_tasks = {
        build_result_filename(task_storage_key(task.keyword, task.owner_id, task.id)): task
        for task in tasks if task.owner_id != ADMIN_USER_ID
    }
    task_summaries: dict[str, dict[str, Any]] = {
        task.id: build_empty_summary(task) for task in tasks
    }
    recent_activities = build_task_state_activities(tasks)
    latest_updated_at = None

    for filename in await list_result_filenames():
        scoped_filename = filename.lower().startswith(TENANT_RESULT_PREFIX)
        if owner_id == ADMIN_USER_ID and scoped_filename:
            continue
        if owner_id not in (None, ADMIN_USER_ID) and filename not in owned_result_tasks:
            continue
        summary, activities, file_latest_time = await summarize_result_file(
            filename, task_lookup, task=owned_result_tasks.get(filename),
        )
        if summary:
            task_summaries[summary["task_id"] if summary["task_id"] is not None else filename] = summary
        recent_activities.extend(activities)
        if file_latest_time and (latest_updated_at is None or file_latest_time > latest_updated_at):
            latest_updated_at = file_latest_time

    summary_list = sorted(task_summaries.values(), key=sort_key_by_latest_time, reverse=True)
    focus_file = next((item["filename"] for item in summary_list if item.get("filename")), None)
    return {
        "summary": _build_summary_metrics(tasks, summary_list, latest_updated_at),
        "task_summaries": summary_list,
        "recent_activities": sorted(
            recent_activities,
            key=sort_key_by_activity_time,
            reverse=True,
        )[:MAX_RECENT_ACTIVITIES],
        "focus_file": focus_file,
    }
