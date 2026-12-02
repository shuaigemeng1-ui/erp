"""租户开通任务状态管理、平台校验与租户启停辅助。"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.errors import AppError, ErrorCode
from app.core.permissions import PlatformRole
from app.db.base import utcnow
from app.modules.identity import repository as repo
from app.modules.identity.constants import (
    PROVISIONING_STEP_LABELS,
    PROVISIONING_STEPS,
    TENANT_DATABASE_READY,
    MembershipStatus,
    ProvisioningStatus,
    TenantStatus,
)
from app.modules.identity.models_center import (
    PlatformRole as PlatformRoleModel,
)
from app.modules.identity.models_center import (
    PlatformUserRole,
    ProvisioningJob,
    Tenant,
    TenantMembership,
    User,
)
from app.modules.identity.service import run_in_transaction
from app.shared.contracts.ops_read import is_tenant_scheduling_blocked

logger = logging.getLogger(__name__)

BACKEND_DIR = Path(__file__).resolve().parents[3]
_DB_IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z0-9_]{1,64}$")
_TENANT_CODE_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{1,39}$")
# 数据库 URL 中的账号密码（用于错误信息脱敏，避免把密码写入 provisioning_jobs）
_URL_CREDENTIALS_PATTERN = re.compile(r"([A-Za-z0-9+.\-]+://)([^:@/\s]+):([^@/\s]+)@")

# 默认套餐：平台管理员可用 PUT/PATCH 调整（定义已统一至 app.shared.quotas）
DEFAULT_FEATURE_CODES: tuple[str, ...] = ("order_sync", "stock_push", "channel_listing")

# Celery 任务名（与 app/modules/identity/tasks.py 保持一致，Lead 加入 worker include）
PROVISIONING_TASK_NAME = "app.modules.identity.tasks.provision_tenant_job"
PROVISIONING_RETRY_TASK_NAME = "app.modules.identity.tasks.retry_provision_job"
PROVISIONING_QUEUE = "default"


# --------------------------------------------------------------------------- 结果结构
@dataclass
class ProvisioningResult:
    """一次开通 / 重试的结果，供平台路由与 CLI 使用。"""

    tenant_id: int
    status: str
    steps: list[dict[str, Any]] = field(default_factory=list)
    failed_step: str = ""
    error_message: str = ""
    owner_invitation_token: str = ""
    finished: bool = False

    @property
    def succeeded(self) -> bool:
        return self.finished and not self.failed_step

    def as_dict(self) -> dict[str, Any]:
        return {
            "tenant_id": str(self.tenant_id),
            "status": self.status,
            "steps": self.steps,
            "failed_step": self.failed_step,
            "error_message": self.error_message,
            "owner_invitation_token": self.owner_invitation_token,
        }


@dataclass
class _ProvisionContext:
    """流水线内部上下文（每次执行重新构造，避免跨请求共享状态）。"""

    center: Session
    tenant: Tenant
    owner_email: str = ""
    operator_user_id: int | None = None
    result: ProvisioningResult | None = None
    state: dict[str, Any] = field(default_factory=dict)


# --------------------------------------------------------------------------- 平台角色与账号准备
def _ensure_platform_roles(center: Session) -> None:
    for code, name, description in (
        (PlatformRole.PLATFORM_ADMIN.value, "平台管理员", "平台全部管理权限"),
        (PlatformRole.PLATFORM_OPS.value, "平台运营", "平台运营只读与协助权限"),
    ):
        if repo.get_platform_role_by_code(center, code) is not None:
            continue
        center.add(PlatformRoleModel(code=code, name=name, description=description))
        center.flush()


def _ensure_platform_user_role(center: Session, user_id: int, role_id: int) -> None:
    existing = center.execute(
        text("SELECT id FROM platform_user_roles WHERE user_id = :user_id AND role_id = :role_id"),
        {"user_id": user_id, "role_id": role_id},
    ).first()
    if existing is None:
        center.add(PlatformUserRole(user_id=user_id, role_id=role_id, granted_by=None))
        center.flush()


def _ensure_user(center: Session, email: str) -> User:
    user = repo.get_user_by_email(center, email)
    if user is not None:
        return user
    user = User(
        email=email,
        password_hash=None,
        display_name=email.split("@")[0][:100],
        status="active",
        locale="zh-CN",
    )
    center.add(user)
    center.flush()
    return user


def _ensure_owner_membership(center: Session, tenant_id: int, user_id: int) -> TenantMembership:
    membership = repo.get_membership(center, tenant_id, user_id)
    if membership is not None:
        membership.is_owner = True
        if membership.status == MembershipStatus.DISABLED.value:
            membership.status = MembershipStatus.INVITED.value
        center.add(membership)
        center.flush()
        return membership
    membership = TenantMembership(
        tenant_id=tenant_id,
        user_id=user_id,
        member_no=repo.allocate_member_no(center, tenant_id),
        status=MembershipStatus.INVITED.value,
        is_owner=True,
    )
    center.add(membership)
    center.flush()
    return membership


# --------------------------------------------------------------------------- 任务状态与脱敏
def _ensure_job_rows(center: Session, tenant_id: int) -> None:
    existing = {job.step for job in repo.list_provisioning_jobs(center, tenant_id)}
    missing = [
        ProvisioningJob(
            tenant_id=tenant_id,
            step=step.value,
            status=ProvisioningStatus.PENDING.value,
            attempts=0,
        )
        for step in PROVISIONING_STEPS
        if step.value not in existing
    ]
    if missing:
        center.add_all(missing)
        center.flush()


def _get_or_create_job(center: Session, tenant_id: int, step: str) -> ProvisioningJob:
    job = (
        center.execute(
            select(ProvisioningJob)
            .where(ProvisioningJob.tenant_id == tenant_id, ProvisioningJob.step == step)
            .order_by(ProvisioningJob.id.desc())
            .limit(1)
        )
        .scalar_one_or_none()
    )
    if job is None:
        job = ProvisioningJob(
            tenant_id=tenant_id,
            step=step,
            status=ProvisioningStatus.PENDING.value,
            attempts=0,
        )
        center.add(job)
        center.flush()
    return job


def _mark_job_running(center: Session, job: ProvisioningJob) -> None:
    with run_in_transaction(center):
        job.status = ProvisioningStatus.RUNNING.value
        job.attempts = int(job.attempts or 0) + 1
        job.started_at = utcnow()
        job.finished_at = None
        job.error_message = None
        center.add(job)


def _mark_job_succeeded(center: Session, job: ProvisioningJob) -> None:
    with run_in_transaction(center):
        job.status = ProvisioningStatus.SUCCEEDED.value
        job.finished_at = utcnow()
        job.error_message = None
        center.add(job)


def _mark_job_failed(center: Session, job: ProvisioningJob, message: str) -> None:
    with run_in_transaction(center):
        job.status = ProvisioningStatus.FAILED.value
        job.finished_at = utcnow()
        job.error_message = (message or "")[:2000]
        center.add(job)


def _fail_tenant(center: Session, tenant_id: int) -> None:
    tenant = repo.get_tenant(center, tenant_id)
    if tenant is None:
        return
    with run_in_transaction(center):
        tenant.status = TenantStatus.PROVISION_FAILED.value
        center.add(tenant)


def _job_steps(center: Session, tenant_id: int) -> list[dict[str, Any]]:
    return [
        {
            "id": str(job.id),
            "step": job.step,
            "label": PROVISIONING_STEP_LABELS.get(job.step, job.step),
            "status": job.status,
            "attempts": job.attempts,
            "error_message": job.error_message,
            "started_at": _iso(job.started_at),
            "finished_at": _iso(job.finished_at),
        }
        for job in repo.list_provisioning_jobs(center, tenant_id)
    ]


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC).isoformat()


def _safe_error_message(exc: Exception) -> str:
    message = str(exc) or exc.__class__.__name__
    return _mask_url(message)[:2000]


def _mask_url(value: str) -> str:
    """日志 / 任务错误信息中隐藏数据库 URL 密码。"""
    if "://" not in value:
        return value
    return _URL_CREDENTIALS_PATTERN.sub(lambda match: f"{match.group(1)}{match.group(2)}:***@", value)


# --------------------------------------------------------------------------- 平台辅助
def ensure_instance_allows_center_write(center: Session, tenant_id: int, *, action: str) -> None:
    """批次2：已独立部署 / 迁移中的租户只能走迁移流程，不能用普通启用/开通恢复写入。

    ``deployment_mode=independent`` 或 ``migration_status in (migrating, migrated, rollback)``
    时抛 409 CONFLICT；避免旧中心把已迁出实例重新激活造成双写。
    """
    if is_tenant_scheduling_blocked(center, tenant_id):
        raise AppError(
            ErrorCode.CONFLICT,
            f"租户实例已独立部署或处于迁移状态，不能用普通「{action}」恢复写入，请通过迁移流程操作",
        )


def suspend_tenant(
    center: Session, *, tenant_id: int, reason: str, operator_user_id: int | None = None
) -> Tenant:
    """暂停租户：禁止租户业务访问与主动同步；已验签回调可暂存但不改库存。"""
    tenant = repo.get_tenant(center, tenant_id)
    if tenant is None:
        raise AppError(ErrorCode.TENANT_NOT_FOUND)
    if tenant.status == TenantStatus.SUSPENDED.value:
        return tenant
    if tenant.status not in {TenantStatus.ACTIVE.value, TenantStatus.PROVISION_FAILED.value}:
        raise AppError(ErrorCode.UNSUPPORTED_ACTION, "当前状态不能暂停")
    with run_in_transaction(center):
        tenant.status = TenantStatus.SUSPENDED.value
        tenant.suspended_at = utcnow()
        tenant.suspended_reason = (reason or "")[:255]
        center.add(tenant)
    logger.info("租户已暂停 tenant=%s operator=%s reason=%s", tenant_id, operator_user_id, reason)
    return tenant


def activate_tenant(
    center: Session, *, tenant_id: int, operator_user_id: int | None = None
) -> Tenant:
    """重新启用租户：先核对开通状态，再恢复可用。"""
    tenant = repo.get_tenant(center, tenant_id)
    if tenant is None:
        raise AppError(ErrorCode.TENANT_NOT_FOUND)
    if tenant.status == TenantStatus.ACTIVE.value:
        return tenant
    if tenant.status != TenantStatus.SUSPENDED.value:
        raise AppError(ErrorCode.UNSUPPORTED_ACTION, "只有已暂停的租户可以重新启用")
    # 批次2：已独立部署 / 迁移中的实例不能通过普通启用恢复写入
    ensure_instance_allows_center_write(center, tenant_id, action="启用租户")
    database = repo.get_tenant_database(center, tenant_id)
    if database is None or database.status != TENANT_DATABASE_READY:
        raise AppError(ErrorCode.TENANT_DATABASE_UNAVAILABLE, "租户数据库不可用，无法启用")
    with run_in_transaction(center):
        tenant.status = TenantStatus.ACTIVE.value
        tenant.suspended_at = None
        tenant.suspended_reason = None
        center.add(tenant)
    logger.info("租户已启用 tenant=%s operator=%s", tenant_id, operator_user_id)
    return tenant
