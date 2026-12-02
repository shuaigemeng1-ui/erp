"""租户成员查询、状态变更、绑定覆盖与所有者转移服务。"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.orm import Session

from app.core.access import EffectivePermissions
from app.core.errors import AppError, ErrorCode
from app.modules.access.service import assert_can_grant, bump_permission_version
from app.modules.audit.service import record as record_audit
from app.modules.identity import repository as repo
from app.modules.identity.auth_service import (
    RoleBindingChoice,
    ScopeChoice,
    run_in_transaction,
)
from app.modules.identity.binding_service import (
    _assemble_member_bindings,
    _bindings_to_json,
    _delete_bindings,
    _effective_for_bindings,
    _insert_binding,
    _owner_role,
    _validate_bindings,
    member_bindings_payload,
)
from app.modules.identity.constants import MembershipStatus
from app.modules.identity.models_tenant import Role
from app.shared.formatting import iso_utc

logger = logging.getLogger(__name__)


def _svc():
    from app.modules.identity import service

    return service


def list_members(
    center: Session,
    db: Session,
    *,
    tenant_id: int,
    page: int,
    page_size: int,
    keyword: str = "",
    status: str | None = None,
) -> dict[str, Any]:
    """成员分页列表（含角色与数据范围摘要）。"""
    rows, total = repo.list_tenant_memberships(
        center,
        tenant_id,
        status=status,
        keyword=keyword,
        offset=(page - 1) * page_size,
        limit=page_size,
    )
    member_ids = [int(membership.id) for membership, _ in rows]
    bindings_by_member: dict[int, list[tuple[int, int]]] = {}
    roles: dict[int, Role] = {}
    permissions_map: dict[int, list[str]] = {}
    scopes_by_binding: dict[int, list[tuple[str, int]]] = {}
    if member_ids:
        member_role_rows = repo.list_member_role_rows(db, tenant_id, member_ids)
        for member_id, member_role_id, role_id in member_role_rows:
            bindings_by_member.setdefault(member_id, []).append((member_role_id, role_id))
        all_binding_ids = [member_role_id for _, member_role_id, _ in member_role_rows]
        scopes_by_binding = repo.list_role_binding_scopes(db, tenant_id, all_binding_ids)
        roles = {int(role.id): role for role in repo.list_roles(db, tenant_id, include_disabled=True)}
        permissions_map = repo.role_permission_map(db, tenant_id, sorted(roles))
    items: list[dict[str, Any]] = []
    for membership, user in rows:
        payload = _assemble_member_bindings(
            bindings_by_member.get(int(membership.id), []),
            roles,
            permissions_map,
            scopes_by_binding,
        )
        items.append(
            {
                "id": str(membership.id),
                "member_no": str(membership.member_no),
                "user_id": str(user.id),
                "email": user.email,
                "display_name": user.display_name,
                "status": membership.status,
                "is_owner": bool(membership.is_owner),
                "joined_at": iso_utc(membership.joined_at),
                "created_at": iso_utc(membership.created_at),
                "roles": payload["roles"],
                "bindings": payload["bindings"],
            }
        )
    return {"items": items, "total": total, "page": page, "page_size": page_size}


def owner_removal_blocked(is_owner: bool, active_owner_count: int) -> bool:
    """停用成员 / 移除所有者角色是否会让租户没有有效所有者（纯函数）。"""
    return bool(is_owner) and int(active_owner_count) <= 1


def apply_member_status_tenant(
    db: Session,
    *,
    tenant_id: int,
    member_id: int,
    user_id: int,
    status: str,
    actor_id: int,
) -> None:
    bump_permission_version(db, tenant_id)
    record_audit(
        db,
        tenant_id=tenant_id,
        action="member.status.update",
        resource_type="member",
        resource_id=member_id,
        actor_id=actor_id,
        summary=f"成员状态变更为 {status}",
        payload={"status": status, "user_id": str(user_id)},
    )


def update_member_status(
    center: Session,
    db: Session,
    *,
    tenant_id: int,
    member_id: int,
    status: str,
    actor_id: int,
) -> dict[str, Any]:
    """启用 / 停用成员；锁定中心所有者并登记跨库补偿，避免并发与三段撕裂。"""
    from app.shared.cross_db_ops import (
        OP_MEMBER_STATUS_SYNC,
        complete_cross_db_op,
        enqueue_cross_db_op,
    )

    if status not in {MembershipStatus.ACTIVE.value, MembershipStatus.DISABLED.value}:
        raise AppError(ErrorCode.VALIDATION_ERROR, "成员状态只能是 active 或 disabled")

    op_id: int | None = None
    user_id = 0
    with run_in_transaction(center):
        membership = repo.get_membership_by_id(center, tenant_id, member_id, lock=True)
        if membership is None:
            raise AppError(ErrorCode.NOT_FOUND, "成员不存在")
        if membership.status == status:
            return {"id": str(membership.id), "status": membership.status}
        if status == MembershipStatus.DISABLED.value and owner_removal_blocked(
            bool(membership.is_owner), repo.count_active_owners(center, tenant_id, lock=True)
        ):
            raise AppError(ErrorCode.CONFLICT, "不能停用最后一个有效所有者，请先转移所有者")
        membership.status = status
        center.add(membership)
        user_id = int(membership.user_id)
        op = enqueue_cross_db_op(
            center,
            op_type=OP_MEMBER_STATUS_SYNC,
            tenant_id=tenant_id,
            resource_key=f"member:{member_id}:{status}",
            payload_json={
                "member_id": int(member_id),
                "user_id": user_id,
                "status": status,
                "actor_id": int(actor_id),
            },
        )
        op_id = int(op.id)

    try:
        if status == MembershipStatus.DISABLED.value:
            _svc().revoke_user_sessions(user_id)
        with run_in_transaction(db):
            apply_member_status_tenant(
                db,
                tenant_id=tenant_id,
                member_id=member_id,
                user_id=user_id,
                status=status,
                actor_id=actor_id,
            )
        if op_id is not None:
            with run_in_transaction(center):
                complete_cross_db_op(center, op_id)
    except Exception:  # noqa: BLE001 - 中心库状态已切换，租户库权限版本/审计与会话清理交由补偿任务重试
        logger.warning(
            "变更成员状态后同步租户/会话失败，已交由补偿重试：tenant=%s member=%s",
            tenant_id,
            member_id,
            exc_info=True,
        )
    return {"id": str(member_id), "status": status}


def replace_member_bindings(
    center: Session,
    db: Session,
    *,
    tenant_id: int,
    member_id: int,
    bindings: list[RoleBindingChoice],
    actor_id: int,
    actor_effective: EffectivePermissions,
) -> dict[str, Any]:
    """整体覆盖成员角色绑定：防提权校验 + 递增权限版本 + 审计。

    所有者成员必须保留所有者角色，移除会让租户没有有效所有者时返回 ``409 CONFLICT``。
    """
    membership = repo.get_membership_by_id(center, tenant_id, member_id)
    if membership is None:
        raise AppError(ErrorCode.NOT_FOUND, "成员不存在")
    validated = _validate_bindings(db, tenant_id, bindings)
    requested = _effective_for_bindings(db, tenant_id, validated)
    assert_can_grant(actor_effective, requested)
    if membership.is_owner:
        owner_role = _owner_role(db, tenant_id)
        keeps_owner = owner_role is not None and any(
            binding.role_id == int(owner_role.id) for binding in validated
        )
        if not keeps_owner:
            raise AppError(ErrorCode.CONFLICT, "所有者角色不能移除，请先转移所有者")
    with run_in_transaction(db):
        _svc()._write_bindings(
            db,
            tenant_id=tenant_id,
            member_id=member_id,
            bindings=validated,
            assigned_by=actor_id,
        )
        version = bump_permission_version(db, tenant_id)
        record_audit(
            db,
            tenant_id=tenant_id,
            action="member.roles.replace",
            resource_type="member",
            resource_id=member_id,
            actor_id=actor_id,
            summary="覆盖成员角色与数据范围",
            payload={
                "bindings": _bindings_to_json(validated),
                "permission_version": version,
            },
        )
    return {"id": str(member_id), **member_bindings_payload(db, tenant_id, member_id)}


def apply_transfer_owner_tenant(
    db: Session,
    *,
    tenant_id: int,
    target_member_id: int,
    target_user_id: int,
    previous_owner_ids: list[int],
    actor_user_id: int,
    actor_is_platform_admin: bool,
) -> int:
    from app.core.permissions import PredefinedRoleCode

    owner_role = _owner_role(db, tenant_id)
    if owner_role is None:
        raise AppError(ErrorCode.CONFLICT, "租户缺少预置所有者角色，无法转移")
    owner_role_id = int(owner_role.id)
    target_rows = repo.list_member_role_rows(db, tenant_id, [target_member_id])
    target_owner_bindings = [
        member_role_id for _, member_role_id, role_id in target_rows if role_id == owner_role_id
    ]
    _delete_bindings(db, tenant_id=tenant_id, member_role_ids=target_owner_bindings)
    _insert_binding(
        db,
        tenant_id=tenant_id,
        member_id=target_member_id,
        binding=RoleBindingChoice(
            role_id=owner_role_id,
            scopes=(ScopeChoice(scope_type="all", scope_ids=()),),
        ),
        assigned_by=actor_user_id,
    )
    for old_id in previous_owner_ids:
        if int(old_id) == int(target_member_id):
            continue
        rows = repo.list_member_role_rows(db, tenant_id, [int(old_id)])
        owner_bindings = [
            member_role_id for _, member_role_id, role_id in rows if role_id == owner_role_id
        ]
        if owner_bindings:
            _delete_bindings(db, tenant_id=tenant_id, member_role_ids=owner_bindings)
    permission_version = bump_permission_version(db, tenant_id)
    record_audit(
        db,
        tenant_id=tenant_id,
        action="member.owner.transfer",
        resource_type="member",
        resource_id=target_member_id,
        actor_id=actor_user_id,
        summary=f"转移租户所有者给成员 {target_member_id}",
        payload={
            "from_member_ids": [str(item) for item in previous_owner_ids],
            "to_member_id": str(target_member_id),
            "to_user_id": str(target_user_id),
            "permission_version": permission_version,
            "operator": "platform_admin" if actor_is_platform_admin else "owner",
            "role_code": PredefinedRoleCode.OWNER.value,
        },
    )
    return permission_version


def transfer_owner(
    center: Session,
    db: Session,
    *,
    tenant_id: int,
    target_member_id: int,
    actor_user_id: int,
    actor_member_id: int | None = None,
    actor_is_platform_admin: bool = False,
) -> dict[str, Any]:
    """转移租户所有者：先锁定中心库提交归属与待补偿记录，再同步租户库角色。"""
    from app.shared.cross_db_ops import (
        OP_TRANSFER_OWNER,
        complete_cross_db_op,
        enqueue_cross_db_op,
    )

    owner_role = _owner_role(db, tenant_id)
    if owner_role is None:
        raise AppError(ErrorCode.CONFLICT, "租户缺少预置所有者角色，无法转移")

    previous_owner_ids: list[int] = []
    target_user_id = 0
    with run_in_transaction(center):
        tenant = repo.get_tenant(center, tenant_id, lock=True)
        if tenant is None:
            raise AppError(ErrorCode.TENANT_NOT_FOUND)
        target = repo.get_membership_by_id(center, tenant_id, target_member_id, lock=True)
        if target is None:
            raise AppError(ErrorCode.NOT_FOUND, "目标成员不存在")
        if target.status != MembershipStatus.ACTIVE.value:
            raise AppError(ErrorCode.CONFLICT, "目标成员必须是有效状态，请先激活成员")
        if target.is_owner:
            raise AppError(ErrorCode.CONFLICT, "目标成员已经是所有者")
        owners = [
            item
            for item in repo.list_owner_memberships(center, tenant_id, lock=True)
            if item.status == MembershipStatus.ACTIVE.value
        ]
        if not owners:
            raise AppError(ErrorCode.CONFLICT, "租户没有有效所有者，无法转移")
        if not actor_is_platform_admin:
            actor_membership = next(
                (item for item in owners if actor_member_id is not None and int(item.id) == int(actor_member_id)),
                None,
            )
            if actor_membership is None:
                raise AppError(ErrorCode.PERMISSION_DENIED, "只有当前所有者可以转移所有者")
        target_user_id = int(target.user_id)
        previous_owner_ids = [int(owner.id) for owner in owners]
        for owner in owners:
            owner.is_owner = False
            center.add(owner)
        target.is_owner = True
        center.add(target)
        tenant.owner_user_id = target_user_id
        center.add(tenant)
        op = enqueue_cross_db_op(
            center,
            op_type=OP_TRANSFER_OWNER,
            tenant_id=tenant_id,
            resource_key=f"owner:{tenant_id}:{target_member_id}",
            payload_json={
                "target_member_id": int(target_member_id),
                "target_user_id": target_user_id,
                "previous_owner_ids": previous_owner_ids,
                "actor_user_id": int(actor_user_id),
                "actor_is_platform_admin": bool(actor_is_platform_admin),
            },
        )
        op_id = int(op.id)

    with run_in_transaction(db):
        permission_version = apply_transfer_owner_tenant(
            db,
            tenant_id=tenant_id,
            target_member_id=target_member_id,
            target_user_id=target_user_id,
            previous_owner_ids=previous_owner_ids,
            actor_user_id=actor_user_id,
            actor_is_platform_admin=actor_is_platform_admin,
        )
    with run_in_transaction(center):
        complete_cross_db_op(center, op_id)

    return {
        "tenant_id": str(tenant_id),
        "owner_member_id": str(target_member_id),
        "owner_user_id": str(target_user_id),
        "previous_owner_member_ids": [str(item) for item in previous_owner_ids],
        "permission_version": permission_version,
    }
