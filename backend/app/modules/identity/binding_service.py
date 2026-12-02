"""成员角色与数据范围绑定读写、JSON 序列化及载荷组装。"""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.access import EffectivePermissions, ScopeGrant
from app.core.errors import AppError, ErrorCode
from app.modules.access.service import validate_scope_choice
from app.modules.identity import repository as repo
from app.modules.identity.auth_service import RoleBindingChoice, ScopeChoice
from app.modules.identity.models_tenant import MemberRole, Role


def _owner_role(db: Session, tenant_id: int) -> Role | None:
    """预置所有者角色（编码固定，由开通流程写入）。"""
    from app.core.permissions import PredefinedRoleCode

    role = repo.get_role_by_code(db, tenant_id, PredefinedRoleCode.OWNER.value)
    if role is not None:
        return role
    for item in repo.list_roles(db, tenant_id, include_disabled=True):
        if item.code == PredefinedRoleCode.OWNER.value:
            return item
    return None


def _bindings_to_json(bindings: list[RoleBindingChoice]) -> list[dict[str, Any]]:
    return [
        {
            "role_id": int(binding.role_id),
            "scopes": [
                {"scope_type": scope.scope_type, "scope_ids": list(scope.scope_ids)}
                for scope in binding.scopes
            ],
        }
        for binding in bindings
    ]


def _bindings_from_json(raw: Any) -> list[RoleBindingChoice]:
    """从邀请的 JSON 还原绑定；格式非法时按空绑定处理（不会越权）。"""
    result: list[RoleBindingChoice] = []
    if not isinstance(raw, list):
        return result
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            role_id = int(item["role_id"])
        except (KeyError, TypeError, ValueError):
            continue
        scopes: list[ScopeChoice] = []
        for scope in item.get("scopes") or []:
            if not isinstance(scope, dict):
                continue
            try:
                scope_type, scope_ids = validate_scope_choice(
                    str(scope.get("scope_type") or ""),
                    [int(value) for value in (scope.get("scope_ids") or [])],
                )
            except (AppError, TypeError, ValueError):
                continue
            scopes.append(ScopeChoice(scope_type=scope_type, scope_ids=tuple(scope_ids)))
        result.append(RoleBindingChoice(role_id=role_id, scopes=tuple(scopes)))
    return result


