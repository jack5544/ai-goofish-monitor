"""
任务管理服务
封装任务相关的业务逻辑
"""
from typing import List, Optional
from src.domain.models.task import Task, TaskCreate, TaskUpdate
from src.domain.repositories.task_repository import TaskRepository


class TaskService:
    """任务管理服务"""

    def __init__(self, repository: TaskRepository, owner_id: str | None = None):
        self.repository = repository
        self.owner_id = owner_id

    def for_owner(self, owner_id: str) -> "TaskService":
        return TaskService(self.repository, owner_id=owner_id)

    async def get_schedulable_tasks(self) -> List[Task]:
        """The scheduler is global; the calling user's view must not remove others' jobs."""
        return await self.repository.find_all()

    async def get_all_tasks(self) -> List[Task]:
        """获取所有任务"""
        tasks = await self.repository.find_all()
        return [task for task in tasks if self.owner_id is None or task.owner_id == self.owner_id]

    async def get_task(self, task_id: int) -> Optional[Task]:
        """获取单个任务"""
        task = await self.repository.find_by_id(task_id)
        return task if task and (self.owner_id is None or task.owner_id == self.owner_id) else None

    async def create_task(self, task_create: TaskCreate, *, generation_job_id: str | None = None) -> Task:
        """创建新任务"""
        task = Task(
            **task_create.model_dump(), is_running=False,
            owner_id=self.owner_id or "administrator",
        )
        if generation_job_id:
            return await self.repository.save_generated(task, generation_job_id)
        return await self.repository.save(task)

    async def update_task(self, task_id: int, task_update: TaskUpdate) -> Task:
        """更新任务"""
        task = await self.get_task(task_id)
        if not task:
            raise ValueError(f"任务 {task_id} 不存在")

        updated_task = task.apply_update(task_update)
        update = getattr(self.repository, "update", self.repository.save)
        return await update(updated_task)

    async def delete_task(self, task_id: int) -> bool:
        """删除任务"""
        if self.owner_id is not None and not await self.get_task(task_id):
            return False
        return await self.repository.delete(task_id)

    async def update_task_status(self, task_id: int, is_running: bool) -> Task:
        """更新任务运行状态"""
        task_update = TaskUpdate(is_running=is_running)
        return await self.update_task(task_id, task_update)
