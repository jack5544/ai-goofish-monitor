"""Authenticated wallet reads and administrator funding."""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from src.api.dependencies import administrator_session, console_session
from src.services.admin_billing_service import admin_task_support, admin_user_support, audit_wallet_read, resolve_pending
from src.services.task_run_service import recover_expired_runs
from src.services.wallet_service import WalletError, WalletService
from src.services.web_session_service import WebSessionRecord

router = APIRouter(prefix="/api", tags=["wallet"])
Member = Annotated[WebSessionRecord, Depends(console_session)]
Admin = Annotated[WebSessionRecord, Depends(administrator_session)]


def get_wallet_service():
    return WalletService()


Service = Annotated[WalletService, Depends(get_wallet_service)]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0)]


class FundingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["recharge", "gift", "compensation", "correction"]
    amount: str | None = Field(default=None, max_length=12)
    receipt: str | None = Field(default=None, max_length=160)
    reason: str | None = Field(default=None, max_length=300)
    reversed_entry_id: str | None = Field(default=None, max_length=64)


def wallet_http_error(exc: WalletError):
    return HTTPException(exc.status, detail={"code": exc.code, "message": str(exc)})


@router.get("/wallet")
def own_wallet(session: Member, service: Service, limit: Limit = 50, offset: Offset = 0):
    if session.is_admin:
        return {"balance": "0.00", "available": "0.00", "held": "0.00", "pending": "0.00",
                "version": 0, "registration_gift": "not_applicable", "entries": []}
    try:
        recover_expired_runs()
        return service.snapshot(session.user_id, limit=limit, offset=offset)
    except WalletError as exc:
        raise wallet_http_error(exc) from exc


@router.get("/admin/users")
def users(admin: Admin, service: Service, limit: Limit = 50, offset: Offset = 0):
    return {"users": service.users(limit, offset)}


@router.get("/admin/users/{user_id}/wallet")
def user_wallet(user_id: str, admin: Admin, service: Service, limit: Limit = 50, offset: Offset = 0):
    try:
        recover_expired_runs()
        result = service.snapshot(user_id, admin=True, limit=limit, offset=offset)
        audit_wallet_read(admin.user_id, user_id)
        return result
    except WalletError as exc:
        raise wallet_http_error(exc) from exc


@router.post("/admin/users/{user_id}/funding/preview", status_code=201)
def funding_preview(user_id: str, payload: FundingRequest, admin: Admin, service: Service):
    try:
        return service.preview(user_id, admin.user_id, **payload.model_dump())
    except WalletError as exc:
        raise wallet_http_error(exc) from exc


@router.post("/admin/funding/{preview_id}/confirm")
def funding_confirm(preview_id: str, admin: Admin, service: Service):
    try:
        return service.confirm(preview_id, admin.user_id)
    except WalletError as exc:
        raise wallet_http_error(exc) from exc


class ReconciliationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    resolution: Literal["platform_absorbed", "confirmed_not_run"]
    evidence_ref: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.:-]+$")


@router.get("/admin/users/{user_id}/support")
def user_support(user_id: str, admin: Admin, limit: Limit = 50, offset: Offset = 0):
    try:
        return admin_user_support(user_id, admin.user_id, limit=limit, offset=offset)
    except WalletError as exc:
        raise wallet_http_error(exc) from exc


@router.get("/admin/users/{user_id}/support/tasks/{task_id}")
def task_support(
    user_id: str, task_id: int, admin: Admin, run_id: Annotated[str | None, Query(max_length=32)] = None,
    limit: Limit = 50, offset: Offset = 0,
):
    try:
        return admin_task_support(user_id, task_id, admin.user_id, run_id=run_id, limit=limit, offset=offset)
    except WalletError as exc:
        raise wallet_http_error(exc) from exc


@router.post("/admin/users/{user_id}/support/operations/{operation_id}/reconcile")
def reconcile(user_id: str, operation_id: str, payload: ReconciliationRequest, admin: Admin):
    try:
        return resolve_pending(user_id, operation_id, admin.user_id, payload.resolution, payload.evidence_ref)
    except WalletError as exc:
        raise wallet_http_error(exc) from exc
