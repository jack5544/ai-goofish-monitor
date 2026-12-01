
import asyncio

from src.domain.models.task import TaskCreate
from src.infrastructure.persistence.sqlite_connection import init_schema, sqlite_connection
from src.infrastructure.persistence.sqlite_task_repository import SqliteTaskRepository
from src.services.task_service import TaskService


def test_legacy_tasks_and_results_keep_administrator_ownership(tmp_path):
    db = str(tmp_path / "app.sqlite3")
    repository = SqliteTaskRepository(db, legacy_config_file=None)
    service = TaskService(repository)

    async def scenario():
        task = await service.create_task(TaskCreate(task_name="Legacy", keyword="camera", description="fixture"))
        with sqlite_connection(db) as conn:
            conn.execute("DROP INDEX idx_tasks_owner")
            conn.execute("ALTER TABLE tasks DROP COLUMN owner_id")
            conn.execute("ALTER TABLE web_sessions DROP COLUMN user_id")
            conn.execute("INSERT INTO web_sessions VALUES ('old', 'admin', 'csrf', 'x', 'y', NULL)")
            conn.commit()
            init_schema(conn)
            init_schema(conn)
            assert conn.execute("SELECT owner_id FROM tasks WHERE id=?", (task.id,)).fetchone()[0] == "administrator"
            assert conn.execute("SELECT user_id FROM web_sessions").fetchone()[0] is None
        assert len(await service.for_owner("administrator").get_all_tasks()) == 1
        assert not await service.for_owner("someone-else").get_all_tasks()

        assert await service.delete_task(task.id)
        new_task = await service.create_task(TaskCreate(task_name="New", keyword="camera", description="fixture"))
        assert new_task.id > task.id

    asyncio.run(scenario())
