"""
基于 SQLite 的任务仓储实现。
"""
from __future__ import annotations

import asyncio
import json
from typing import List, Optional

from src.domain.models.task import Task
from src.domain.repositories.task_repository import TaskRepository
from src.infrastructure.persistence.sqlite_bootstrap import bootstrap_sqlite_storage
from src.infrastructure.persistence.sqlite_connection import sqlite_connection


def _row_to_task(row) -> Task:
    payload = dict(row)
    payload["enabled"] = bool(payload["enabled"])
    payload["analyze_images"] = bool(payload["analyze_images"])
    payload["personal_only"] = bool(payload["personal_only"])
    payload["free_shipping"] = bool(payload["free_shipping"])
    payload["is_running"] = bool(payload["is_running"])
    payload["keyword_rules"] = json.loads(payload.pop("keyword_rules_json") or "[]")
    payload["require_exact_title"] = bool(payload["require_exact_title"])
    payload["visual_filter_enabled"] = bool(payload["visual_filter_enabled"])
    payload["ai_reference_enabled"] = bool(payload["ai_reference_enabled"])
    payload["visual_reference_images"] = json.loads(
        payload.pop("visual_reference_images_json") or "[]"
    )
    return Task(**payload)


def find_task_by_name_sync(task_name: str) -> Task | None:
    bootstrap_sqlite_storage()
    with sqlite_connection() as conn:
        row = conn.execute(
            "SELECT * FROM tasks WHERE task_name = ? ORDER BY id ASC LIMIT 1",
            (task_name,),
        ).fetchone()
    return _row_to_task(row) if row else None


def find_task_by_id_sync(task_id: int) -> Task | None:
    bootstrap_sqlite_storage()
    with sqlite_connection() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return _row_to_task(row) if row else None


