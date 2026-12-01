"""
FastAPI 依赖注入
提供服务实例的创建和管理
"""
from fastapi import Depends, HTTPException, Request
from src.services.task_service import TaskService
from src.services.notification_service import NotificationService, build_notification_service
from src.services.ai_service import AIAnalysisService
from src.services.process_service import ProcessService
from src.services.scheduler_service import SchedulerService
from src.services.task_generation_service import TaskGenerationService
from src.services.web_session_service import (
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
    WebSessionRecord,
    WebSessionService,
)
from src.infrastructure.persistence.sqlite_task_repository import SqliteTaskRepository
from src.infrastructure.external.ai_client import AIClient


# 全局 ProcessService 实例（将在 app.py 中设置）
_process_service_instance = None
_scheduler_service_instance = None
_task_generation_service_instance = None
_web_session_service_instance = None


def set_process_service(service: ProcessService):
    """设置全局 ProcessService 实例"""
    global _process_service_instance
    _process_service_instance = service


def set_scheduler_service(service: SchedulerService):
    """设置全局 SchedulerService 实例"""
    global _scheduler_service_instance
    _scheduler_service_instance = service


def set_task_generation_service(service: TaskGenerationService):
    """设置全局 TaskGenerationService 实例"""
    global _task_generation_service_instance
    _task_generation_service_instance = service


def set_web_session_service(service: WebSessionService | None):
    """设置全局 WebSessionService 实例（测试可覆盖）。"""
    global _web_session_service_instance
    _web_session_service_instance = service


def get_web_session_service() -> WebSessionService:
    """获取服务端会话服务实例。"""
    global _web_session_service_instance
    if _web_session_service_instance is None:
        _web_session_service_instance = WebSessionService()
    return _web_session_service_instance


def require_web_session(
    request: Request,
    session_service: WebSessionService = Depends(get_web_session_service),
) -> WebSessionRecord:
    """校验服务端会话；仅凭 localStorage 的登录标记不能通过。"""
    session_id = request.cookies.get(SESSION_COOKIE_NAME)
    record = session_service.validate_session(session_id)
    if record is None:
        raise HTTPException(
            status_code=401,
            detail={"code": "unauthorized", "message": "登录状态无效或已过期"},
        )
    return record


def require_csrf(
    request: Request,
    session: WebSessionRecord = Depends(require_web_session),
    session_service: WebSessionService = Depends(get_web_session_service),
) -> WebSessionRecord:
    """写操作必须同时通过 session 绑定 CSRF 与双提交 cookie 校验。"""
    header_token = request.headers.get(CSRF_HEADER_NAME)
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    if (
        not header_token
        or not cookie_token
        or not secrets_compare(header_token, cookie_token)
        or not session_service.verify_csrf(session, header_token)
    ):
        raise HTTPException(
            status_code=403,
            detail={"code": "csrf_failed", "message": "CSRF 校验失败"},
        )
    return session


def secrets_compare(left: str, right: str) -> bool:
    import hmac

    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def console_session(request: Request, sessions: WebSessionService = Depends(get_web_session_service)):
    """Default HTTP API boundary, including the legacy write endpoints."""
    session = require_web_session(request, sessions)
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        require_csrf(request, session, sessions)
    request.state.console_session = session
    return session


def administrator_session(session: WebSessionRecord = Depends(console_session)):
    if not session.is_admin:
        raise HTTPException(status_code=403, detail={"code": "administrator_required"})
    return session


# 服务依赖注入
def get_task_service() -> TaskService:
    """获取任务管理服务实例"""
    repository = SqliteTaskRepository()
    return TaskService(repository)


def get_scoped_task_service(request: Request, service: TaskService = Depends(get_task_service)):
    session = getattr(request.state, "console_session", None)
    return service.for_owner(session.user_id) if session else service


def get_notification_service() -> NotificationService:
    """获取通知服务实例"""
    return build_notification_service()


def get_ai_service() -> AIAnalysisService:
    """获取AI分析服务实例"""
    ai_client = AIClient()
    return AIAnalysisService(ai_client)


def get_process_service() -> ProcessService:
    """获取进程管理服务实例"""
    if _process_service_instance is None:
        raise RuntimeError("ProcessService 未初始化")
    return _process_service_instance


def get_scheduler_service() -> SchedulerService:
    """获取调度服务实例"""
    if _scheduler_service_instance is None:
        raise RuntimeError("SchedulerService 未初始化")
    return _scheduler_service_instance


def get_task_generation_service() -> TaskGenerationService:
    """获取任务生成作业服务实例"""
    if _task_generation_service_instance is None:
        raise RuntimeError("TaskGenerationService 未初始化")
    return _task_generation_service_instance
