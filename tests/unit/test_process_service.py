import asyncio
import sys
from types import SimpleNamespace

from src.services.process_service import ProcessService
from src.domain.models.task import Task, TaskCreate


class FakeProcess:
    def __init__(self, pid: int):
        self.pid = pid
        self.returncode = None
        self._done = asyncio.Event()

    async def wait(self):
        await self._done.wait()
        return self.returncode

    def finish(self, returncode: int = 0):
        self.returncode = returncode
        self._done.set()

    def terminate(self):
        self.finish(-15)

    def kill(self):
        self.finish(-9)


def test_process_service_marks_task_stopped_when_process_exits(monkeypatch, tmp_path):
    fake_process = FakeProcess(pid=4321)
    events = []

    monkeypatch.setattr(
        "src.services.process_service.find_task_by_id_sync",
        lambda task_id: Task(id=task_id, **TaskCreate(task_name="task-a", keyword="a", description="fixture").model_dump()),
    )

    async def run_scenario():
        service = ProcessService()
        service.failure_guard.should_skip_start = lambda *args, **kwargs: SimpleNamespace(
            skip=False,
            should_notify=False,
            reason="",
            consecutive_failures=0,
            paused_until=None,
        )

        stopped = asyncio.Event()

        async def on_started(task_id: int):
            events.append(("started", task_id))

        async def on_stopped(task_id: int):
            events.append(("stopped", task_id))
            stopped.set()

        service.set_lifecycle_hooks(on_started=on_started, on_stopped=on_stopped)

        async def fake_create_subprocess_exec(*_args, **_kwargs):
            return fake_process

        monkeypatch.setattr(
            "src.services.process_service.build_task_log_path",
            lambda task_id, _task_name: str(tmp_path / f"task-{task_id}.log"),
        )
        monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)

        started = await service.start_task(0, "task-a")
        assert started is True
        assert events == [("started", 0)]
        assert service.is_running(0) is True

        fake_process.finish(0)
        await asyncio.wait_for(stopped.wait(), timeout=1)

        assert ("stopped", 0) in events
        assert service.is_running(0) is False

    asyncio.run(run_scenario())


def test_process_service_reindexes_runtime_maps_after_delete():
    service = ProcessService()
    proc_a = object()
    proc_c = object()
    watcher_a = object()
    watcher_c = object()

    service.processes = {0: proc_a, 2: proc_c}
    service.log_paths = {0: "a.log", 2: "c.log"}
    service.task_names = {0: "A", 2: "C"}
    service.exit_watchers = {0: watcher_a, 2: watcher_c}

    service.reindex_after_delete(1)

    assert service.processes == {0: proc_a, 1: proc_c}
    assert service.log_paths == {0: "a.log", 1: "c.log"}
    assert service.task_names == {0: "A", 1: "C"}
    assert service.exit_watchers == {0: watcher_a, 1: watcher_c}


def test_process_service_adds_debug_limit_arg_when_env_enabled(monkeypatch):
    monkeypatch.setenv("SPIDER_DEBUG_LIMIT", "1")
    service = ProcessService()

    command = service._build_spawn_command(42)

    assert command == [
        sys.executable,
        "-u",
        "spider_v2.py",
        "--task-id",
        "42",
        "--debug-limit",
        "1",
    ]

def test_member_failure_still_pauses_task_without_sending_admin_notification(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from src import scraper
    from src.failure_guard import FailureGuard

    guard = FailureGuard(str(tmp_path / "guard.json"), threshold=2)
    notify = AsyncMock()
    monkeypatch.setattr(scraper, "FAILURE_GUARD", guard)
    monkeypatch.setattr(scraper, "send_ntfy_notification", notify)
    task_key = "__owner_member_task_42"
    for _ in range(2):
        asyncio.run(scraper._record_task_failure(
            {"task_name": "Shared", "keyword": "camera"}, "fixture failure",
            cookie_path=None, task_key=task_key, notify_admin=False,
        ))
    assert guard.should_skip_start(task_key, cookie_path=None).skip
    assert not guard.should_skip_start("Shared", cookie_path=None).skip
    notify.assert_not_awaited()
