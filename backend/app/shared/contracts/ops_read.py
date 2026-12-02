"""中心库运维实例只读端口（供 identity 在不导入 ops 的情况下检查实例部署/迁移状态）。"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import BigInteger, String, column, select, table
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

_TENANT_INSTANCES = table(
    "tenant_instances",
    column("id", BigInteger),
    column("tenant_id", BigInteger),
    column("deployment_mode", String(24)),
    column("migration_status", String(24)),
)

_BLOCKED_MIGRATION_STATUSES = ("migrating", "migrated", "rollback")


def is_tenant_scheduling_blocked(center: Session, tenant_id: int) -> bool:
    """租户是否已独立部署或处于迁移状态（此时中心禁止重新激活普通写入）。"""
    try:
        row = center.execute(
            select(_TENANT_INSTANCES.c.deployment_mode, _TENANT_INSTANCES.c.migration_status).where(
                _TENANT_INSTANCES.c.tenant_id == int(tenant_id)
            )
        ).first()
    except SQLAlchemyError:
        return False
    if row is None:
        return False
    mode = str(row[0] or "").strip().lower()
    mig = str(row[1] or "").strip().lower()
    return mode == "independent" or mig in _BLOCKED_MIGRATION_STATUSES


def has_independent_tenant_instance(center: Session, tenant_ids: Sequence[int]) -> bool:
    """校验传入租户列表中是否存在已切换为 independent 部署模式的实例。"""
    ids = [int(item) for item in tenant_ids if item is not None]
    if not ids:
        return False
    try:
        row = center.execute(
            select(_TENANT_INSTANCES.c.id)
            .where(
                _TENANT_INSTANCES.c.tenant_id.in_(ids),
                _TENANT_INSTANCES.c.deployment_mode == "independent",
            )
            .limit(1)
        ).first()
    except SQLAlchemyError:
        return False
    return row is not None


__all__ = ["has_independent_tenant_instance", "is_tenant_scheduling_blocked"]
