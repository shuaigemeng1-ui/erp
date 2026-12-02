"""平台管理仓储层（中心库）。

只负责 SQLAlchemy 查询与持久化准备，不开启/提交事务。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import Select, func, or_, select
from sqlalchemy.orm import Session

from app.modules.access.models_tenant import TenantSettings
from app.modules.identity.models_center import Tenant, TenantMembership, User
from app.modules.platform.models_center import (
    Plan,
    PlanFeature,
    PlatformAuditLog,
    Subscription,
)


def add_platform_audit(center: Session, row: PlatformAuditLog) -> int:
    center.add(row)
    center.flush()
    return int(row.id)


def list_platform_audit_logs(
    center: Session,
    *,
    action: str = "",
    tenant_id: int | None = None,
    offset: int = 0,
    limit: int = 20,
) -> tuple[list[PlatformAuditLog], int]:
    stmt: Select = select(PlatformAuditLog)
    if action:
        stmt = stmt.where(PlatformAuditLog.action == action)
    if tenant_id is not None:
        stmt = stmt.where(PlatformAuditLog.tenant_id == tenant_id)
    total = int(center.execute(select(func.count()).select_from(stmt.subquery())).scalar_one())
    rows = list(
        center.execute(
            stmt.order_by(PlatformAuditLog.id.desc()).offset(max(0, offset)).limit(max(1, limit))
        )
        .scalars()
        .all()
    )
    return rows, total


def get_user_display_names(center: Session, user_ids: set[int]) -> dict[int, str]:
    if not user_ids:
        return {}
    users = center.execute(
        select(User.id, User.display_name, User.email).where(User.id.in_(user_ids))
    ).all()
    return {
        int(user.id): (str(user.display_name or "").strip() or str(user.email or ""))
        for user in users
    }


def list_plans(center: Session) -> list[Plan]:
    return list(center.execute(select(Plan).order_by(Plan.id)).scalars())


def list_plan_features_for_plans(
    center: Session, plan_ids: list[int]
) -> dict[int, list[PlanFeature]]:
    if not plan_ids:
        return {}
    grouped: dict[int, list[PlanFeature]] = {}
    for feature in center.execute(
        select(PlanFeature)
        .where(PlanFeature.plan_id.in_(plan_ids))
        .order_by(PlanFeature.feature_code)
    ).scalars():
        grouped.setdefault(int(feature.plan_id), []).append(feature)
    return grouped


def get_plan(center: Session, plan_id: int) -> Plan | None:
    return center.get(Plan, plan_id)


def get_plan_by_code(center: Session, code: str) -> Plan | None:
    return center.execute(select(Plan).where(Plan.code == code)).scalar_one_or_none()


def list_plan_features(center: Session, plan_id: int) -> list[PlanFeature]:
    return list(
        center.execute(
            select(PlanFeature)
            .where(PlanFeature.plan_id == plan_id)
            .order_by(PlanFeature.feature_code)
        ).scalars()
    )


def get_latest_subscription(center: Session, tenant_id: int) -> Subscription | None:
    return center.execute(
        select(Subscription)
        .where(Subscription.tenant_id == tenant_id)
        .order_by(Subscription.id.desc())
        .limit(1)
    ).scalar_one_or_none()


def get_tenant_for_quota(center: Session, tenant_id: int, *, lock: bool = True) -> Tenant | None:
    stmt = select(Tenant).where(Tenant.id == tenant_id)
    if lock:
        stmt = stmt.with_for_update()
    return center.execute(stmt.execution_options(populate_existing=True)).scalar_one_or_none()


def get_active_subscription(
    center: Session, tenant_id: int, *, now: Any, lock: bool = True
) -> Subscription | None:
    stmt = (
        select(Subscription)
        .where(
            Subscription.tenant_id == tenant_id,
            Subscription.status == "active",
            Subscription.starts_at <= now,
            or_(Subscription.ends_at.is_(None), Subscription.ends_at > now),
        )
        .order_by(Subscription.starts_at.desc(), Subscription.id.desc())
        .limit(1)
    )
    if lock:
        stmt = stmt.with_for_update()
    return center.execute(stmt).scalar_one_or_none()


def get_plan_feature_limits(
    center: Session, plan_id: int, *, lock: bool = True
) -> dict[str, int | None]:
    stmt = select(PlanFeature.feature_code, PlanFeature.limit_value).where(
        PlanFeature.plan_id == plan_id
    )
    if lock:
        stmt = stmt.with_for_update()
    return {
        str(code): int(value) if value is not None else None
        for code, value in center.execute(stmt).all()
    }


def list_occupied_member_user_ids(center: Session, tenant_id: int) -> list[int]:
    return [
        int(uid)
        for uid in center.execute(
            select(TenantMembership.user_id)
            .where(
                TenantMembership.tenant_id == tenant_id,
                TenantMembership.status.in_(["invited", "active"]),
            )
            .with_for_update()
        )
        .scalars()
        .all()
    ]


def lock_tenant_settings_anchor(db: Session, tenant_id: int) -> TenantSettings | None:
    return db.execute(
        select(TenantSettings).where(TenantSettings.tenant_id == tenant_id).with_for_update()
    ).scalar_one_or_none()


def count_tenant_resource_locked(db: Session, model: type[Any], tenant_id: int) -> int:
    return len(
        db.execute(select(model.id).where(model.tenant_id == tenant_id).with_for_update())
        .scalars()
        .all()
    )
