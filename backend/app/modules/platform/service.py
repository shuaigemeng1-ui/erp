"""平台管理服务：平台审计、套餐额度、渠道应用（复用 channels 模块实现）。

平台管理全部写 ``platform_audit_logs``（中心库），与业务写入同一事务。
渠道应用（Shopee Partner Key 等）的表与加密逻辑由 channels 模块负责，
本模块只做平台接口与审计，通过函数内延迟 import 调用，模块未就绪时抛 ``AppError``。
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.orm import Session

from app.core.context import get_request_id
from app.core.errors import AppError, ErrorCode
from app.db.session import tenant_session
from app.modules.identity.constants import PLATFORM_AUDIT_ACTIONS, PROVISIONING_STEP_LABELS
from app.modules.platform import repository as repo
from app.modules.platform.models_center import Plan, PlanFeature, PlatformAuditLog
from app.shared.formatting import iso_utc
from app.shared.platform_audit import record_platform_audit as _shared_record_platform_audit

logger = logging.getLogger(__name__)

VALID_ENVIRONMENTS = ("production", "test")


# --------------------------------------------------------------------------- 平台审计
def record_platform_audit(
    center: Session,
    *,
    actor_user_id: int | None,
    action: str,
    resource_type: str,
    resource_id: int | None = None,
    tenant_id: int | None = None,
    summary: str = "",
    payload: dict[str, Any] | None = None,
    request_id: str = "",
    ip: str = "",
) -> int:
    """写平台管理审计（不提交事务，由调用方提交）。"""
    return _shared_record_platform_audit(
        center,
        actor_user_id=actor_user_id,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        tenant_id=tenant_id,
        summary=(summary or PLATFORM_AUDIT_ACTIONS.get(action, action))[:255],
        payload=payload,
        request_id=request_id or _safe_request_id(),
        ip=ip or "",
    )


def _safe_request_id() -> str:
    try:
        return get_request_id()
    except Exception:  # noqa: BLE001 - 无请求上下文（CLI / Worker）时留空
        return ""


def platform_audit_payload(
    row: PlatformAuditLog, *, actor_name: str | None = None
) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "actor_user_id": str(row.actor_user_id) if row.actor_user_id else None,
        "actor_name": actor_name or "",
        "action": row.action,
        "action_label": PLATFORM_AUDIT_ACTIONS.get(row.action, ""),
        "resource_type": row.resource_type,
        "resource_id": str(row.resource_id) if row.resource_id else None,
        "tenant_id": str(row.tenant_id) if row.tenant_id else None,
        "summary": row.summary,
        "payload": row.payload,
        "ip": row.ip,
        "request_id": row.request_id,
        "created_at": iso_utc(row.created_at),
    }


def list_platform_audit_logs(
    center: Session,
    *,
    page: int,
    page_size: int,
    action: str = "",
    tenant_id: int | None = None,
) -> dict[str, Any]:
    rows, total = repo.list_platform_audit_logs(
        center,
        action=action,
        tenant_id=tenant_id,
        offset=(page - 1) * page_size,
        limit=page_size,
    )
    actor_ids = {int(row.actor_user_id) for row in rows if row.actor_user_id}
    actor_names = repo.get_user_display_names(center, actor_ids)
    return {
        "items": [
            platform_audit_payload(
                row, actor_name=actor_names.get(int(row.actor_user_id)) if row.actor_user_id else None
            )
            for row in rows
        ],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


# --------------------------------------------------------------------------- 租户管理编排
def list_tenants(
    center: Session, *, status: str | None, keyword: str, page: int, page_size: int
) -> tuple[list[dict[str, Any]], int]:
    from app.modules.identity import repository as identity_repo
    from app.modules.identity import service as identity_service

    tenants, total = identity_repo.list_tenants(
        center,
        status=status,
        keyword=keyword,
        offset=(page - 1) * page_size,
        limit=page_size,
    )
    return identity_service.tenant_list_payloads(center, tenants), total


def create_tenant(
    center: Session,
    *,
    code: str,
    name: str,
    owner_email: str,
    timezone: str,
    plan_id: int | None,
    operator_user_id: int,
) -> dict[str, Any]:
    from app.modules.identity import provisioning
    from app.modules.identity import repository as identity_repo
    from app.modules.identity import service as identity_service

    tenant, _jobs = provisioning.create_tenant(
        center,
        code=code,
        name=name,
        owner_email=owner_email,
        timezone=timezone,
        plan_id=plan_id,
        operator_user_id=operator_user_id,
    )
    tenant_id = int(tenant.id)
    record_platform_audit(
        center,
        actor_user_id=operator_user_id,
        action="tenant.create",
        resource_type="tenant",
        resource_id=tenant_id,
        tenant_id=tenant_id,
        summary=f"创建租户：{tenant.name}",
        payload={"code": tenant.code, "owner_email": owner_email},
    )
    center.commit()
    dispatch = provisioning.dispatch_provisioning(center, tenant_id, operator_user_id=operator_user_id)
    tenant = identity_repo.get_tenant(center, tenant_id)
    return {
        "task_id": dispatch["task_id"],
        "mode": dispatch["mode"],
        "provisioning_job_id": dispatch["provisioning_job_id"],
        "tenant": identity_service.tenant_detail_payload(center, tenant) if tenant is not None else None,
        "provisioning": dispatch["provisioning"],
    }


def issue_owner_invitation(
    center: Session, *, tenant_id: int, actor_user_id: int
) -> dict[str, Any]:
    from app.modules.identity import service as identity_service

    payload = identity_service.issue_owner_invitation(center, tenant_id, actor_user_id=actor_user_id)
    record_platform_audit(
        center,
        actor_user_id=actor_user_id,
        action="platform.tenant.owner_invitation",
        resource_type="invitation",
        resource_id=int(payload["invitation_id"]),
        tenant_id=tenant_id,
        summary=f"重新签发负责人邀请：{payload['email']}",
        payload={"email": payload["email"], "expires_at": payload["expires_at"]},
    )
    center.commit()
    return payload


def get_tenant_detail(center: Session, *, tenant_id: int) -> dict[str, Any]:
    from app.modules.identity import repository as identity_repo
    from app.modules.identity import service as identity_service

    tenant = identity_repo.get_tenant(center, tenant_id)
    if tenant is None:
        raise AppError(ErrorCode.TENANT_NOT_FOUND)
    data = identity_service.tenant_detail_payload(center, tenant)
    data["subscription"] = subscription_payload(center, tenant_id)
    return data


def retry_provision(
    center: Session, *, tenant_id: int, operator_user_id: int
) -> dict[str, Any]:
    from app.modules.identity import provisioning
    from app.modules.identity import repository as identity_repo
    from app.modules.identity import service as identity_service

    dispatch = provisioning.dispatch_provisioning(
        center, tenant_id, operator_user_id=operator_user_id, retry=True
    )
    record_platform_audit(
        center,
        actor_user_id=operator_user_id,
        action="tenant.retry_provision",
        resource_type="tenant",
        resource_id=tenant_id,
        tenant_id=tenant_id,
        summary="重试租户开通",
        payload={"mode": dispatch["mode"], "task_id": dispatch["task_id"]},
    )
    center.commit()
    tenant = identity_repo.get_tenant(center, tenant_id)
    return {
        "task_id": dispatch["task_id"],
        "mode": dispatch["mode"],
        "provisioning_job_id": dispatch["provisioning_job_id"],
        "tenant": identity_service.tenant_detail_payload(center, tenant) if tenant is not None else None,
        "provisioning": dispatch["provisioning"],
    }


def suspend_tenant(
    center: Session, *, tenant_id: int, reason: str, operator_user_id: int
) -> dict[str, Any]:
    from app.modules.identity import provisioning
    from app.modules.identity import service as identity_service

    tenant = provisioning.suspend_tenant(
        center, tenant_id=tenant_id, reason=reason, operator_user_id=operator_user_id
    )
    record_platform_audit(
        center,
        actor_user_id=operator_user_id,
        action="tenant.suspend",
        resource_type="tenant",
        resource_id=tenant_id,
        tenant_id=tenant_id,
        summary=f"暂停租户：{reason}",
        payload={"reason": reason},
    )
    center.commit()
    return identity_service.tenant_detail_payload(center, tenant)


def activate_tenant(
    center: Session, *, tenant_id: int, operator_user_id: int
) -> dict[str, Any]:
    from app.modules.identity import provisioning
    from app.modules.identity import service as identity_service

    tenant = provisioning.activate_tenant(
        center, tenant_id=tenant_id, operator_user_id=operator_user_id
    )
    record_platform_audit(
        center,
        actor_user_id=operator_user_id,
        action="tenant.activate",
        resource_type="tenant",
        resource_id=tenant_id,
        tenant_id=tenant_id,
        summary="重新启用租户",
    )
    center.commit()
    return identity_service.tenant_detail_payload(center, tenant)


def transfer_tenant_owner(
    center: Session,
    *,
    tenant_id: int,
    target_member_id: int,
    actor_user_id: int,
) -> dict[str, Any]:
    from app.modules.identity import service as identity_service

    route = identity_service.load_tenant_db_route(center, tenant_id)
    if route is None:
        raise AppError(ErrorCode.TENANT_DATABASE_UNAVAILABLE, "租户数据库不可用，无法转移")
    with tenant_session(route) as db:
        data = identity_service.transfer_owner(
            center,
            db,
            tenant_id=tenant_id,
            target_member_id=target_member_id,
            actor_user_id=actor_user_id,
            actor_is_platform_admin=True,
        )
    record_platform_audit(
        center,
        actor_user_id=actor_user_id,
        action="tenant.owner_transfer",
        resource_type="tenant",
        resource_id=tenant_id,
        tenant_id=tenant_id,
        summary=f"平台转移租户所有者给成员 {target_member_id}",
        payload=data,
    )
    center.commit()
    return data


def get_provisioning_job(center: Session, *, job_id: int) -> dict[str, Any]:
    from app.modules.identity import repository as identity_repo
    from app.modules.identity import service as identity_service

    job = identity_repo.get_provisioning_job(center, job_id)
    if job is None:
        raise AppError(ErrorCode.TASK_NOT_FOUND)
    return {
        "id": str(job.id),
        "tenant_id": str(job.tenant_id),
        "step": job.step,
        "label": PROVISIONING_STEP_LABELS.get(job.step, job.step),
        "status": job.status,
        "attempts": job.attempts,
        "error_message": job.error_message,
        "started_at": identity_service.iso_utc(job.started_at),
        "finished_at": identity_service.iso_utc(job.finished_at),
    }


# --------------------------------------------------------------------------- 套餐
def plan_payload(plan: Plan, features: list[PlanFeature] | None = None) -> dict[str, Any]:
    return {
        "id": str(plan.id),
        "code": plan.code,
        "name": plan.name,
        "status": plan.status,
        "description": plan.description,
        "is_default": bool(plan.is_default),
        "features": [
            {
                "feature_code": feature.feature_code,
                "limit_value": feature.limit_value,
            }
            for feature in (features or [])
        ],
        "created_at": iso_utc(plan.created_at),
        "updated_at": iso_utc(plan.updated_at),
    }


def list_plans(center: Session) -> list[dict[str, Any]]:
    plans = repo.list_plans(center)
    features_by_plan = repo.list_plan_features_for_plans(
        center, [int(plan.id) for plan in plans]
    )
    return [plan_payload(plan, features_by_plan.get(int(plan.id))) for plan in plans]


def get_plan(center: Session, plan_id: int) -> Plan | None:
    return repo.get_plan(center, plan_id)


def create_plan(
    center: Session,
    *,
    code: str,
    name: str,
    description: str = "",
    features: list[dict[str, Any]] | None = None,
    actor_user_id: int | None = None,
) -> dict[str, Any]:
    """创建套餐（不实现线上购买，仅平台管理员配置）。"""
    normalized_code = (code or "").strip().lower()
    if not normalized_code:
        raise AppError(ErrorCode.VALIDATION_ERROR, "套餐编码不能为空")
    if repo.get_plan_by_code(center, normalized_code) is not None:
        raise AppError(ErrorCode.CONFLICT, "套餐编码已存在")
    plan = Plan(
        code=normalized_code,
        name=(name or normalized_code)[:64],
        status="active",
        description=(description or "")[:255],
        is_default=False,
    )
    center.add(plan)
    center.flush()
    _replace_plan_features(center, int(plan.id), features or [])
    record_platform_audit(
        center,
        actor_user_id=actor_user_id,
        action="plan.create",
        resource_type="plan",
        resource_id=int(plan.id),
        summary=f"创建套餐：{plan.name}",
        payload={"code": plan.code},
    )
    center.commit()
    return plan_payload(plan, repo.list_plan_features(center, int(plan.id)))


def update_plan(
    center: Session,
    *,
    plan_id: int,
    name: str | None = None,
    description: str | None = None,
    status: str | None = None,
    features: list[dict[str, Any]] | None = None,
    actor_user_id: int | None = None,
) -> dict[str, Any]:
    """调整套餐：额度降低不删除已有数据，只影响后续新增。"""
    plan = repo.get_plan(center, plan_id)
    if plan is None:
        raise AppError(ErrorCode.NOT_FOUND, "套餐不存在")
    if status is not None and status not in {"active", "disabled"}:
        raise AppError(ErrorCode.VALIDATION_ERROR, "套餐状态只能是 active 或 disabled")
    if name is not None:
        if not name.strip():
            raise AppError(ErrorCode.VALIDATION_ERROR, "套餐名称不能为空")
        plan.name = name.strip()[:64]
    if description is not None:
        plan.description = description[:255]
    if status is not None:
        plan.status = status
    center.add(plan)
    if features is not None:
        _replace_plan_features(center, plan_id, features)
    record_platform_audit(
        center,
        actor_user_id=actor_user_id,
        action="plan.update",
        resource_type="plan",
        resource_id=plan_id,
        summary=f"调整套餐：{plan.name}",
        payload={"features": features},
    )
    center.commit()
    return plan_payload(plan, repo.list_plan_features(center, plan_id))


def _replace_plan_features(center: Session, plan_id: int, features: list[dict[str, Any]]) -> None:
    existing = {feature.feature_code: feature for feature in repo.list_plan_features(center, plan_id)}
    seen: set[str] = set()
    for item in features:
        feature_code = str(item.get("feature_code") or "").strip()
        if not feature_code:
            raise AppError(ErrorCode.VALIDATION_ERROR, "额度编码不能为空")
        if feature_code in seen:
            raise AppError(ErrorCode.VALIDATION_ERROR, f"额度编码重复：{feature_code}")
        seen.add(feature_code)
        limit_value = item.get("limit_value")
        if limit_value is not None and int(limit_value) < 0:
            raise AppError(ErrorCode.VALIDATION_ERROR, "额度不能为负数")
        row = existing.get(feature_code)
        if row is None:
            center.add(
                PlanFeature(
                    plan_id=plan_id,
                    feature_code=feature_code,
                    limit_value=int(limit_value) if limit_value is not None else None,
                )
            )
            continue
        row.limit_value = int(limit_value) if limit_value is not None else None
        center.add(row)
    for feature_code, row in existing.items():
        if feature_code not in seen:
            center.delete(row)
    center.flush()


# --------------------------------------------------------------------------- 订阅
def subscription_payload(center: Session, tenant_id: int) -> dict[str, Any] | None:
    row = repo.get_latest_subscription(center, tenant_id)
    if row is None:
        return None
    plan = repo.get_plan(center, int(row.plan_id))
    return {
        "id": str(row.id),
        "plan_id": str(row.plan_id),
        "plan_code": plan.code if plan else "",
        "plan_name": plan.name if plan else "",
        "status": row.status,
        "starts_at": iso_utc(row.starts_at),
        "ends_at": iso_utc(row.ends_at),
    }


# --------------------------------------------------------------------------- 渠道应用
def _channel_service():
    """延迟导入 channels 模块的渠道应用接口（模块未就绪时转 AppError）。"""
    try:
        from app.modules.channels import service as channel_service
    except Exception as exc:  # noqa: BLE001 - 模块未实现 / 导入失败
        logger.warning("channels.service 尚不可用: %s", exc)
        raise AppError(ErrorCode.SERVICE_UNAVAILABLE, "渠道模块尚未就绪") from exc
    for name in ("load_channel_app", "channel_app_public_view", "save_channel_app"):
        if not hasattr(channel_service, name):
            raise AppError(ErrorCode.SERVICE_UNAVAILABLE, "渠道应用接口尚未实现")
    return channel_service


def _normalize_environment(environment: str) -> str:
    value = (environment or "").strip().lower()
    if value not in VALID_ENVIRONMENTS:
        raise AppError(ErrorCode.VALIDATION_ERROR, "环境只能是 production 或 test")
    return value


def get_channel_app(center: Session, channel: str, environment: str) -> dict[str, Any]:
    """读取平台渠道应用配置（密钥不回显）。"""
    channel_service = _channel_service()
    config = channel_service.load_channel_app(center, (channel or "").strip(), _normalize_environment(environment))
    if config is None:
        raise AppError(ErrorCode.NOT_FOUND, "渠道应用未配置")
    return channel_service.channel_app_public_view(config)


def save_channel_app(
    center: Session,
    *,
    channel: str,
    environment: str,
    partner_id: int | None,
    partner_key: str | None,
    partner_secret: str | None,
    redirect_url: str | None,
    actor_user_id: int | None,
    app_id: str | None = None,
    region: str | None = None,
    app_key: str | None = None,
    app_secret: str | None = None,
) -> dict[str, Any]:
    """保存平台渠道应用凭据：内部使用 core.security 加密，密钥禁止回显。"""
    from app.modules.channels.constants import CHANNEL_TIKTOK

    channel_service = _channel_service()
    normalized_channel = (channel or "").strip().lower()
    normalized_environment = _normalize_environment(environment)
    if normalized_channel != CHANNEL_TIKTOK and partner_id is None:
        raise AppError(ErrorCode.VALIDATION_ERROR, "partner_id 不能为空")
    config = channel_service.save_channel_app(
        center,
        normalized_channel,
        normalized_environment,
        partner_id=partner_id,
        partner_key=partner_key,
        partner_secret=partner_secret,
        app_id=app_id,
        region=region,
        app_key=app_key,
        app_secret=app_secret,
        redirect_url=redirect_url,
        actor_id=actor_user_id,
    )
    record_platform_audit(
        center,
        actor_user_id=actor_user_id,
        action="channel_app.update",
        resource_type="channel_app",
        resource_id=None,
        summary=f"保存渠道应用：{normalized_channel}/{normalized_environment}",
        payload={
            "channel": normalized_channel,
            "environment": normalized_environment,
            "partner_id": partner_id,
            "app_id": config.app_id or None,
            "region": config.region or "ROW",
            "app_key": config.app_key or None,
            "redirect_url": redirect_url,
            "partner_key_changed": partner_key is not None,
            "partner_secret_changed": partner_secret is not None,
            "app_secret_changed": app_secret is not None,
        },
    )
    center.commit()
    return channel_service.channel_app_public_view(config)
