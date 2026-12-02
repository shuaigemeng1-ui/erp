"""租户开通流水线编排与平台初始化门面。

流水线（见 plan.txt §2「租户生命周期」，顺序固定）：
``中心库登记租户 → 创建业务库与受限账号 → 执行 Alembic 迁移 → 初始化设置/角色/默认仓 → 绑定订阅 → 邀请负责人 → 标记 active``

``bootstrap_platform_admin`` 与 ``provision_tenant`` 供 ``app/cli.py`` 与平台路由调用；
具体步骤实现与任务状态辅助拆分在 :mod:`provisioning_steps` 与 :mod:`provisioning_jobs`。
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import AppError, ErrorCode
from app.core.permissions import PlatformRole
from app.core.security import hash_password, validate_password_strength
from app.db.session import provisioner_engine, tenant_session
from app.modules.identity import repository as repo
from app.modules.identity.constants import (
    PROVISIONING_STEPS,
    ProvisioningStatus,
    TenantStatus,
)
from app.modules.identity.models_center import ProvisioningJob, Tenant, User
from app.modules.identity.provisioning_jobs import (
    _DB_IDENTIFIER_PATTERN,
    _TENANT_CODE_PATTERN,
    _URL_CREDENTIALS_PATTERN,
    BACKEND_DIR,
    DEFAULT_FEATURE_CODES,
    PROVISIONING_QUEUE,
    PROVISIONING_RETRY_TASK_NAME,
    PROVISIONING_TASK_NAME,
    ProvisioningResult,
    _ensure_job_rows,
    _ensure_owner_membership,
    _ensure_platform_roles,
    _ensure_platform_user_role,
    _ensure_user,
    _fail_tenant,
    _get_or_create_job,
    _iso,
    _job_steps,
    _mark_job_failed,
    _mark_job_running,
    _mark_job_succeeded,
    _mask_url,
    _ProvisionContext,
    _safe_error_message,
    activate_tenant,
    ensure_instance_allows_center_write,
    suspend_tenant,
)
from app.modules.identity.provisioning_steps import (
    _STEP_HANDLERS,
    _create_database_and_user,
    _ensure_identifier,
    _migration_url,
    _read_schema_version,
    _step_activate,
    _step_create_database,
    _step_init_roles,
    _step_init_settings,
    _step_init_stock_place,
    _step_init_subscription,
    _step_invite_owner,
    _step_register,
    _step_run_migrations,
    _tenant_database_name,
    _tenant_database_username,
    _tenant_db_session,
    _utc_after_seconds,
)
from app.modules.identity.service import run_in_transaction, seed_predefined_roles
from app.shared.quotas import ensure_default_plan, get_active_plan, seed_default_plans

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- 平台初始化
def bootstrap_platform_admin(
    center: Session,
    *,
    email: str,
    password: str,
    display_name: str = "",
    locale: str = "zh-CN",
) -> User:
    """创建首个平台管理员（幂等，不开放公共注册）。

    已存在同邮箱账号时不重复创建、不覆盖既有密码，只补齐平台角色与默认套餐。
    """
    normalized = (email or "").strip().lower()
    if not normalized or "@" not in normalized:
        raise AppError(ErrorCode.VALIDATION_ERROR, "平台管理员邮箱格式不正确")
    validate_password_strength(password)
    with run_in_transaction(center):
        user = repo.get_user_by_email(center, normalized)
        if user is None:
            user = User(
                email=normalized,
                password_hash=hash_password(password),
                display_name=(display_name or "平台管理员")[:100],
                status="active",
                locale=locale or "zh-CN",
            )
            center.add(user)
            center.flush()
        _ensure_platform_roles(center)
        admin_role = repo.get_platform_role_by_code(center, PlatformRole.PLATFORM_ADMIN.value)
        if admin_role is None:
            raise AppError(ErrorCode.INTERNAL_ERROR, "平台角色初始化失败")
        _ensure_platform_user_role(center, int(user.id), int(admin_role.id))
        seed_default_plans(center)
        logger.info("平台管理员已就绪 user_id=%s", user.id)
        return user


# --------------------------------------------------------------------------- 中心库登记
def create_tenant(
    center: Session,
    *,
    code: str,
    name: str,
    owner_email: str,
    timezone: str = "Asia/Shanghai",
    plan_id: int | None = None,
    operator_user_id: int | None = None,
) -> tuple[Tenant, list[ProvisioningJob]]:
    """中心库登记租户并创建开通任务行（不执行开通步骤）。"""
    normalized_code = (code or "").strip().lower()
    if not _TENANT_CODE_PATTERN.match(normalized_code):
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "租户编码需为 2-40 位小写字母、数字、下划线或短横线，且以字母或数字开头",
        )
    normalized_email = (owner_email or "").strip().lower()
    if not normalized_email or "@" not in normalized_email:
        raise AppError(ErrorCode.VALIDATION_ERROR, "负责人邮箱格式不正确")
    if not (name or "").strip():
        raise AppError(ErrorCode.VALIDATION_ERROR, "租户名称不能为空")

    with run_in_transaction(center):
        if repo.get_tenant_by_code(center, normalized_code) is not None:
            raise AppError(ErrorCode.CONFLICT, "租户编码已存在")
        if plan_id is not None:
            plan = get_active_plan(center, int(plan_id))
            if plan is None:
                raise AppError(ErrorCode.VALIDATION_ERROR, "套餐不存在或已停用")
        else:
            plan = ensure_default_plan(center)
        owner = _ensure_user(center, normalized_email)
        tenant = Tenant(
            code=normalized_code,
            name=name.strip()[:128],
            status=TenantStatus.PROVISIONING.value,
            timezone=timezone or "Asia/Shanghai",
            plan_id=int(plan.id) if plan is not None else None,
            owner_user_id=int(owner.id),
            suspended_at=None,
            suspended_reason=None,
        )
        center.add(tenant)
        center.flush()
        membership = _ensure_owner_membership(center, int(tenant.id), int(owner.id))
        jobs = [
            ProvisioningJob(
                tenant_id=int(tenant.id),
                step=step.value,
                status=ProvisioningStatus.PENDING.value,
                attempts=0,
            )
            for step in PROVISIONING_STEPS
        ]
        center.add_all(jobs)
        center.flush()
        logger.info(
            "租户已登记 tenant_id=%s code=%s owner_membership=%s operator=%s",
            tenant.id,
            tenant.code,
            membership.id,
            operator_user_id,
        )
        return tenant, jobs


# --------------------------------------------------------------------------- 流水线执行
def provision_tenant(
    center: Session, tenant_id: int, *, operator_user_id: int | None = None
) -> ProvisioningResult:
    """执行（或重试）开通流水线；已成功的步骤跳过，失败即停止且不激活租户。"""
    tenant = repo.get_tenant(center, tenant_id)
    if tenant is None:
        raise AppError(ErrorCode.TENANT_NOT_FOUND)
    if tenant.status == TenantStatus.SUSPENDED.value:
        raise AppError(ErrorCode.UNSUPPORTED_ACTION, "租户已暂停，不能重试开通")
    if tenant.status == TenantStatus.ACTIVE.value:
        raise AppError(ErrorCode.UNSUPPORTED_ACTION, "租户已开通，无需重复执行")
    # 批次2：已独立部署 / 迁移中的实例不再由旧中心重新开通
    ensure_instance_allows_center_write(center, tenant_id, action="重新开通")

    owner_email = ""
    if tenant.owner_user_id:
        owner = repo.get_user(center, int(tenant.owner_user_id))
        owner_email = owner.email if owner else ""

    result = ProvisioningResult(tenant_id=int(tenant.id), status=tenant.status)
    context = _ProvisionContext(
        center=center,
        tenant=tenant,
        owner_email=owner_email,
        operator_user_id=operator_user_id,
        result=result,
    )

    with run_in_transaction(center):
        tenant.status = TenantStatus.PROVISIONING.value
        center.add(tenant)
        _ensure_job_rows(center, tenant_id)

    for step in PROVISIONING_STEPS:
        job = _get_or_create_job(center, tenant_id, step.value)
        result.steps = _job_steps(center, tenant_id)
        if job.status == ProvisioningStatus.SUCCEEDED.value:
            continue
        handler = _STEP_HANDLERS[step]
        _mark_job_running(center, job)
        result.steps = _job_steps(center, tenant_id)
        try:
            handler(context)
        except AppError as exc:
            _mark_job_failed(center, job, exc.message)
            _fail_tenant(center, tenant_id)
            result.failed_step = step.value
            result.error_message = exc.message
            result.status = TenantStatus.PROVISION_FAILED.value
            result.steps = _job_steps(center, tenant_id)
            logger.warning("租户开通失败 tenant=%s step=%s: %s", tenant_id, step.value, exc.message)
            return result
        except Exception as exc:  # noqa: BLE001 - 未预期异常同样记录到任务并置失败
            message = _safe_error_message(exc)
            _mark_job_failed(center, job, message)
            _fail_tenant(center, tenant_id)
            result.failed_step = step.value
            result.error_message = message
            result.status = TenantStatus.PROVISION_FAILED.value
            result.steps = _job_steps(center, tenant_id)
            logger.exception("租户开通异常 tenant=%s step=%s", tenant_id, step.value)
            return result
        _mark_job_succeeded(center, job)
        result.status = ProvisioningStatus.SUCCEEDED.value

    center.refresh(tenant)
    if tenant.status != TenantStatus.ACTIVE.value:
        # 全部步骤均成功但租户仍未激活（例如上次中断在激活之后）：补一次激活
        jobs_done = all(
            job.status == ProvisioningStatus.SUCCEEDED.value
            for job in repo.list_provisioning_jobs(center, tenant_id)
        )
        if jobs_done:
            _step_activate(context)
            center.refresh(tenant)
    result.status = tenant.status
    result.finished = True
    result.steps = _job_steps(center, tenant_id)
    return result


def retry_provisioning(
    center: Session, tenant_id: int, *, operator_user_id: int | None = None
) -> ProvisioningResult:
    """重试开通：失败步骤重置为 pending 后重新执行（已成功步骤保持跳过）。"""
    tenant = repo.get_tenant(center, tenant_id)
    if tenant is None:
        raise AppError(ErrorCode.TENANT_NOT_FOUND)
    if tenant.status not in {TenantStatus.PROVISION_FAILED.value, TenantStatus.PROVISIONING.value}:
        raise AppError(ErrorCode.UNSUPPORTED_ACTION, "只有开通中或开通失败的租户可以重试")
    with run_in_transaction(center):
        for job in repo.list_provisioning_jobs(center, tenant_id):
            if job.status == ProvisioningStatus.FAILED.value:
                job.status = ProvisioningStatus.PENDING.value
                job.error_message = None
                job.started_at = None
                job.finished_at = None
                center.add(job)
    return provision_tenant(center, tenant_id, operator_user_id=operator_user_id)


def run_provisioning(
    center: Session, tenant_id: int, *, operator_user_id: int | None = None
) -> dict[str, Any]:
    """同步执行开通流水线并返回结果字典（CLI / 降级路径使用）。"""
    result = provision_tenant(center, tenant_id, operator_user_id=operator_user_id)
    return result.as_dict()


# --------------------------------------------------------------------------- 异步投递
def dispatch_provisioning(
    center: Session,
    tenant_id: int,
    *,
    operator_user_id: int | None = None,
    retry: bool = False,
) -> dict[str, Any]:
    """投递开通 / 重试任务到 Celery，HTTP 请求不等待流水线执行。"""
    jobs = repo.list_provisioning_jobs(center, tenant_id)
    job_id = str(jobs[0].id) if jobs else str(tenant_id)
    if settings.celery_task_always_eager:
        logger.warning("Celery 处于 eager 模式，开通任务同步执行 tenant=%s", tenant_id)
        return _run_sync_provisioning(
            center, tenant_id, operator_user_id, retry=retry, mode="sync-eager", job_id=job_id
        )
    try:
        task = _identity_task(retry=retry)
        async_result = task.apply_async(
            args=[int(tenant_id)],
            kwargs={"operator_user_id": operator_user_id},
            queue=PROVISIONING_QUEUE,
            retry=False,
        )
    except Exception as exc:  # noqa: BLE001 - broker 不可用时降级同步执行
        logger.warning("Celery 投递开通任务失败，降级同步执行 tenant=%s: %s", tenant_id, exc)
        return _run_sync_provisioning(
            center, tenant_id, operator_user_id, retry=retry, mode="sync-degraded", job_id=job_id
        )
    logger.info(
        "已投递租户开通任务 tenant=%s task=%s mode=%s",
        tenant_id,
        async_result.id,
        "retry" if retry else "provision",
    )
    return {
        "mode": "async",
        "task_id": str(async_result.id),
        "provisioning_job_id": job_id,
        "provisioning": None,
    }


def _identity_task(*, retry: bool):
    """延迟导入 Celery 任务，避免无 broker 环境 / 未加入 include 时导入失败。"""
    from app.modules.identity import tasks as identity_tasks

    return identity_tasks.retry_provision_job if retry else identity_tasks.provision_tenant_job


def _run_sync_provisioning(
    center: Session,
    tenant_id: int,
    operator_user_id: int | None,
    *,
    retry: bool,
    mode: str,
    job_id: str,
) -> dict[str, Any]:
    if retry:
        result = retry_provisioning(center, tenant_id, operator_user_id=operator_user_id)
    else:
        result = provision_tenant(center, tenant_id, operator_user_id=operator_user_id)
    return {
        "mode": mode,
        "task_id": job_id,
        "provisioning_job_id": job_id,
        "provisioning": result.as_dict(),
    }


__all__ = [
    "BACKEND_DIR",
    "DEFAULT_FEATURE_CODES",
    "PROVISIONING_QUEUE",
    "PROVISIONING_RETRY_TASK_NAME",
    "PROVISIONING_TASK_NAME",
    "ProvisioningResult",
    "_DB_IDENTIFIER_PATTERN",
    "_ProvisionContext",
    "_STEP_HANDLERS",
    "_TENANT_CODE_PATTERN",
    "_URL_CREDENTIALS_PATTERN",
    "_create_database_and_user",
    "_ensure_identifier",
    "_ensure_job_rows",
    "_ensure_owner_membership",
    "_ensure_platform_roles",
    "_ensure_platform_user_role",
    "_ensure_user",
    "_fail_tenant",
    "_get_or_create_job",
    "_identity_task",
    "_iso",
    "_job_steps",
    "_mark_job_failed",
    "_mark_job_running",
    "_mark_job_succeeded",
    "_mask_url",
    "_migration_url",
    "_read_schema_version",
    "_run_sync_provisioning",
    "_safe_error_message",
    "_step_activate",
    "_step_create_database",
    "_step_init_roles",
    "_step_init_settings",
    "_step_init_stock_place",
    "_step_init_subscription",
    "_step_invite_owner",
    "_step_register",
    "_step_run_migrations",
    "_tenant_database_name",
    "_tenant_database_username",
    "_tenant_db_session",
    "_utc_after_seconds",
    "activate_tenant",
    "bootstrap_platform_admin",
    "create_tenant",
    "dispatch_provisioning",
    "ensure_instance_allows_center_write",
    "provision_tenant",
    "provisioner_engine",
    "retry_provisioning",
    "run_provisioning",
    "seed_predefined_roles",
    "suspend_tenant",
    "tenant_session",
]
