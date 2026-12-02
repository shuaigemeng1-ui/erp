"""套餐额度门禁与默认订阅初始化（SQLAlchemy Core 实现，不反向导入业务模块）。

额度读取当前中心库配置，不缓存；NULL / 未配置额度表示不限制。
库存、订单等既有业务不因套餐降级被删除。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    column,
    insert,
    or_,
    select,
    table,
)
from sqlalchemy.orm import Session

from app.core.errors import AppError, ErrorCode
from app.core.security import utc_now
from app.db.session import center_session

DEFAULT_PLAN_CODE = "starter"
DEFAULT_PLAN_NAME = "标准版"
DEFAULT_PLAN_FEATURES: dict[str, int] = {
    "max_members": 10,
    "max_stores": 2,
    "max_skus": 2000,
}

_CORE_META = MetaData()

_PLANS = Table(
    "plans",
    _CORE_META,
    Column("id", BigInteger, primary_key=True),
    Column("code", String(64)),
    Column("name", String(128)),
    Column("status", String(32)),
    Column("description", Text),
    Column("is_default", Boolean),
    Column("created_at", DateTime),
    Column("updated_at", DateTime),
)

_PLAN_FEATURES = Table(
    "plan_features",
    _CORE_META,
    Column("id", BigInteger, primary_key=True),
    Column("plan_id", BigInteger),
    Column("feature_code", String(64)),
    Column("limit_value", Integer),
    Column("created_at", DateTime),
    Column("updated_at", DateTime),
)

_SUBSCRIPTIONS = Table(
    "subscriptions",
    _CORE_META,
    Column("id", BigInteger, primary_key=True),
    Column("tenant_id", BigInteger),
    Column("plan_id", BigInteger),
    Column("status", String(32)),
    Column("starts_at", DateTime),
    Column("ends_at", DateTime),
    Column("created_at", DateTime),
    Column("updated_at", DateTime),
)

_TENANTS = table(
    "tenants",
    column("id", BigInteger),
    column("plan_id", BigInteger),
)

_TENANT_MEMBERSHIPS = table(
    "tenant_memberships",
    column("id", BigInteger),
    column("tenant_id", BigInteger),
    column("user_id", BigInteger),
    column("status", String(32)),
)

_TENANT_SETTINGS = table(
    "tenant_settings",
    column("id", BigInteger),
    column("tenant_id", BigInteger),
)

_RESOURCE_TABLES = {
    "max_products": table("products", column("id", BigInteger), column("tenant_id", BigInteger)),
    "max_skus": table("product_skus", column("id", BigInteger), column("tenant_id", BigInteger)),
    "max_stores": table("stores", column("id", BigInteger), column("tenant_id", BigInteger)),
}


@dataclass(frozen=True, slots=True)
class PlanRef:
    id: int
    code: str
    name: str
    is_default: bool


def get_active_plan(center: Session, plan_id: int) -> PlanRef | None:
    """读取指定 ID 且处于 active 状态的套餐，不存在或停用返回 ``None``。"""
    row = center.execute(
        select(_PLANS.c.id, _PLANS.c.code, _PLANS.c.name, _PLANS.c.is_default, _PLANS.c.status).where(
            _PLANS.c.id == int(plan_id)
        )
    ).first()
    if row is None or str(row[4] or "") != "active":
        return None
    return PlanRef(id=int(row[0]), code=str(row[1]), name=str(row[2]), is_default=bool(row[3]))


def seed_default_plans(center: Session) -> dict[str, PlanRef]:
    """写入默认套餐与额度（幂等）。"""
    plans: dict[str, PlanRef] = {}
    now = utc_now()
    for code, name, is_default in (
        (DEFAULT_PLAN_CODE, DEFAULT_PLAN_NAME, True),
        ("trial", "试用版", False),
    ):
        row = center.execute(
            select(_PLANS.c.id, _PLANS.c.code, _PLANS.c.name, _PLANS.c.is_default).where(
                _PLANS.c.code == code
            )
        ).first()
        if row is None:
            res = center.execute(
                insert(_PLANS).values(
                    code=code,
                    name=name,
                    status="active",
                    description="平台默认套餐，可在平台管理中调整额度",
                    is_default=is_default,
                    created_at=now,
                    updated_at=now,
                )
            )
            center.flush()
            pk = res.inserted_primary_key[0] if res.inserted_primary_key else None
            plan_id = int(pk if pk is not None else (res.lastrowid or 0))
            features = DEFAULT_PLAN_FEATURES.copy()
            if code == "trial":
                features = {"max_members": 3, "max_stores": 1, "max_skus": 200}
            for feature_code, limit_value in features.items():
                center.execute(
                    insert(_PLAN_FEATURES).values(
                        plan_id=plan_id,
                        feature_code=feature_code,
                        limit_value=limit_value,
                        created_at=now,
                        updated_at=now,
                    )
                )
            center.flush()
            plans[code] = PlanRef(id=plan_id, code=code, name=name, is_default=is_default)
        else:
            plans[code] = PlanRef(
                id=int(row[0]),
                code=str(row[1]),
                name=str(row[2]),
                is_default=bool(row[3]),
            )
    return plans


def ensure_default_plan(center: Session) -> PlanRef:
    """返回默认套餐；不存在时创建。"""
    row = center.execute(
        select(_PLANS.c.id, _PLANS.c.code, _PLANS.c.name, _PLANS.c.is_default)
        .where(_PLANS.c.is_default.is_(True))
        .order_by(_PLANS.c.id)
    ).first()
    if row is not None:
        return PlanRef(id=int(row[0]), code=str(row[1]), name=str(row[2]), is_default=bool(row[3]))
    plans = seed_default_plans(center)
    return plans[DEFAULT_PLAN_CODE]


def init_default_subscription(center: Session, tenant: Any) -> None:
    """为新开通租户绑定默认套餐并创建有效订阅（幂等，随外层事务提交）。"""
    plan_id = int(tenant.plan_id) if getattr(tenant, "plan_id", None) else None
    plan: PlanRef | None = None
    if plan_id:
        row = center.execute(
            select(_PLANS.c.id, _PLANS.c.code, _PLANS.c.name, _PLANS.c.is_default).where(
                _PLANS.c.id == plan_id
            )
        ).first()
        if row is not None:
            plan = PlanRef(
                id=int(row[0]), code=str(row[1]), name=str(row[2]), is_default=bool(row[3])
            )
    if plan is None:
        plan = ensure_default_plan(center)
        tenant.plan_id = int(plan.id)
        center.add(tenant)
    existing = center.execute(
        select(_SUBSCRIPTIONS.c.id)
        .where(_SUBSCRIPTIONS.c.tenant_id == int(tenant.id), _SUBSCRIPTIONS.c.status == "active")
        .limit(1)
    ).first()
    if existing is None:
        now = utc_now()
        center.execute(
            insert(_SUBSCRIPTIONS).values(
                tenant_id=int(tenant.id),
                plan_id=int(plan.id),
                status="active",
                starts_at=now,
                ends_at=None,
                created_at=now,
                updated_at=now,
            )
        )
        center.flush()


def current_limits(
    center: Session,
    tenant_id: int,
    *,
    lock_tenant: bool = True,
) -> dict[str, int | None]:
    """有效订阅优先；无订阅使用租户套餐，无套餐明确视为历史兼容无限制。"""
    tenant_stmt = select(_TENANTS.c.id, _TENANTS.c.plan_id).where(_TENANTS.c.id == int(tenant_id))
    if lock_tenant:
        tenant_stmt = tenant_stmt.with_for_update()
    tenant_row = center.execute(tenant_stmt).first()
    if tenant_row is None:
        raise AppError(ErrorCode.TENANT_NOT_FOUND)

    now = utc_now()
    sub_stmt = (
        select(_SUBSCRIPTIONS.c.plan_id)
        .where(
            _SUBSCRIPTIONS.c.tenant_id == int(tenant_id),
            _SUBSCRIPTIONS.c.status == "active",
            _SUBSCRIPTIONS.c.starts_at <= now,
            or_(_SUBSCRIPTIONS.c.ends_at.is_(None), _SUBSCRIPTIONS.c.ends_at > now),
        )
        .order_by(_SUBSCRIPTIONS.c.starts_at.desc(), _SUBSCRIPTIONS.c.id.desc())
        .limit(1)
    )
    if lock_tenant:
        sub_stmt = sub_stmt.with_for_update()
    sub_row = center.execute(sub_stmt).first()

    plan_id = sub_row[0] if sub_row is not None else tenant_row[1]
    if plan_id is None:
        return {}

    feat_stmt = select(_PLAN_FEATURES.c.feature_code, _PLAN_FEATURES.c.limit_value).where(
        _PLAN_FEATURES.c.plan_id == int(plan_id)
    )
    if lock_tenant:
        feat_stmt = feat_stmt.with_for_update()
    return {
        str(code): int(value) if value is not None else None
        for code, value in center.execute(feat_stmt).all()
    }


def _check(limits: Mapping[str, int | None], feature: str, used: int, added: int) -> None:
    maximum = limits.get(feature)
    if added > 0 and maximum is not None and used + added > maximum:
        raise AppError(
            ErrorCode.QUOTA_EXCEEDED,
            "已达到套餐额度，请联系平台管理员调整套餐",
            details={"feature": feature, "limit": maximum, "used": used, "requested": added},
        )


def ensure_member_capacity(center: Session, tenant_id: int, user_id: int) -> None:
    """邀请和正常成员共占名额；已占名额的成员接受邀请不重复计数。"""
    limits = current_limits(center, tenant_id)
    rows = [
        int(uid)
        for uid in center.execute(
            select(_TENANT_MEMBERSHIPS.c.user_id)
            .where(
                _TENANT_MEMBERSHIPS.c.tenant_id == int(tenant_id),
                _TENANT_MEMBERSHIPS.c.status.in_(["invited", "active"]),
            )
            .with_for_update()
        )
        .scalars()
        .all()
    ]
    _check(limits, "max_members", len(rows), 0 if user_id in rows else 1)


def ensure_tenant_capacity(db: Session, tenant_id: int, additions: Mapping[str, int]) -> None:
    """租户资源创建与额度检查共享 TenantSettings 行锁，不单独提交事务。"""
    requested = {key: int(value) for key, value in additions.items() if int(value) > 0}
    if not requested:
        return
    if requested.keys() - _RESOURCE_TABLES.keys():
        raise ValueError("Unknown tenant quota")
    anchor = db.execute(
        select(_TENANT_SETTINGS.c.id)
        .where(_TENANT_SETTINGS.c.tenant_id == int(tenant_id))
        .with_for_update()
    ).first()
    if anchor is None:
        raise AppError(ErrorCode.TENANT_DATABASE_UNAVAILABLE, "租户设置未初始化")
    with center_session() as center:
        # 只读配置，不在持有租户锁时再锁中心租户行，避免跨库锁顺序倒置。
        limits = current_limits(center, tenant_id, lock_tenant=False)
    for feature, added in requested.items():
        if limits.get(feature) is None:
            continue
        tbl = _RESOURCE_TABLES[feature]
        used = len(
            db.execute(select(tbl.c.id).where(tbl.c.tenant_id == int(tenant_id)).with_for_update())
            .scalars()
            .all()
        )
        _check(limits, feature, used, added)


__all__ = [
    "DEFAULT_PLAN_CODE",
    "DEFAULT_PLAN_FEATURES",
    "DEFAULT_PLAN_NAME",
    "PlanRef",
    "current_limits",
    "ensure_default_plan",
    "ensure_member_capacity",
    "ensure_tenant_capacity",
    "get_active_plan",
    "init_default_subscription",
    "seed_default_plans",
]
