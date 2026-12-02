"""租户成员邀请、激活与负责人重签服务。"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.access import EffectivePermissions
from app.core.config import settings
from app.core.errors import AppError, ErrorCode
from app.core.security import (
    hash_password,
    random_token,
    utc_after,
    utc_now,
    validate_password_strength,
)
from app.modules.access.service import assert_can_grant, bump_permission_version
from app.modules.audit.service import record as record_audit
from app.modules.identity import repository as repo
from app.modules.identity.auth_service import (
    RoleBindingChoice,
    _token_hash,
    list_user_tenants,
    load_tenant_db_route,
    run_in_transaction,
)
from app.modules.identity.binding_service import (
    _bindings_from_json,
    _bindings_to_json,
    _effective_for_bindings,
    _owner_role,
    _validate_bindings,
)
from app.modules.identity.constants import (
    InvitationStatus,
    MembershipStatus,
    TenantStatus,
    UserStatus,
)
from app.modules.identity.models_center import (
    Tenant,
    TenantInvitation,
    TenantMembership,
    User,
)
from app.shared.formatting import iso_utc, normalize_email

logger = logging.getLogger(__name__)

INVITATION_ACTIVATION_PATH = "/activate/{token}"
OWNER_INVITATION_AUDIT_ACTION = "platform.tenant.owner_invitation"
RESEND_INVITATION_AUDIT_ACTION = "member.invitation.resend"


def _svc():
    from app.modules.identity import service

    return service


def _invitation_expired(invitation: TenantInvitation) -> bool:
    return invitation.expires_at <= utc_now()


def _load_invitation_by_token(center: Session, token: str) -> TenantInvitation:
    invitation = repo.get_invitation_by_token_hash(center, _token_hash(token))
    if invitation is None:
        raise AppError(ErrorCode.AUTH_TOKEN_INVALID)
    return invitation


def preview_invitation(center: Session, token: str) -> dict[str, Any]:
    """邀请信息预览：令牌无效 / 过期 / 已用返回对应错误码。"""
    invitation = _load_invitation_by_token(center, token)
    if invitation.status == InvitationStatus.ACCEPTED.value:
        raise AppError(ErrorCode.AUTH_TOKEN_USED)
    if invitation.status == InvitationStatus.REVOKED.value:
        raise AppError(ErrorCode.AUTH_TOKEN_INVALID)
    if invitation.status == InvitationStatus.EXPIRED.value or _invitation_expired(invitation):
        raise AppError(ErrorCode.AUTH_TOKEN_EXPIRED)
    tenant = repo.get_tenant(center, int(invitation.tenant_id))
    if tenant is None:
        raise AppError(ErrorCode.AUTH_TOKEN_INVALID)
    user = repo.get_user_by_email(center, normalize_email(invitation.email))
    return {
        "tenant_id": str(tenant.id),
        "tenant_name": tenant.name,
        "email": invitation.email,
        "status": invitation.status,
        "expires_at": iso_utc(invitation.expires_at),
        "requires_login": bool(user is not None and user.password_hash),
    }


def accept_invitation(
    center: Session,
    *,
    token: str,
    password: str = "",
    display_name: str = "",
    authenticated_user_id: int | None = None,
) -> tuple[User, list[dict[str, Any]]]:
    """已有账号必须以本人身份接受邀请；租户授权成功后才消费中心库令牌。"""
    try:
        return _accept_invitation_locked(
            center,
            token=token,
            password=password,
            display_name=display_name,
            authenticated_user_id=authenticated_user_id,
        )
    except Exception:
        center.rollback()
        raise


def apply_invitation_acceptance_tenant(
    db: Session,
    *,
    tenant_id: int,
    membership_id: int,
    user_id: int,
    user_email: str,
    bindings: list[RoleBindingChoice],
) -> None:
    """租户库阶段：幂等写入成员角色绑定、递增权限版本并记录审计。"""
    if bindings:
        validated = _validate_bindings(db, tenant_id, bindings)
        _svc()._write_bindings(
            db,
            tenant_id=tenant_id,
            member_id=membership_id,
            bindings=validated,
            assigned_by=None,
        )
    else:
        validated = []
        logger.info("成员 %s 接受邀请未预置角色绑定，保留既有绑定", membership_id)
    bump_permission_version(db, tenant_id)
    record_audit(
        db,
        tenant_id=tenant_id,
        action="member.invitation.accept",
        resource_type="member",
        resource_id=membership_id,
        actor_id=user_id,
        summary=f"接受邀请加入租户：{user_email}",
        payload={"roles": [binding.role_id for binding in validated]},
    )


def finalize_invitation_acceptance_center(
    center: Session,
    *,
    invitation_id: int,
    membership_id: int,
    user_id: int,
    password_hash: str | None = None,
) -> None:
    """中心库终态提交：补齐密码（若首次激活）、激活成员并消费邀请。"""
    if password_hash:
        user = center.get(User, user_id)
        if user is not None and not user.password_hash:
            user.password_hash = password_hash
            center.add(user)
    membership = center.get(TenantMembership, membership_id)
    if membership is not None:
        membership.status = MembershipStatus.ACTIVE.value
        membership.joined_at = membership.joined_at or utc_now()
        center.add(membership)
    invitation = center.get(TenantInvitation, invitation_id)
    if invitation is not None:
        invitation.status = InvitationStatus.ACCEPTED.value
        invitation.accepted_at = invitation.accepted_at or utc_now()
        invitation.accepted_user_id = int(user_id)
        center.add(invitation)


def _accept_invitation_locked(
    center: Session,
    *,
    token: str,
    password: str,
    display_name: str,
    authenticated_user_id: int | None,
) -> tuple[User, list[dict[str, Any]]]:
    from app.shared.cross_db_ops import (
        OP_ACCEPT_INVITATION,
        complete_cross_db_op,
        enqueue_cross_db_op,
        mark_cross_db_op_failed,
    )

    invitation = center.execute(
        select(TenantInvitation)
        .where(TenantInvitation.token_hash == _token_hash(token))
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if invitation is None:
        raise AppError(ErrorCode.AUTH_TOKEN_INVALID)
    if invitation.status == InvitationStatus.ACCEPTED.value:
        raise AppError(ErrorCode.AUTH_TOKEN_USED)
    if invitation.status == InvitationStatus.REVOKED.value:
        raise AppError(ErrorCode.AUTH_TOKEN_INVALID)
    if invitation.status == InvitationStatus.EXPIRED.value or _invitation_expired(invitation):
        with run_in_transaction(center):
            invitation.status = InvitationStatus.EXPIRED.value
            center.add(invitation)
        raise AppError(ErrorCode.AUTH_TOKEN_EXPIRED)

    tenant = repo.get_tenant(center, int(invitation.tenant_id))
    if tenant is None:
        raise AppError(ErrorCode.AUTH_TOKEN_INVALID)
    if tenant.status != TenantStatus.ACTIVE.value:
        # 租户尚未开通完成时不允许激活，避免半开通状态产生可用账号
        raise AppError(ErrorCode.TENANT_NOT_ACTIVE)

    email = normalize_email(invitation.email)
    user = center.execute(
        select(User)
        .where(User.email == email)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if user is not None and user.status != UserStatus.ACTIVE.value:
        raise AppError(ErrorCode.AUTH_ACCOUNT_DISABLED)
    pending_password_hash: str | None = None
    if user is not None and user.password_hash:
        if authenticated_user_id is None:
            raise AppError(ErrorCode.AUTH_SESSION_REQUIRED, "请先登录受邀账号后接受邀请")
        if authenticated_user_id != int(user.id):
            raise AppError(ErrorCode.PERMISSION_DENIED, "请使用受邀邮箱对应的账号接受邀请")
    else:
        validate_password_strength(password)
        if authenticated_user_id is not None:
            raise AppError(ErrorCode.CONFLICT, "请退出当前账号后激活新账号")
        pending_password_hash = hash_password(password)
    bindings = _bindings_from_json(invitation.role_ids)
    route = load_tenant_db_route(center, int(tenant.id))
    if route is None:
        raise AppError(ErrorCode.TENANT_DATABASE_UNAVAILABLE)

    # 阶段一（中心库提交并释放行锁）：预登记账号（密码延后至阶段三租户授权完成后写入）与未激活成员。
    with run_in_transaction(center):
        if user is None:
            user = User(
                email=email,
                password_hash=None,
                display_name=(display_name or email.split("@")[0])[:100],
                status=UserStatus.ACTIVE.value,
                locale="zh-CN",
            )
            center.add(user)
            center.flush()
        else:
            if display_name and not user.display_name:
                user.display_name = display_name[:100]
                center.add(user)

        membership = repo.get_membership(center, int(tenant.id), int(user.id))
        if membership is None:
            from app.shared.quotas import ensure_member_capacity

            ensure_member_capacity(center, int(tenant.id), int(user.id))
            membership = TenantMembership(
                tenant_id=int(tenant.id),
                user_id=int(user.id),
                member_no=repo.allocate_member_no(center, int(tenant.id)),
                status=MembershipStatus.INVITED.value,
                is_owner=False,
                joined_at=utc_now(),
            )
            center.add(membership)
            center.flush()
        elif membership.status == MembershipStatus.ACTIVE.value:
            raise AppError(ErrorCode.CONFLICT, "该账号已经是租户成员")

        op = enqueue_cross_db_op(
            center,
            op_type=OP_ACCEPT_INVITATION,
            tenant_id=int(tenant.id),
            resource_key=f"inv:{invitation.id}",
            payload_json={
                "invitation_id": int(invitation.id),
                "membership_id": int(membership.id),
                "user_id": int(user.id),
                "email": user.email,
                "bindings": _bindings_to_json(bindings),
            },
        )
        op_id = int(op.id)
        membership_id = int(membership.id)
        user_id = int(user.id)
        invitation_id = int(invitation.id)

    # 阶段二（独立租户库事务，不再嵌套在中心库事务锁内）
    try:
        with _svc().tenant_session(route) as db, run_in_transaction(db):
            apply_invitation_acceptance_tenant(
                db,
                tenant_id=int(tenant.id),
                membership_id=membership_id,
                user_id=user_id,
                user_email=user.email,
                bindings=bindings,
            )
    except Exception as exc:
        with run_in_transaction(center):
            mark_cross_db_op_failed(center, op_id, error=str(exc))
        raise

    # 阶段三（中心库终态提交：补写密码并消费邀请）
    with run_in_transaction(center):
        finalize_invitation_acceptance_center(
            center,
            invitation_id=invitation_id,
            membership_id=membership_id,
            user_id=user_id,
            password_hash=pending_password_hash,
        )
        complete_cross_db_op(center, op_id)

    user = center.get(User, user_id) or user
    return user, list_user_tenants(center, user_id)


def create_member_invitation(
    center: Session,
    db: Session,
    *,
    tenant_id: int,
    email: str,
    bindings: list[RoleBindingChoice],
    actor_id: int,
    actor_effective: EffectivePermissions,
) -> dict[str, Any]:
    """邀请成员：校验角色与范围、防提权，令牌只返回一次且库中只存摘要。"""
    normalized = normalize_email(email)
    if not normalized or "@" not in normalized:
        raise AppError(ErrorCode.VALIDATION_ERROR, "邮箱格式不正确")
    validated = _validate_bindings(db, tenant_id, bindings)
    requested = _effective_for_bindings(db, tenant_id, validated)
    assert_can_grant(actor_effective, requested)

    with run_in_transaction(center):
        # 旧邀请全部置为撤销，保证同一邮箱同时只有一个可用邀请
        for stale in repo.list_pending_invitations(center, tenant_id, normalized):
            stale.status = InvitationStatus.REVOKED.value
            center.add(stale)
        user = repo.get_user_by_email(center, normalized)
        if user is None:
            user = User(
                email=normalized,
                password_hash=None,
                display_name=normalized.split("@")[0][:100],
                status=UserStatus.ACTIVE.value,
                locale="zh-CN",
            )
            center.add(user)
            center.flush()
        membership = repo.get_membership(center, tenant_id, int(user.id))
        from app.shared.quotas import ensure_member_capacity

        ensure_member_capacity(center, tenant_id, int(user.id))
        if membership is None:
            membership = TenantMembership(
                tenant_id=tenant_id,
                user_id=int(user.id),
                member_no=repo.allocate_member_no(center, tenant_id),
                status=MembershipStatus.INVITED.value,
                is_owner=False,
            )
            center.add(membership)
            center.flush()
        elif membership.status == MembershipStatus.ACTIVE.value:
            raise AppError(ErrorCode.CONFLICT, "该用户已是租户成员")
        else:
            membership.status = MembershipStatus.INVITED.value
            center.add(membership)

        token = random_token()
        invitation = TenantInvitation(
            tenant_id=tenant_id,
            email=normalized,
            token_hash=_token_hash(token),
            role_ids=_bindings_to_json(validated),
            status=InvitationStatus.PENDING.value,
            expires_at=utc_after(settings.invitation_ttl_seconds),
            invited_by=actor_id,
        )
        center.add(invitation)
        center.flush()
        invitation_id = int(invitation.id)
        expires_at = invitation.expires_at

    with run_in_transaction(db):
        record_audit(
            db,
            tenant_id=tenant_id,
            action="member.invite",
            resource_type="member",
            resource_id=invitation_id,
            actor_id=actor_id,
            summary=f"邀请成员：{normalized}",
            payload={"roles": [item.role_id for item in validated]},
        )
        bump_permission_version(db, tenant_id)
    return {
        "invitation_id": str(invitation_id),
        "email": normalized,
        "expires_at": iso_utc(expires_at),
        # 首版没有邮件通道：只在本响应返回一次原文，库中仅存摘要
        "invitation_token": token,
    }


def invitation_url(token: str) -> str:
    """激活链接路径（前端路由 ``/activate/{token}``，绝对地址由部署域名拼接）。"""
    return INVITATION_ACTIVATION_PATH.format(token=token)


def invitation_payload(
    invitation: TenantInvitation, *, token: str | None = None
) -> dict[str, Any]:
    """邀请响应结构。

    只有轮换 / 新建令牌的那一次响应携带明文 ``token`` 与 ``invitation_url``；
    详情类接口不得调用本函数的 token 分支（库中只存 SHA-256 摘要）。
    """
    payload: dict[str, Any] = {
        "invitation_id": str(invitation.id),
        "email": invitation.email,
        "status": invitation.status,
        "expires_at": iso_utc(invitation.expires_at),
        "invited_at": iso_utc(invitation.created_at),
    }
    if token:
        payload["token"] = token
        payload["invitation_url"] = invitation_url(token)
    return payload


def _owner_email(center: Session, tenant: Tenant) -> str:
    if not tenant.owner_user_id:
        return ""
    owner = repo.get_user(center, int(tenant.owner_user_id))
    return owner.email if owner is not None else ""


def latest_owner_invitation(center: Session, tenant: Tenant) -> TenantInvitation | None:
    """租户负责人最近一条邀请（不限状态，供详情展示）。"""
    email = _owner_email(center, tenant)
    if not email:
        return None
    return repo.get_latest_invitation(center, int(tenant.id), email)


def _owner_role_bindings_json(db: Session, tenant_id: int) -> list[dict[str, Any]]:
    """负责人邀请预置的角色与数据范围（owner 角色 + 全部范围）。"""
    owner_role = _owner_role(db, tenant_id)
    if owner_role is None:
        raise AppError(ErrorCode.CONFLICT, "租户缺少所有者角色，请先完成租户开通")
    return [
        {
            "role_id": int(owner_role.id),
            "scopes": [{"scope_type": "all", "scope_ids": []}],
        }
    ]


def issue_owner_invitation(
    center: Session, tenant_id: int, *, actor_user_id: int | None = None
) -> dict[str, Any]:
    """重新签发租户负责人邀请（平台管理员，无邮件通道时由管理员手工交付链接）。

    * 旧 pending 邀请全部置 ``revoked``（保证同一邮箱只有一个可用令牌）；
    * 令牌只存 SHA-256 摘要，明文只在本次响应返回一次；
    * 负责人已激活时返回 ``409``，避免通过邀请重置既有账号。
    """
    from app.core.config import settings as app_settings

    tenant = repo.get_tenant(center, tenant_id)
    if tenant is None:
        raise AppError(ErrorCode.TENANT_NOT_FOUND)
    if tenant.status != TenantStatus.ACTIVE.value:
        raise AppError(ErrorCode.TENANT_NOT_ACTIVE, "租户尚未开通完成，无法签发负责人邀请")
    email = _owner_email(center, tenant)
    if not email:
        raise AppError(ErrorCode.CONFLICT, "租户缺少负责人，无法签发邀请")
    membership = repo.get_membership(center, tenant_id, int(tenant.owner_user_id or 0))
    if membership is None:
        raise AppError(ErrorCode.CONFLICT, "负责人成员关系不存在，无法签发邀请")
    if membership.status == MembershipStatus.ACTIVE.value:
        raise AppError(ErrorCode.CONFLICT, "负责人已激活，无需重新邀请")

    route = load_tenant_db_route(center, tenant_id)
    if route is None:
        raise AppError(ErrorCode.TENANT_DATABASE_UNAVAILABLE, "租户数据库不可用，无法签发邀请")
    with _svc().tenant_session(route) as db:
        role_bindings_json = _owner_role_bindings_json(db, tenant_id)

    token = random_token()
    with run_in_transaction(center):
        for stale in repo.list_pending_invitations(center, tenant_id, email):
            stale.status = InvitationStatus.REVOKED.value
            center.add(stale)
        if membership.status != MembershipStatus.INVITED.value:
            membership.status = MembershipStatus.INVITED.value
            center.add(membership)
        invitation = TenantInvitation(
            tenant_id=tenant_id,
            email=email,
            token_hash=_token_hash(token),
            role_ids=role_bindings_json,
            status=InvitationStatus.PENDING.value,
            expires_at=utc_after(app_settings.invitation_ttl_seconds),
            invited_by=actor_user_id,
        )
        center.add(invitation)
        center.flush()
        payload = invitation_payload(invitation, token=token)
    payload["membership_id"] = str(membership.id)
    payload["member_no"] = str(membership.member_no)
    return payload


def apply_resend_invitation_tenant(
    db: Session,
    *,
    tenant_id: int,
    invitation_id: int,
    previous_invitation_id: int,
    email: str,
    actor_id: int,
) -> None:
    bump_permission_version(db, tenant_id)
    record_audit(
        db,
        tenant_id=tenant_id,
        action=RESEND_INVITATION_AUDIT_ACTION,
        resource_type="invitation",
        resource_id=invitation_id,
        actor_id=actor_id,
        summary=f"重新签发成员邀请：{email}",
        payload={"email": email, "previous_invitation_id": str(previous_invitation_id)},
    )


def resend_invitation(
    center: Session,
    db: Session,
    *,
    tenant_id: int,
    invitation_id: int,
    actor_id: int,
) -> dict[str, Any]:
    """重新签发租户成员邀请（member.invite）：先提交中心库并登记补偿，再同步租户库审计。"""
    from app.core.config import settings as app_settings
    from app.shared.cross_db_ops import (
        OP_RESEND_INVITATION_AUDIT,
        complete_cross_db_op,
        enqueue_cross_db_op,
    )

    token = random_token()
    with run_in_transaction(center):
        tenant = repo.get_tenant(center, tenant_id, lock=True)
        if tenant is None:
            raise AppError(ErrorCode.TENANT_NOT_FOUND)
        invitation = repo.get_invitation(center, tenant_id, invitation_id, lock=True)
        if invitation is None:
            raise AppError(ErrorCode.NOT_FOUND, "邀请不存在")
        if invitation.status == InvitationStatus.ACCEPTED.value:
            raise AppError(ErrorCode.CONFLICT, "邀请已被接受，不能重新签发")
        email = invitation.email
        role_bindings_json = invitation.role_ids or []
        for stale in repo.list_pending_invitations(center, tenant_id, email, lock=True):
            stale.status = InvitationStatus.REVOKED.value
            center.add(stale)
        new_invitation = TenantInvitation(
            tenant_id=tenant_id,
            email=email,
            token_hash=_token_hash(token),
            role_ids=role_bindings_json,
            status=InvitationStatus.PENDING.value,
            expires_at=utc_after(app_settings.invitation_ttl_seconds),
            invited_by=actor_id,
        )
        center.add(new_invitation)
        center.flush()
        payload = invitation_payload(new_invitation, token=token)
        op = enqueue_cross_db_op(
            center,
            op_type=OP_RESEND_INVITATION_AUDIT,
            tenant_id=tenant_id,
            resource_key=f"resend:{payload['invitation_id']}",
            payload_json={
                "invitation_id": int(payload["invitation_id"]),
                "previous_invitation_id": int(invitation_id),
                "email": email,
                "actor_id": int(actor_id),
            },
        )
        op_id = int(op.id)

    try:
        with run_in_transaction(db):
            apply_resend_invitation_tenant(
                db,
                tenant_id=tenant_id,
                invitation_id=int(payload["invitation_id"]),
                previous_invitation_id=int(invitation_id),
                email=email,
                actor_id=actor_id,
            )
        with run_in_transaction(center):
            complete_cross_db_op(center, op_id)
    except Exception:  # noqa: BLE001 - 中心库已生成一次性明文令牌，租户库审计交由补偿任务重试
        logger.warning(
            "重发邀请后同步租户审计失败，已交由后台补偿重试：tenant=%s inv=%s",
            tenant_id,
            payload["invitation_id"],
            exc_info=True,
        )
    return payload
