"""平台管理路由（中心库，仅平台管理员）。

* ``GET  /platform/tenants``：租户分页列表
* ``POST /platform/tenants``：创建租户并执行开通流水线（``202`` + 任务ID）
* ``GET  /platform/tenants/{id}``：租户详情（含开通步骤与数据库状态）
* ``POST /platform/tenants/{id}/retry-provision``：失败开通重试（``202``）
* ``POST /platform/tenants/{id}/suspend``：暂停租户（禁止租户业务访问与主动同步）
* ``POST /platform/tenants/{id}/activate``：重新启用（先核对平台状态）
* ``GET  /platform/provisioning-jobs/{id}``：开通任务状态与失败原因
* ``GET/POST /platform/plans``、``PATCH /platform/plans/{id}``：套餐与额度
* ``GET/PUT /platform/channel-apps/{channel}/{environment}``：平台渠道应用（密钥不回显）
* ``GET  /platform/audit-logs``：平台管理审计

首版开通流水线在请求内同步执行（无需额外 Worker 即可完成开通）；
``202`` 响应仍返回任务标识与开通步骤，前端可轮询租户详情查看进度。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Path, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from app.api.deps import CenterDb, PlatformAdmin, PlatformViewer
from app.core.errors import AppError, ErrorCode
from app.core.http import ApiEnvelope, IdStr, PagedEnvelope, PageParams, accepted, paged, success
from app.modules.identity.schemas import OwnerTransferRequest
from app.modules.platform import service as platform_service
from app.modules.platform.schemas import (
    ChannelAppPutRequest,
    PlanCreateRequest,
    PlanUpdateRequest,
    SuspendTenantRequest,
    TenantCreateRequest,
)

router = APIRouter(prefix="/platform", tags=["platform"])


class PlatformTenantOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: IdStr
    code: str = ""
    name: str = ""
    status: str = ""


class PlatformTenantCreateOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    task_id: IdStr
    provisioning_job_id: IdStr


class OwnerInvitationOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    invitation_id: IdStr | None = None
    email: str = ""


class ProvisioningJobOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: IdStr | None = None
    tenant_id: IdStr | None = None


class PlanOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: IdStr
    code: str = ""
    name: str = ""


class ChannelAppOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    channel: str = ""
    environment: str = ""


class PlatformAuditOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: IdStr
    tenant_id: IdStr | None = None
    actor_user_id: IdStr | None = None


@router.get("/tenants", summary="租户列表", response_model=PagedEnvelope[PlatformTenantOut])
def list_tenants(
    center: CenterDb,
    _: PlatformAdmin,
    pagination: PageParams = Depends(),
    status: str | None = Query(default=None, description="租户状态过滤"),
    q: str = Query(default="", max_length=100, description="按编码或名称搜索"),
) -> dict:
    items, total = platform_service.list_tenants(
        center,
        status=status,
        keyword=q,
        page=pagination.page,
        page_size=pagination.page_size,
    )
    return paged(items, total, pagination.page, pagination.page_size)


@router.post("/tenants", summary="创建租户并投递开通任务", status_code=202, response_model=ApiEnvelope[PlatformTenantCreateOut])
def create_tenant(payload: TenantCreateRequest, center: CenterDb, admin: PlatformAdmin) -> JSONResponse:
    """中心库登记租户 + 创建开通任务行，投递 Celery 后立即返回 ``202``。

    响应中的 ``task_id``：异步模式为 Celery 任务 ID，降级同步模式为 ``provisioning_jobs.id``；
    ``provisioning_job_id`` 始终是首个开通步骤行，可用于 ``GET /platform/provisioning-jobs/{id}`` 轮询。
    """
    data = platform_service.create_tenant(
        center,
        code=payload.code,
        name=payload.name,
        owner_email=payload.owner_email,
        timezone=payload.timezone,
        plan_id=payload.plan_id,
        operator_user_id=admin.user_id,
    )
    return accepted(data)


@router.post("/tenants/{tenant_id}/owner-invitation", summary="重新签发租户负责人邀请", response_model=ApiEnvelope[OwnerInvitationOut])
def issue_owner_invitation(center: CenterDb, admin: PlatformAdmin, tenant_id: int = Path(ge=1)) -> dict:
    """轮换负责人邀请令牌并返回明文一次（无邮件通道时由平台管理员交付激活链接）。

    旧 pending 邀请立即失效；库中只保存 SHA-256 摘要，租户详情只返回摘要信息。
    """
    return success(
        platform_service.issue_owner_invitation(
            center, tenant_id=tenant_id, actor_user_id=admin.user_id
        )
    )


@router.get("/tenants/{tenant_id}", summary="租户详情", response_model=ApiEnvelope[PlatformTenantOut])
def get_tenant(
    center: CenterDb,
    _: PlatformAdmin,
    tenant_id: int = Path(ge=1),
) -> dict:
    return success(platform_service.get_tenant_detail(center, tenant_id=tenant_id))


@router.post("/tenants/{tenant_id}/retry-provision", summary="重试开通（投递任务）", status_code=202, response_model=ApiEnvelope[PlatformTenantCreateOut])
def retry_provision(center: CenterDb, admin: PlatformAdmin, tenant_id: int = Path(ge=1)) -> JSONResponse:
    """重试开通失败 / 中断的租户；投递 Celery 后立即返回 ``202``。"""
    return accepted(
        platform_service.retry_provision(
            center, tenant_id=tenant_id, operator_user_id=admin.user_id
        )
    )


@router.post("/tenants/{tenant_id}/suspend", summary="暂停租户", response_model=ApiEnvelope[PlatformTenantOut])
def suspend_tenant(
    payload: SuspendTenantRequest,
    center: CenterDb,
    admin: PlatformAdmin,
    tenant_id: int = Path(ge=1),
) -> dict:
    return success(
        platform_service.suspend_tenant(
            center,
            tenant_id=tenant_id,
            reason=payload.reason,
            operator_user_id=admin.user_id,
        )
    )


@router.post("/tenants/{tenant_id}/activate", summary="重新启用租户", response_model=ApiEnvelope[PlatformTenantOut])
def activate_tenant(center: CenterDb, admin: PlatformAdmin, tenant_id: int = Path(ge=1)) -> dict:
    return success(
        platform_service.activate_tenant(
            center, tenant_id=tenant_id, operator_user_id=admin.user_id
        )
    )


@router.post("/tenants/{tenant_id}/owner-transfer", summary="平台转移租户所有者", response_model=ApiEnvelope[dict[str, object]])
def transfer_tenant_owner(
    payload: OwnerTransferRequest,
    center: CenterDb,
    admin: PlatformAdmin,
    tenant_id: int = Path(ge=1),
) -> dict:
    """平台管理员强制转移所有者（租户负责人离职 / 失联时的兜底）。"""
    return success(
        platform_service.transfer_tenant_owner(
            center,
            tenant_id=tenant_id,
            target_member_id=payload.target_member_id,
            actor_user_id=admin.user_id,
        )
    )


@router.get("/provisioning-jobs/{job_id}", summary="开通任务状态", response_model=ApiEnvelope[ProvisioningJobOut])
def get_provisioning_job(center: CenterDb, _: PlatformAdmin, job_id: int = Path(ge=1)) -> dict:
    return success(platform_service.get_provisioning_job(center, job_id=job_id))


# --------------------------------------------------------------------------- 套餐
@router.get("/plans", summary="套餐列表", response_model=ApiEnvelope[list[PlanOut]])
def list_plans(center: CenterDb, _: PlatformAdmin) -> dict:
    return success(platform_service.list_plans(center))


@router.post("/plans", summary="创建套餐", response_model=ApiEnvelope[PlanOut])
def create_plan(payload: PlanCreateRequest, center: CenterDb, admin: PlatformAdmin) -> dict:
    data = platform_service.create_plan(
        center,
        code=payload.code,
        name=payload.name,
        description=payload.description,
        features=[feature.model_dump() for feature in payload.features],
        actor_user_id=admin.user_id,
    )
    return success(data)


@router.patch("/plans/{plan_id}", summary="调整套餐", response_model=ApiEnvelope[PlanOut])
def update_plan(
    payload: PlanUpdateRequest,
    center: CenterDb,
    admin: PlatformAdmin,
    plan_id: int = Path(ge=1),
) -> dict:
    data = platform_service.update_plan(
        center,
        plan_id=plan_id,
        name=payload.name,
        description=payload.description,
        status=payload.status,
        features=[feature.model_dump() for feature in payload.features] if payload.features is not None else None,
        actor_user_id=admin.user_id,
    )
    return success(data)


# --------------------------------------------------------------------------- 渠道应用
@router.get("/channel-apps/{channel}/{environment}", summary="读取平台渠道应用", response_model=ApiEnvelope[ChannelAppOut])
def get_channel_app(
    center: CenterDb,
    _: PlatformAdmin,
    channel: str = Path(min_length=1, max_length=32),
    environment: str = Path(min_length=1, max_length=16),
) -> dict:
    return success(platform_service.get_channel_app(center, channel, environment))


@router.put("/channel-apps/{channel}/{environment}", summary="保存平台渠道应用", response_model=ApiEnvelope[ChannelAppOut])
def put_channel_app(
    payload: ChannelAppPutRequest,
    center: CenterDb,
    admin: PlatformAdmin,
    channel: str = Path(min_length=1, max_length=32),
    environment: str = Path(min_length=1, max_length=16),
) -> dict:
    data = platform_service.save_channel_app(
        center,
        channel=channel,
        environment=environment,
        partner_id=payload.partner_id,
        partner_key=payload.partner_key,
        partner_secret=payload.partner_secret,
        app_id=payload.app_id,
        region=payload.region,
        app_key=payload.app_key,
        app_secret=payload.app_secret,
        redirect_url=payload.redirect_url,
        actor_user_id=admin.user_id,
    )
    return success(data)


# --------------------------------------------------------------------------- 平台审计
@router.get("/audit-logs", summary="平台管理审计", response_model=PagedEnvelope[PlatformAuditOut])
def list_platform_audit_logs(
    center: CenterDb,
    _: PlatformViewer,
    pagination: PageParams = Depends(),
    action: str = Query(default="", max_length=128),
    tenant_id: str | None = Query(default=None, description="按租户筛选"),
) -> dict:
    tenant_id_value: int | None = None
    if tenant_id:
        try:
            tenant_id_value = int(tenant_id)
        except ValueError as exc:
            raise AppError(ErrorCode.VALIDATION_ERROR, "租户 ID 格式不正确") from exc
    data = platform_service.list_platform_audit_logs(
        center,
        page=pagination.page,
        page_size=pagination.page_size,
        action=action,
        tenant_id=tenant_id_value,
    )
    return paged(data["items"], data["total"], data["page"], data["page_size"])


__all__ = ["router"]