class SqliteTaskRepository(TaskRepository):
    """基于 SQLite 的任务仓储"""

    def __init__(
        self,
        db_path: str | None = None,
        legacy_config_file: str | None = "config.json",
    ):
        self.db_path = db_path
        self.legacy_config_file = legacy_config_file

    async def find_all(self) -> List[Task]:
        return await asyncio.to_thread(self._find_all_sync)

    async def find_by_id(self, task_id: int) -> Optional[Task]:
        return await asyncio.to_thread(self._find_by_id_sync, task_id)

    async def save(self, task: Task) -> Task:
        return await asyncio.to_thread(self._save_sync, task)

    async def save_generated(self, task: Task, job_id: str) -> Task:
        return await asyncio.to_thread(self._save_sync, task, generation_job_id=job_id)

    async def delete(self, task_id: int) -> bool:
        return await asyncio.to_thread(self._delete_sync, task_id)

    def _find_all_sync(self) -> List[Task]:
        bootstrap_sqlite_storage(
            self.db_path,
            legacy_config_file=self.legacy_config_file,
        )
        with sqlite_connection(self.db_path) as conn:
            rows = conn.execute("SELECT * FROM tasks ORDER BY id ASC").fetchall()
        return [_row_to_task(row) for row in rows]

    def _find_by_id_sync(self, task_id: int) -> Optional[Task]:
        bootstrap_sqlite_storage(
            self.db_path,
            legacy_config_file=self.legacy_config_file,
        )
        with sqlite_connection(self.db_path) as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return _row_to_task(row) if row else None

    async def update(self, task: Task) -> Task:
        return await asyncio.to_thread(self._save_sync, task, update_only=True)

    def _save_sync(self, task: Task, *, update_only: bool = False, generation_job_id: str | None = None) -> Task:
        bootstrap_sqlite_storage(
            self.db_path,
            legacy_config_file=self.legacy_config_file,
        )
        with sqlite_connection(self.db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            if generation_job_id:
                job = conn.execute(
                    "SELECT task_id FROM paid_generation_jobs WHERE id = ? AND owner_id = ?",
                    (generation_job_id, task.owner_id),
                ).fetchone()
                if job is None:
                    raise ValueError("找不到对应的需求生成作业。")
                if job["task_id"] is not None:
                    existing = conn.execute(
                        "SELECT * FROM tasks WHERE id = ? AND owner_id = ?",
                        (job["task_id"], task.owner_id),
                    ).fetchone()
                    if existing is None:
                        raise ValueError("生成的任务已删除。")
                    return _row_to_task(existing)
            task_id = task.id
            if update_only and not conn.execute(
                "SELECT 1 FROM tasks WHERE id = ? AND owner_id = ?", (task_id, task.owner_id)
            ).fetchone():
                raise ValueError(f"任务 {task_id} 不存在")
            if task_id is None:
                task_id = self._next_task_id(conn)
            payload = self._task_values(task.model_copy(update={"id": task_id}))
            conn.execute(
                """
                INSERT OR REPLACE INTO tasks (
                    id, owner_id, task_name, enabled, keyword, description, analyze_images,
                    max_pages, personal_only, min_price, max_price, cron,
                    ai_prompt_base_file, ai_prompt_criteria_file, account_state_file,
                    account_strategy, free_shipping, new_publish_option, region,
                    decision_mode, keyword_rules_json, require_exact_title, visual_filter_enabled,
                    visual_reference_images_json, visual_similarity_threshold, ai_reference_enabled, is_running
                ) VALUES (
                    :id, :owner_id, :task_name, :enabled, :keyword, :description, :analyze_images,
                    :max_pages, :personal_only, :min_price, :max_price, :cron,
                    :ai_prompt_base_file, :ai_prompt_criteria_file, :account_state_file,
                    :account_strategy, :free_shipping, :new_publish_option, :region,
                    :decision_mode, :keyword_rules_json, :require_exact_title, :visual_filter_enabled,
                    :visual_reference_images_json, :visual_similarity_threshold, :ai_reference_enabled, :is_running
                )
                """,
                payload,
            )
            if generation_job_id:
                conn.execute(
                    "UPDATE paid_generation_jobs SET task_id = ? WHERE id = ?", (task_id, generation_job_id),
                )
                conn.execute(
                    "UPDATE ai_operations SET task_id = ? WHERE owner_id = ? AND job_id = ?",
                    (task_id, task.owner_id, generation_job_id),
                )
            conn.commit()
        return task.model_copy(update={"id": task_id})

    def _delete_sync(self, task_id: int) -> bool:
        bootstrap_sqlite_storage(
            self.db_path,
            legacy_config_file=self.legacy_config_file,
        )
        with sqlite_connection(self.db_path) as conn:
            cursor = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
            conn.commit()
        return cursor.rowcount > 0

    def _next_task_id(self, conn) -> int:
        row = conn.execute("SELECT COALESCE(MAX(id), -1) AS max_id FROM tasks").fetchone()
        sequence = conn.execute("SELECT value FROM app_metadata WHERE key = 'last_task_id'").fetchone()
        task_id = max(row["max_id"], int(sequence["value"]) if sequence else -1) + 1
        conn.execute(
            "INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('last_task_id', ?)",
            (str(task_id),),
        )
        return task_id

    def _task_values(self, task: Task) -> dict:
        values = task.model_dump()
        values["enabled"] = int(task.enabled)
        values["analyze_images"] = int(task.analyze_images)
        values["personal_only"] = int(task.personal_only)
        values["free_shipping"] = int(task.free_shipping)
        values["is_running"] = int(task.is_running)
        values["keyword_rules_json"] = json.dumps(task.keyword_rules or [], ensure_ascii=False)
        values["require_exact_title"] = int(task.require_exact_title)
        values["visual_filter_enabled"] = int(task.visual_filter_enabled)
        values["ai_reference_enabled"] = int(bool(task.ai_reference_enabled))
        values["visual_reference_images_json"] = json.dumps(
            task.visual_reference_images or [], ensure_ascii=False
        )
        values.pop("keyword_rules", None)
        values.pop("visual_reference_images", None)
        return values
