"""租户权限访问仓储层（租户库）。

只负责 SQLAlchemy 查询与持久化准备，不提交事务。
"""

from __future__ import annotations

from sqlalchemy import BigInteger, String, column, select, table
from sqlalchemy.orm import Session

from app.modules.access.models_tenant import FeatureSetting, RoleBindingScope, TenantSettings

_MEMBER_ROLES = table(
    "member_roles",
    column("id", BigInteger),
    column("tenant_id", BigInteger),
    column("member_id", BigInteger),
    column("role_id", BigInteger),
)
_ROLES = table(
    "roles",
    column("id", BigInteger),
    column("tenant_id", BigInteger),
    column("status", String(32)),
)
_ROLE_PERMISSIONS = table(
    "role_permissions",
    column("role_id", BigInteger),
    column("tenant_id", BigInteger),
    column("permission_code", String(64)),
)


def get_tenant_settings(db: Session, tenant_id: int, *, lock: bool = False) -> TenantSettings | None:
    stmt = select(TenantSettings).where(TenantSettings.tenant_id == tenant_id)
    if lock:
        stmt = stmt.with_for_update()
    return db.execute(stmt).scalar_one_or_none()


def list_active_member_role_bindings(
    db: Session, tenant_id: int, member_id: int
) -> list[tuple[int, int]]:
    return [
        (int(row[0]), int(row[1]))
        for row in db.execute(
            select(_MEMBER_ROLES.c.id, _MEMBER_ROLES.c.role_id)
            .join(
                _ROLES,
                (_ROLES.c.id == _MEMBER_ROLES.c.role_id)
                & (_ROLES.c.tenant_id == _MEMBER_ROLES.c.tenant_id),
            )
            .where(
                _MEMBER_ROLES.c.tenant_id == tenant_id,
                _MEMBER_ROLES.c.member_id == member_id,
                _ROLES.c.status == "active",
            )
        ).all()
    ]


def list_role_permissions_by_roles(
    db: Session, tenant_id: int, role_ids: list[int]
) -> dict[int, set[str]]:
    if not role_ids:
        return {}
    permissions_by_role: dict[int, set[str]] = {}
    for role_id, permission_code in db.execute(
        select(_ROLE_PERMISSIONS.c.role_id, _ROLE_PERMISSIONS.c.permission_code).where(
            _ROLE_PERMISSIONS.c.tenant_id == tenant_id,
            _ROLE_PERMISSIONS.c.role_id.in_(role_ids),
        )
    ).all():
        permissions_by_role.setdefault(int(role_id), set()).add(str(permission_code))
    return permissions_by_role


def list_scopes_by_bindings(
    db: Session, tenant_id: int, binding_ids: list[int]
) -> dict[int, list[tuple[str, int]]]:
    if not binding_ids:
        return {}
    scopes_by_binding: dict[int, list[tuple[str, int]]] = {}
    for member_role_id, scope_type, scope_id in db.execute(
        select(
            RoleBindingScope.member_role_id,
            RoleBindingScope.scope_type,
            RoleBindingScope.scope_id,
        ).where(
            RoleBindingScope.tenant_id == tenant_id,
            RoleBindingScope.member_role_id.in_(binding_ids),
        )
    ).all():
        scopes_by_binding.setdefault(int(member_role_id), []).append(
            (str(scope_type), int(scope_id))
        )
    return scopes_by_binding


def list_enabled_feature_codes(db: Session, tenant_id: int) -> set[str]:
    return {
        str(feature_code)
        for feature_code in db.execute(
            select(FeatureSetting.feature_code).where(
                FeatureSetting.tenant_id == tenant_id,
                FeatureSetting.enabled.is_(True),
            )
        ).scalars()
    }
