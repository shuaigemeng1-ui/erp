"""角色管理、预置角色初始化、启动数据与平台租户载荷组装服务。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.access import EffectivePermissions
from app.core.context import TenantContext
from app.core.errors import AppError, ErrorCode
from app.core.permissions import ALL_PERMISSIONS, PREDEFINED_ROLE_PERMISSIONS
from app.core.security import utc_now
from app.modules.access.service import (
    AccessSnapshot,
    assert_can_grant,
    assert_can_manage_permissions,
    build_grants,
    bump_permission_version,
    feature_flag_map,
)
from app.modules.audit.service import record as record_audit
from app.modules.identity import repository as repo
from app.modules.identity.auth_service import run_in_transaction
from app.modules.identity.binding_service import member_bindings_payload
from app.modules.identity.invitation_service import (
    invitation_payload,
    latest_owner_invitation,
)
from app.modules.identity.models_center import ProvisioningJob, Tenant, TenantDatabase
from app.modules.identity.models_tenant import MemberRole, Role, RolePermission
from app.shared.formatting import iso_utc

_ROLE_NAMES: dict[str, str] = {
    "owner": "所有者",
    "admin": "管理员",
    "catalog_operator": "商品运营",
    "order_operator": "订单运营",
    "stock_operator": "库存操作员",
    "readonly": "只读",
}

_ROLE_DESCRIPTIONS: dict[str, str] = {
    "owner": "租户负责人，拥有全部权限，不可删除与停用",
    "admin": "租户管理员，拥有全部权限",
    "catalog_operator": "维护商品、SKU 与平台商品映射",
    "order_operator": "同步订单并推送库存",
    "stock_operator": "调整库存与推送库存",
    "readonly": "只读查看租户数据",
}


def list_roles(db: Session, tenant_id: int) -> list[dict[str, Any]]:
    roles = repo.list_roles(db, tenant_id, include_disabled=True)
    permissions_map = repo.role_permission_map(db, tenant_id, [int(role.id) for role in roles])
    return [
        {
            "id": str(role.id),
            "code": role.code,
            "name": role.name,
            "description": role.description,
            "is_system": bool(role.is_system),
            "copied_from_role_id": str(role.copied_from_role_id) if role.copied_from_role_id else None,
            "status": role.status,
            "permissions": permissions_map.get(int(role.id), []),
        }
        for role in roles
    ]


def _validate_permission_codes(permissions: list[str]) -> list[str]:
    normalized = sorted({str(item).strip() for item in permissions if str(item).strip()})
    unknown = [item for item in normalized if item not in ALL_PERMISSIONS]
    if unknown:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "存在未知权限编码",
            details={"permissions": unknown},
        )
    return normalized


def create_role(
    db: Session,
    *,
    tenant_id: int,
    code: str,
    name: str,
    description: str = "",
    permissions: list[str],
    copy_from_role_id: int | None,
    actor_id: int,
    actor_effective: EffectivePermissions,
) -> dict[str, Any]:
    """创建角色；可复制现有角色权限；校验编码唯一与防提权。"""
    normalized_code = (code or "").strip()
    if not normalized_code or len(normalized_code) > 64:
        raise AppError(ErrorCode.VALIDATION_ERROR, "角色编码不能为空且不超过 64 个字符")
    if repo.get_role_by_code(db, tenant_id, normalized_code) is not None:
        raise AppError(ErrorCode.CONFLICT, "角色编码已存在")
    codes = _validate_permission_codes(permissions)
    if copy_from_role_id is not None:
        source = repo.get_role(db, tenant_id, copy_from_role_id)
        if source is None:
            raise AppError(ErrorCode.NOT_FOUND, "复制来源角色不存在")
        copied_codes = repo.role_permission_map(db, tenant_id, [copy_from_role_id]).get(copy_from_role_id, [])
        codes = _validate_permission_codes(codes + copied_codes) if codes else copied_codes
    assert_can_manage_permissions(actor_effective, set(codes))
    with run_in_transaction(db):
        role = Role(
            tenant_id=tenant_id,
            code=normalized_code,
            name=(name or normalized_code)[:64],
            description=description or "",
            is_system=False,
            copied_from_role_id=copy_from_role_id,
            status="active",
        )
        db.add(role)
        db.flush()
        for permission_code in codes:
            db.add(
                RolePermission(
                    tenant_id=tenant_id,
                    role_id=int(role.id),
                    permission_code=permission_code,
                )
            )
        bump_permission_version(db, tenant_id)
        record_audit(
            db,
            tenant_id=tenant_id,
            action="role.create",
            resource_type="role",
            resource_id=int(role.id),
            actor_id=actor_id,
            summary=f"创建角色：{role.name}",
            payload={"code": role.code, "permissions": codes},
        )
        return {
            "id": str(role.id),
            "code": role.code,
            "name": role.name,
            "description": role.description,
            "is_system": bool(role.is_system),
            "copied_from_role_id": str(role.copied_from_role_id) if role.copied_from_role_id else None,
            "status": role.status,
            "permissions": codes,
        }


def update_role(
    db: Session,
    *,
    tenant_id: int,
    role_id: int,
    name: str | None = None,
    description: str | None = None,
    permissions: list[str] | None = None,
    actor_id: int,
    actor_effective: EffectivePermissions,
) -> dict[str, Any]:
    """修改角色名称 / 说明 / 权限；权限变更后递增版本。"""
    role = (
        db.execute(
            select(Role)
            .where(Role.tenant_id == tenant_id, Role.id == role_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        .scalar_one_or_none()
    )
    if role is None:
        raise AppError(ErrorCode.NOT_FOUND, "角色不存在")
    codes: list[str] | None = None
    if permissions is not None:
        codes = _validate_permission_codes(permissions)
        current = repo.role_permission_map(db, tenant_id, [role_id], lock=True).get(role_id, [])
        if role.code == "owner" and set(codes) != set(current):
            raise AppError(ErrorCode.CONFLICT, "所有者角色权限不能修改")
        added = set(codes) - set(current)
        assert_can_manage_permissions(actor_effective, added)
        if added:
            # 修改角色会立即影响全部既有绑定；校验每条绑定，而非只比较权限编码。
            from app.modules.access.models_tenant import RoleBindingScope

            bindings = list(
                db.execute(
                    select(MemberRole.id, MemberRole.role_id)
                    .where(
                        MemberRole.tenant_id == tenant_id,
                        MemberRole.role_id == role_id,
                    )
                    .with_for_update()
                ).all()
            )
            scopes: dict[int, list[tuple[str, int]]] = {}
            if bindings:
                for binding_id, scope_type, scope_id in db.execute(
                    select(
                        RoleBindingScope.member_role_id,
                        RoleBindingScope.scope_type,
                        RoleBindingScope.scope_id,
                    ).where(
                        RoleBindingScope.tenant_id == tenant_id,
                        RoleBindingScope.member_role_id.in_([row[0] for row in bindings]),
                    )
                ).all():
                    scopes.setdefault(int(binding_id), []).append((str(scope_type), int(scope_id)))
            grants = build_grants(bindings, {role_id: added}, scopes)
            assert_can_grant(actor_effective, EffectivePermissions(grants=grants))
    with run_in_transaction(db):
        if name is not None:
            if not name.strip():
                raise AppError(ErrorCode.VALIDATION_ERROR, "角色名称不能为空")
            role.name = name.strip()[:64]
        if description is not None:
            role.description = description[:255]
        db.add(role)
        if codes is not None:
            db.execute(
                delete(RolePermission).where(
                    RolePermission.tenant_id == tenant_id,
                    RolePermission.role_id == role_id,
                )
            )
            db.flush()
            for permission_code in codes:
                db.add(
                    RolePermission(
                        tenant_id=tenant_id,
                        role_id=role_id,
                        permission_code=permission_code,
                    )
                )
            bump_permission_version(db, tenant_id)
        record_audit(
            db,
            tenant_id=tenant_id,
            action="role.update",
            resource_type="role",
            resource_id=role_id,
            actor_id=actor_id,
            summary=f"修改角色：{role.name}",
            payload={"permissions": codes if codes is not None else "unchanged"},
        )
    return {
        "id": str(role.id),
        "code": role.code,
        "name": role.name,
        "description": role.description,
        "is_system": bool(role.is_system),
        "copied_from_role_id": str(role.copied_from_role_id) if role.copied_from_role_id else None,
        "status": role.status,
        "permissions": repo.role_permission_map(db, tenant_id, [role_id]).get(role_id, []),
    }


def delete_role(
    db: Session,
    *,
    tenant_id: int,
    role_id: int,
    actor_id: int,
) -> None:
    """删除角色：系统预置角色或仍被绑定的角色返回 409。"""
    role = repo.get_role(db, tenant_id, role_id)
    if role is None:
        raise AppError(ErrorCode.NOT_FOUND, "角色不存在")
    if role.is_system:
        raise AppError(ErrorCode.CONFLICT, "系统预置角色不可删除，请复制后修改")
    if repo.count_role_bindings(db, tenant_id, role_id) > 0:
        raise AppError(ErrorCode.CONFLICT, "角色仍被成员使用，无法删除")
    with run_in_transaction(db):
        db.execute(
            delete(RolePermission).where(
                RolePermission.tenant_id == tenant_id,
                RolePermission.role_id == role_id,
            )
        )
        db.delete(role)
        db.flush()
        bump_permission_version(db, tenant_id)
        record_audit(
            db,
            tenant_id=tenant_id,
            action="role.delete",
            resource_type="role",
            resource_id=role_id,
            actor_id=actor_id,
            summary=f"删除角色：{role.name}",
            payload={"code": role.code},
        )


def seed_predefined_roles(
    db: Session, tenant_id: int, *, created_by: int | None = None
) -> dict[str, Role]:
    """写入预置角色与权限（幂等，用于开通流程与测试）。"""
    existing = {role.code: role for role in repo.list_roles(db, tenant_id, include_disabled=True)}
    for code, permission_codes in PREDEFINED_ROLE_PERMISSIONS.items():
        role = existing.get(code)
        if role is None:
            role = Role(
                tenant_id=tenant_id,
                code=code,
                name=_ROLE_NAMES.get(code, code),
                description=_ROLE_DESCRIPTIONS.get(code, ""),
                is_system=True,
                copied_from_role_id=None,
                status="active",
            )
            db.add(role)
            db.flush()
            existing[code] = role
        current = set(repo.role_permission_map(db, tenant_id, [int(role.id)]).get(int(role.id), []))
        missing = sorted(set(permission_codes) - current)
        for permission_code in missing:
            db.add(
                RolePermission(
                    tenant_id=tenant_id,
                    role_id=int(role.id),
                    permission_code=permission_code,
                )
            )
        db.flush()
    return existing


def bootstrap_payload(
    db: Session,
    context: TenantContext,
    snapshot: AccessSnapshot,
) -> dict[str, Any]:
    """租户启动数据：当前租户、成员角色与绑定、有效权限、功能开关、权限版本。"""
    member = member_bindings_payload(db, context.tenant_id, context.member_id)
    return {
        "tenant": {
            "id": str(context.tenant_id),
            "code": context.tenant_code,
            "name": context.tenant_name,
            "status": context.tenant_status,
            "timezone": context.timezone,
        },
        "member": {
            "id": str(context.member_id),
            "member_no": str(context.member_no) if context.member_no is not None else None,
            "roles": member["roles"],
            "bindings": member["bindings"],
        },
        "permissions": sorted(snapshot.effective.permissions),
        "feature_flags": feature_flag_map(snapshot.feature_flags),
        "permission_version": snapshot.permission_version,
        "server_time": iso_utc(utc_now()),
    }


def tenant_detail_payload(center: Session, tenant: Tenant) -> dict[str, Any]:
    """平台租户详情：基础信息 + 数据库状态 + 开通步骤 + 负责人 + 负责人邀请摘要。"""
    database = repo.get_tenant_database(center, int(tenant.id))
    owner_email = ""
    if tenant.owner_user_id:
        owner = repo.get_user(center, int(tenant.owner_user_id))
        owner_email = owner.email if owner else ""
    jobs = repo.list_provisioning_jobs(center, int(tenant.id))
    owner_invitation = latest_owner_invitation(center, tenant)
    return {
        "id": str(tenant.id),
        "code": tenant.code,
        "name": tenant.name,
        "status": tenant.status,
        "timezone": tenant.timezone,
        "plan_id": str(tenant.plan_id) if tenant.plan_id else None,
        "owner_user_id": str(tenant.owner_user_id) if tenant.owner_user_id else None,
        "owner_email": owner_email,
        "suspended_at": iso_utc(tenant.suspended_at),
        "suspended_reason": tenant.suspended_reason,
        "created_at": iso_utc(tenant.created_at),
        # 负责人邀请摘要：不含 token（明文令牌只在重新签发接口返回一次）
        "owner_invitation": invitation_payload(owner_invitation) if owner_invitation else None,
        "database": (
            {
                "host": database.host,
                "port": database.port,
                "database_name": database.database_name,
                "username": database.username,
                "credentials_version": database.credentials_version,
                "schema_version": database.schema_version,
                "status": database.status,
                "last_migrated_at": iso_utc(database.last_migrated_at),
            }
            if database is not None
            else None
        ),
        "provisioning": [
            {
                "id": str(job.id),
                "step": job.step,
                "status": job.status,
                "attempts": job.attempts,
                "error_message": job.error_message,
                "started_at": iso_utc(job.started_at),
                "finished_at": iso_utc(job.finished_at),
            }
            for job in jobs
        ],
    }


def _tenant_list_row_payload(
    tenant: Tenant, database: TenantDatabase | None, jobs: list[ProvisioningJob]
) -> dict[str, Any]:
    failed = next((job for job in jobs if job.status == "failed"), None)
    return {
        "id": str(tenant.id),
        "code": tenant.code,
        "name": tenant.name,
        "status": tenant.status,
        "timezone": tenant.timezone,
        "plan_id": str(tenant.plan_id) if tenant.plan_id else None,
        "database_status": database.status if database is not None else None,
        "provisioning_status": jobs[-1].status if jobs else None,
        "provisioning_error": failed.error_message if failed is not None else None,
        "created_at": iso_utc(tenant.created_at),
    }


def tenant_list_payload(center: Session, tenant: Tenant) -> dict[str, Any]:
    """平台租户列表行。"""
    database = repo.get_tenant_database(center, int(tenant.id))
    jobs = repo.list_provisioning_jobs(center, int(tenant.id))
    return _tenant_list_row_payload(tenant, database, jobs)


def tenant_list_payloads(center: Session, tenants: Sequence[Tenant]) -> list[dict[str, Any]]:
    """平台租户列表批量组装（避免逐租户查询数据库路由与开通任务）。"""
    if not tenants:
        return []
    tenant_ids = [int(tenant.id) for tenant in tenants]
    databases = repo.get_tenant_databases_by_tenant_ids(center, tenant_ids)
    jobs_by_tenant = repo.list_provisioning_jobs_by_tenant_ids(center, tenant_ids)
    return [
        _tenant_list_row_payload(
            tenant,
            databases.get(int(tenant.id)),
            jobs_by_tenant.get(int(tenant.id), []),
        )
        for tenant in tenants
    ]


def permission_codes_catalog() -> dict[str, Any]:
    """权限编码目录响应（分组 + 中文名）。"""
    from app.modules.identity.permission_catalog import catalogue

    return {"groups": catalogue(), "permissions": sorted(ALL_PERMISSIONS)}