def _validate_bindings(
    db: Session, tenant_id: int, bindings: list[RoleBindingChoice]
) -> list[RoleBindingChoice]:
    """校验角色存在、范围合法；返回规范化后的绑定（去重、排序）。"""
    if not bindings:
        raise AppError(ErrorCode.VALIDATION_ERROR, "至少需要分配一个角色")
    roles = {
        int(role.id): role
        for role in db.execute(
            select(Role)
            .where(
                Role.tenant_id == tenant_id,
                Role.id.in_(sorted({int(item.role_id) for item in bindings})),
            )
            .order_by(Role.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalars()
    }
    normalized: list[RoleBindingChoice] = []
    seen: set[int] = set()
    for binding in bindings:
        role = roles.get(int(binding.role_id))
        if role is None:
            raise AppError(ErrorCode.NOT_FOUND, "角色不存在", details={"role_id": str(binding.role_id)})
        if role.status != "active":
            raise AppError(ErrorCode.VALIDATION_ERROR, "角色已停用，无法分配")
        if int(binding.role_id) in seen:
            raise AppError(ErrorCode.VALIDATION_ERROR, "同一角色不能重复分配")
        seen.add(int(binding.role_id))
        if not binding.scopes:
            # 空范围代表没有授权，必须显式选择范围
            raise AppError(ErrorCode.VALIDATION_ERROR, "数据范围不能为空，请选择全部或指定对象")
        scopes: list[ScopeChoice] = []
        for scope in binding.scopes:
            scope_type, scope_ids = validate_scope_choice(scope.scope_type, list(scope.scope_ids))
            if any(item.scope_type == scope_type for item in scopes):
                raise AppError(ErrorCode.VALIDATION_ERROR, f"数据范围重复：{scope_type}")
            scopes.append(ScopeChoice(scope_type=scope_type, scope_ids=tuple(scope_ids)))
        normalized.append(RoleBindingChoice(role_id=int(binding.role_id), scopes=tuple(scopes)))
    return normalized


def _effective_for_bindings(
    db: Session, tenant_id: int, bindings: list[RoleBindingChoice]
) -> EffectivePermissions:
    """按待授予的角色与范围计算「将被授予的授权」，用于防提权比较。"""
    role_ids = sorted({binding.role_id for binding in bindings})
    permissions_map = repo.role_permission_map(db, tenant_id, role_ids, lock=True)
    grants: list[ScopeGrant] = []
    for binding in bindings:
        permissions = frozenset(permissions_map.get(binding.role_id) or ())
        if not permissions:
            continue
        for scope in binding.scopes:
            grants.append(
                ScopeGrant(
                    role_binding_id=0,
                    role_id=binding.role_id,
                    scope_type=scope.scope_type,
                    scope_ids=frozenset(scope.scope_ids),
                    permissions=permissions,
                )
            )
    return EffectivePermissions(grants=tuple(grants), role_ids=frozenset(role_ids))


def _delete_bindings(db: Session, *, tenant_id: int, member_role_ids: list[int]) -> None:
    """删除若干成员角色绑定及其数据范围（调用方负责事务）。"""
    from app.modules.access.models_tenant import RoleBindingScope

    if not member_role_ids:
        return
    db.execute(
        delete(RoleBindingScope).where(
            RoleBindingScope.tenant_id == tenant_id,
            RoleBindingScope.member_role_id.in_(member_role_ids),
        )
    )
    db.execute(
        delete(MemberRole).where(
            MemberRole.tenant_id == tenant_id,
            MemberRole.id.in_(member_role_ids),
        )
    )
    db.flush()


def _insert_binding(
    db: Session,
    *,
    tenant_id: int,
    member_id: int,
    binding: RoleBindingChoice,
    assigned_by: int | None,
) -> int:
    """写入一条角色绑定及其数据范围，返回成员角色绑定 ID（调用方负责事务）。"""
    from app.modules.access.models_tenant import RoleBindingScope

    member_role = MemberRole(
        tenant_id=tenant_id,
        role_id=binding.role_id,
        member_id=member_id,
        assigned_by=assigned_by,
    )
    db.add(member_role)
    db.flush()
    for scope in binding.scopes:
        if scope.scope_type == "all":
            db.add(
                RoleBindingScope(
                    tenant_id=tenant_id,
                    member_role_id=int(member_role.id),
                    scope_type="all",
                    scope_id=0,
                )
            )
            continue
        for scope_id in scope.scope_ids:
            db.add(
                RoleBindingScope(
                    tenant_id=tenant_id,
                    member_role_id=int(member_role.id),
                    scope_type=scope.scope_type,
                    scope_id=int(scope_id),
                )
            )
    db.flush()
    return int(member_role.id)


def _write_bindings(
    db: Session,
    *,
    tenant_id: int,
    member_id: int,
    bindings: list[RoleBindingChoice],
    assigned_by: int | None,
) -> None:
    """覆盖写入成员角色绑定与数据范围（调用方负责事务与权限校验）。"""
    existing = [
        int(row[0])
        for row in db.execute(
            select(MemberRole.id).where(
                MemberRole.tenant_id == tenant_id,
                MemberRole.member_id == member_id,
            )
        ).all()
    ]
    _delete_bindings(db, tenant_id=tenant_id, member_role_ids=existing)
    for binding in bindings:
        _insert_binding(
            db,
            tenant_id=tenant_id,
            member_id=member_id,
            binding=binding,
            assigned_by=assigned_by,
        )


def _scope_payload(scope_rows: list[tuple[str, int]]) -> list[dict[str, Any]]:
    grouped: dict[str, list[int]] = {}
    for scope_type, scope_id in scope_rows:
        if scope_type == "all":
            grouped.setdefault("all", [])
            continue
        if scope_id > 0:
            grouped.setdefault(scope_type, []).append(int(scope_id))
    result: list[dict[str, Any]] = []
    for scope_type in ("all", "stores", "stock_places"):
        if scope_type not in grouped:
            continue
        result.append(
            {
                "scope_type": scope_type,
                "scope_ids": [str(item) for item in sorted(grouped[scope_type])],
            }
        )
    return result


def _assemble_member_bindings(
    member_rows: list[tuple[int, int]],
    roles: dict[int, Role],
    permissions_map: dict[int, list[str]],
    scopes_by_binding: dict[int, list[tuple[str, int]]],
) -> dict[str, Any]:
    role_codes: list[str] = []
    bindings: list[dict[str, Any]] = []
    for member_role_id, role_id in member_rows:
        role = roles.get(role_id)
        if role is None:
            continue
        if role.code not in role_codes:
            role_codes.append(role.code)
        scope_rows = scopes_by_binding.get(member_role_id, [])
        bindings.append(
            {
                "role_binding_id": str(member_role_id),
                "role_id": str(role_id),
                "role_code": role.code,
                "role_name": role.name,
                "permissions": permissions_map.get(role_id, []),
                "scopes": _scope_payload(scope_rows),
            }
        )
    return {"roles": role_codes, "bindings": bindings}


def member_bindings_payload(db: Session, tenant_id: int, member_id: int) -> dict[str, Any]:
    """成员当前角色与数据范围（成员列表、bootstrap、角色页面共用）。"""
    rows = repo.list_member_role_rows(db, tenant_id, [member_id])
    binding_ids = [member_role_id for _, member_role_id, _ in rows]
    scopes_by_binding = repo.list_role_binding_scopes(db, tenant_id, binding_ids)
    roles = {int(role.id): role for role in repo.list_roles(db, tenant_id, include_disabled=True)}
    permissions_map = repo.role_permission_map(db, tenant_id, sorted(roles))
    member_rows = [(member_role_id, role_id) for _, member_role_id, role_id in rows]
    return _assemble_member_bindings(member_rows, roles, permissions_map, scopes_by_binding)
