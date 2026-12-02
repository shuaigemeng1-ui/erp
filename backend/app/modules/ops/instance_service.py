"""租户实例、部署模式边界与维护窗口领域服务。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.core.errors import AppError, ConflictError, ErrorCode
from app.db.base import utcnow
from app.modules.ops import repository as ops_repo
from app.modules.ops.models_center import MaintenanceWindow, TenantInstance
from app.modules.ops.schemas import (
    UPGRADE_STATUSES,
    InstanceCreate,
    InstanceUpdate,
)

# 实例部署模式与迁移状态（批次2：实例隔离与租户模式边界）
INSTANCE_DEPLOYMENT_MODES = ("shared", "independent")
INSTANCE_MIGRATION_STATUSES = ("registered", "migrating", "migrated", "rollback")
# 已独立部署 / 迁移中 / 已迁出 / 回滚中：不再参与旧中心调度，也不能普通启用恢复写入
BLOCKED_DEPLOYMENT_MODES = frozenset({"independent"})
BLOCKED_MIGRATION_STATUSES = frozenset({"migrating", "migrated", "rollback"})
MIGRATION_WRITE_BLOCKED_MESSAGE = (
    "该租户实例已独立部署或处于迁移状态，请通过迁移流程操作，不能用普通启用恢复写入"
)


def _now() -> datetime:
    return utcnow()


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.replace(tzinfo=None).isoformat() + "Z"


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _upgrade_status(value: str | None, default: str = "unknown") -> str:
    normalized = (value or "").strip()
    return normalized if normalized in UPGRADE_STATUSES else default


def _aware_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(UTC).replace(tzinfo=None)
    return value


def normalize_deployment_mode(value: str | None) -> str:
    normalized = (value or "").strip().lower()
    return normalized if normalized in INSTANCE_DEPLOYMENT_MODES else "shared"


def normalize_migration_status(value: str | None) -> str:
    normalized = (value or "").strip().lower()
    return normalized if normalized in INSTANCE_MIGRATION_STATUSES else "registered"


def instance_write_blocked(instance: TenantInstance | None) -> bool:
    """实例是否禁止普通写入：独立部署 / 迁移中 / 已迁出 / 回滚中。"""
    if instance is None:
        return False
    mode = normalize_deployment_mode(instance.deployment_mode)
    migration = normalize_migration_status(instance.migration_status)
    return mode in BLOCKED_DEPLOYMENT_MODES or migration in BLOCKED_MIGRATION_STATUSES


def get_instance_by_tenant(center, tenant_id: int) -> TenantInstance | None:
    return ops_repo.get_instance_by_tenant(center, tenant_id)


def tenant_scheduling_blocked(center, tenant_id: int) -> bool:
    """租户是否应停止旧中心调度（迁移中 / 已迁出 / 独立部署）。"""
    return instance_write_blocked(get_instance_by_tenant(center, tenant_id))


def ensure_tenant_writable(center, tenant_id: int) -> None:
    """租户处于迁移流程时拒绝普通启用 / 重新开通，只允许迁移流程操作。"""
    if tenant_scheduling_blocked(center, tenant_id):
        raise ConflictError(MIGRATION_WRITE_BLOCKED_MESSAGE)


def instance_payload(center, instance: TenantInstance, tenant_name: str = "") -> dict[str, Any]:
    from app.modules.ops.node_service import node_payload

    nodes = ops_repo.list_nodes_by_instance(center, instance.id)
    node_payloads = [
        node_payload(node, metric=ops_repo.get_latest_metric(center, node.id)) for node in nodes
    ]
    online = sum(1 for node in node_payloads if node["status"] == "online")
    open_alerts = ops_repo.count_open_alerts_for_instance(center, instance.id)
    primary_node = next((node for node in nodes if node.app_version), nodes[0] if nodes else None)
    app_version = instance.app_version or (primary_node.app_version if primary_node else "")
    actual_version = instance.actual_version or app_version
    agent_version = instance.agent_version or (primary_node.agent_version if primary_node else "")
    executor_version = instance.executor_version or (
        primary_node.executor_version if primary_node else ""
    )
    db_version = instance.db_version or (primary_node.db_version if primary_node else "")
    return {
        "id": str(instance.id),
        "tenant_id": str(instance.tenant_id),
        "tenant_name": tenant_name,
        "name": instance.name,
        "domain": instance.domain,
        "environment": instance.environment,
        "status": instance.status,
        "deployment_mode": normalize_deployment_mode(instance.deployment_mode),
        "migration_status": normalize_migration_status(instance.migration_status),
        "write_blocked": instance_write_blocked(instance),
        "app_version": app_version,
        "actual_version": actual_version,
        "target_version": instance.target_version or "",
        "agent_version": agent_version,
        "executor_version": executor_version,
        "db_version": db_version,
        "upgrade_status": _upgrade_status(instance.upgrade_status),
        "notes": instance.notes,
        "created_at": _iso(instance.created_at),
        "node_count": len(nodes),
        "online_node_count": online,
        "open_alert_count": open_alerts,
        "nodes": node_payloads,
    }


def list_instances(
    center,
    *,
    page: int,
    page_size: int,
    q: str = "",
    status: str = "",
    deployment_mode: str = "",
    migration_status: str = "",
) -> dict[str, Any]:
    rows, total = ops_repo.list_instances_page(
        center,
        page=page,
        page_size=page_size,
        q=q,
        status=status,
        deployment_mode=normalize_deployment_mode(deployment_mode) if deployment_mode else "",
        migration_status=normalize_migration_status(migration_status) if migration_status else "",
    )
    return {
        "items": [
            instance_payload(center, instance, tenant_name or "") for instance, tenant_name in rows
        ],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


def get_instance(center, instance_id: int) -> TenantInstance:
    row = ops_repo.get_instance(center, int(instance_id))
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, "实例不存在")
    return row


def create_instance(center, payload: InstanceCreate, *, actor_user_id: int) -> dict[str, Any]:
    from app.shared.platform_audit import record_platform_audit

    tenant = ops_repo.get_tenant(center, int(payload.tenant_id))
    if tenant is None:
        raise AppError(ErrorCode.NOT_FOUND, "租户不存在")
    if ops_repo.get_instance_by_tenant(center, int(payload.tenant_id)) is not None:
        raise ConflictError("该租户已登记实例，一期每个租户只允许一个生产实例")
    if ops_repo.get_instance_by_domain(center, payload.domain) is not None:
        raise ConflictError("该域名已绑定其他实例")
    now = _now()
    row = TenantInstance(
        tenant_id=int(payload.tenant_id),
        name=payload.name,
        domain=payload.domain,
        environment=payload.environment,
        status="pending",
        notes=payload.notes,
        created_at=now,
        updated_at=now,
    )
    center.add(row)
    center.flush()
    record_platform_audit(
        center,
        actor_user_id=actor_user_id,
        action="instance.create",
        resource_type="tenant_instance",
        resource_id=row.id,
        tenant_id=row.tenant_id,
        summary=f"登记租户实例：{row.name}（{row.domain}）",
        payload={"domain": row.domain, "tenant_id": row.tenant_id},
    )
    center.commit()
    return instance_payload(center, row, tenant.name if tenant else "")


def update_instance(
    center, instance_id: int, payload: InstanceUpdate, *, actor_user_id: int
) -> dict[str, Any]:
    from app.shared.platform_audit import record_platform_audit

    row = get_instance(center, instance_id)
    changes: list[str] = []
    if payload.domain and payload.domain != row.domain:
        if ops_repo.get_instance_by_domain(center, payload.domain, exclude_id=row.id) is not None:
            raise ConflictError("该域名已绑定其他实例")
        row.domain = payload.domain
        changes.append("domain")
    if payload.name is not None and payload.name != row.name:
        row.name = payload.name
        changes.append("name")
    if payload.deployment_mode is not None and payload.deployment_mode != normalize_deployment_mode(
        row.deployment_mode
    ):
        row.deployment_mode = payload.deployment_mode
        changes.append("deployment_mode")
    if (
        payload.migration_status is not None
        and payload.migration_status != normalize_migration_status(row.migration_status)
    ):
        row.migration_status = payload.migration_status
        changes.append("migration_status")
    if payload.status is not None and payload.status != row.status:
        if payload.status == "active" and instance_write_blocked(row):
            raise ConflictError(MIGRATION_WRITE_BLOCKED_MESSAGE)
        row.status = payload.status
        changes.append("status")
    if payload.app_version is not None and payload.app_version != row.app_version:
        row.app_version = payload.app_version
        changes.append("app_version")
    if payload.notes is not None and payload.notes != row.notes:
        row.notes = payload.notes
        changes.append("notes")
    if changes:
        row.updated_at = _now()
        record_platform_audit(
            center,
            actor_user_id=actor_user_id,
            action="instance.update",
            resource_type="tenant_instance",
            resource_id=row.id,
            tenant_id=row.tenant_id,
            summary=f"更新租户实例：{row.name}",
            payload={
                "fields": changes,
                "deployment_mode": normalize_deployment_mode(row.deployment_mode),
                "migration_status": normalize_migration_status(row.migration_status),
            },
        )
    center.commit()
    return instance_payload(center, row)


def list_maintenance_windows(center, instance_id: int) -> list[dict[str, Any]]:
    get_instance(center, instance_id)
    rows = ops_repo.list_maintenance_windows(center, instance_id)
    return [
        {
            "id": str(row.id),
            "instance_id": str(row.instance_id),
            "starts_at": _iso(row.starts_at),
            "ends_at": _iso(row.ends_at),
            "reason": row.reason,
        }
        for row in rows
    ]


def create_maintenance_window(
    center, instance_id: int, payload, *, actor_user_id: int
) -> dict[str, Any]:
    instance = get_instance(center, instance_id)
    starts = _aware_utc(payload.starts_at)
    ends = _aware_utc(payload.ends_at)
    if starts is None or ends is None or ends <= starts:
        raise AppError(ErrorCode.VALIDATION_ERROR, "结束时间必须晚于开始时间")
    row = MaintenanceWindow(
        instance_id=instance.id,
        starts_at=starts,
        ends_at=ends,
        reason=payload.reason,
        created_by=actor_user_id,
    )
    center.add(row)
    center.commit()
    return {
        "id": str(row.id),
        "instance_id": str(instance.id),
        "starts_at": _iso(starts),
        "ends_at": _iso(ends),
        "reason": row.reason,
    }


def delete_maintenance_window(center, window_id: int) -> dict[str, Any]:
    row = ops_repo.get_maintenance_window(center, int(window_id))
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, "维护窗口不存在")
    center.delete(row)
    center.commit()
    return {"deleted": True}
