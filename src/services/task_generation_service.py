"""
任务生成作业服务
"""
import asyncio
from copy import deepcopy
import threading
from typing import Awaitable, Dict, Iterable, Optional
from uuid import uuid4

from src.domain.models.task import Task, TaskGenerateRequest
from src.infrastructure.persistence.sqlite_connection import init_schema, sqlite_connection
from src.services.web_session_service import ADMIN_USER_ID
from src.domain.models.task_generation import TaskGenerationJob, TaskGenerationStep

DEFAULT_GENERATION_STEPS: tuple[tuple[str, str], ...] = (
    ("prepare", "接收创建请求"),
    ("reference", "读取买家原始需求"),
    ("prompt", "构建提示词"),
    ("llm", "调用 AI 生成标准"),
    ("persist", "保存分析标准"),
    ("task", "创建任务记录"),
)


class TaskGenerationService:
    """管理 AI 任务生成的后台作业状态"""

    def __init__(self, step_specs: Iterable[tuple[str, str]] = DEFAULT_GENERATION_STEPS):
        self._step_specs = tuple(step_specs)
        self._jobs: Dict[str, TaskGenerationJob] = {}
        self._owners: dict[str, str] = {}
        self._lock = threading.Lock()
        self._workers: set[threading.Thread] = set()

    async def create_job(
        self, task_name: str, *, owner_id=ADMIN_USER_ID, request: TaskGenerateRequest | None = None,
    ) -> TaskGenerationJob:
        job = TaskGenerationJob(
            job_id=uuid4().hex,
            task_name=task_name,
            steps=[
                TaskGenerationStep(key=key, label=label)
                for key, label in self._step_specs
            ],
        )
        with self._lock:
            if owner_id != ADMIN_USER_ID:
                with sqlite_connection() as conn:
                    init_schema(conn)
                    conn.execute(
                        "INSERT INTO paid_generation_jobs(id, owner_id, request_json, job_json) VALUES (?, ?, ?, ?)",
                        (job.job_id, owner_id, request.model_dump_json(), job.model_dump_json()),
                    )
                    conn.commit()
            self._owners[job.job_id] = owner_id
            self._jobs[job.job_id] = job
            return deepcopy(job)

    async def get_job(self, job_id: str, *, owner_id=ADMIN_USER_ID) -> Optional[TaskGenerationJob]:
        with self._lock:
            if self._owners.get(job_id) == owner_id:
                return deepcopy(self._jobs[job_id])
        if owner_id == ADMIN_USER_ID:
            return None
        with sqlite_connection() as conn:
            init_schema(conn)
            row = conn.execute(
                "SELECT job_json FROM paid_generation_jobs WHERE id = ? AND owner_id = ?",
                (job_id, owner_id),
            ).fetchone()
        return TaskGenerationJob.model_validate_json(row[0]) if row else None

    def restore_unfinished(self):
        with sqlite_connection() as conn:
            init_schema(conn)
            rows = conn.execute(
                """SELECT j.* FROM paid_generation_jobs j LEFT JOIN ai_operations o
                   ON o.owner_id = j.owner_id AND o.job_id = j.id
                   LEFT JOIN ai_settlements s ON s.operation_id = o.id
                   WHERE json_extract(j.job_json, '$.status') IN ('queued', 'running')
                   OR (j.task_id IS NULL AND s.state IN ('receipt', 'settled'))"""
            ).fetchall()
        with self._lock:
            recovered = []
            for row in rows:
                job_id = row["id"]
                if job_id in self._jobs:
                    continue
                self._jobs[job_id] = TaskGenerationJob.model_validate_json(row["job_json"])
                self._owners[job_id] = row["owner_id"]
                recovered.append((job_id, row["owner_id"], TaskGenerateRequest.model_validate_json(row["request_json"])))
            return recovered

    def _persist_locked(self, job):
        owner_id = self._owners.get(job.job_id, ADMIN_USER_ID)
        if owner_id == ADMIN_USER_ID:
            return
        with sqlite_connection() as conn:
            conn.execute(
                "UPDATE paid_generation_jobs SET job_json = ? WHERE id = ? AND owner_id = ?",
                (job.model_dump_json(), job.job_id, owner_id),
            )
            conn.commit()

    def track(self, coroutine: Awaitable[None]) -> None:
        thread: Optional[threading.Thread] = None

        def runner() -> None:
            try:
                asyncio.run(coroutine)
            finally:
                if thread is None:
                    return
                with self._lock:
                    self._workers.discard(thread)

        thread = threading.Thread(target=runner, daemon=True)
        with self._lock:
            self._workers.add(thread)
        thread.start()

    async def advance(self, job_id: str, step_key: str, message: str) -> TaskGenerationJob:
        with self._lock:
            job = self._require_job(job_id)
            target_index = self._find_step_index(job, step_key)
            job.status = "running"
            job.current_step = step_key
            job.message = message
            for index, step in enumerate(job.steps):
                if step.status == "failed":
                    continue
                if index < target_index:
                    step.status = "completed"
                elif index == target_index:
                    step.status = "running"
                    step.message = message
                elif step.status != "pending":
                    step.status = "pending"
                    step.message = ""
            self._persist_locked(job)
            return deepcopy(job)

    async def complete(self, job_id: str, task: Task, message: str) -> TaskGenerationJob:
        with self._lock:
            job = self._require_job(job_id)
            job.status = "completed"
            job.current_step = None
            job.message = message
            job.error = None
            job.error_code = None
            job.task = task
            for step in job.steps:
                if step.status != "failed":
                    step.status = "completed"
            self._persist_locked(job)
            return deepcopy(job)

    async def fail(
        self,
        job_id: str,
        error: str,
        step_key: Optional[str] = None,
        error_code: Optional[str] = None,
    ) -> TaskGenerationJob:
        with self._lock:
            job = self._require_job(job_id)
            failed_step = step_key or job.current_step
            job.status = "failed"
            job.error = error
            job.error_code = error_code
            job.message = error
            job.current_step = failed_step
            if failed_step:
                step = self._find_step(job, failed_step)
                if step:
                    step.status = "failed"
                    step.message = error
            self._persist_locked(job)
            return deepcopy(job)

    def _require_job(self, job_id: str) -> TaskGenerationJob:
        job = self._jobs.get(job_id)
        if not job:
            raise KeyError(f"任务生成作业不存在: {job_id}")
        return job

    def _find_step(self, job: TaskGenerationJob, step_key: str) -> Optional[TaskGenerationStep]:
        for step in job.steps:
            if step.key == step_key:
                return step
        return None

    def _find_step_index(self, job: TaskGenerationJob, step_key: str) -> int:
        for index, step in enumerate(job.steps):
            if step.key == step_key:
                return index
        raise KeyError(f"未知的任务生成步骤: {step_key}")
