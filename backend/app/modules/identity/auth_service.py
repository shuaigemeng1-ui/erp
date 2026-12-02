"""身份认证、固定契约与账号基础服务。"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.core.auth import AuthenticatedUser, TenantAccessInfo
from app.core.context import TenantDbRoute
from app.core.errors import AppError, ErrorCode
from app.core.security import (
    hash_password,
    sha256_hex,
    utc_now,
    validate_password_strength,
    verify_password,
)
from app.modules.identity import rate_limit
from app.modules.identity import repository as repo
from app.modules.identity.constants import (
    PLATFORM_ROLE_ADMIN,
    PLATFORM_ROLE_OPS,
    UserStatus,
)
from app.modules.identity.models_center import User
from app.shared.formatting import normalize_email

logger = logging.getLogger(__name__)


def _svc():
    from app.modules.identity import service

    return service


# --------------------------------------------------------------------------- 输入结构
@dataclass(frozen=True, slots=True)
class ScopeChoice:
    """一个数据范围选择。"""

    scope_type: str
    scope_ids: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class RoleBindingChoice:
    """一条角色绑定：角色 + 数据范围（空范围代表没有授权，会被拒绝）。"""

    role_id: int
    scopes: tuple[ScopeChoice, ...] = ()


# --------------------------------------------------------------------------- 通用工具
@contextmanager
def run_in_transaction(db: Session) -> Iterator[Session]:
    """Service 事务边界：成功提交，失败回滚。"""
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise


def user_payload(
    user: User,
    *,
    is_platform_admin: bool,
    platform_roles: Sequence[str] = (),
) -> dict[str, Any]:
    """``/me`` 与登录响应中的用户结构。"""
    roles = list(platform_roles) if platform_roles else ([PLATFORM_ROLE_ADMIN] if is_platform_admin else [])
    return {
        "id": str(user.id),
        "email": user.email,
        "display_name": user.display_name,
        "status": user.status,
        "is_platform_admin": is_platform_admin,
        "platform_roles": roles,
        "is_platform_ops": PLATFORM_ROLE_OPS in roles,
        "locale": user.locale,
    }


def _token_hash(token: str) -> str:
    return sha256_hex(token)


# --------------------------------------------------------------------------- 固定契约
def load_authenticated_user(center: Session, user_id: int) -> AuthenticatedUser | None:
    """加载登录用户（含平台角色）。用户不存在返回 ``None``。"""
    user = repo.get_user(center, user_id)
    if user is None:
        return None
    roles = platform_roles(center, user_id)
    return AuthenticatedUser(
        user_id=int(user.id),
        email=user.email,
        display_name=user.display_name,
        status=user.status,
        is_platform_admin=PLATFORM_ROLE_ADMIN in roles,
        platform_roles=roles,
        is_platform_ops=PLATFORM_ROLE_OPS in roles,
        locale=user.locale or "zh-CN",
    )


def load_tenant_access(center: Session, tenant_id: int, user_id: int) -> TenantAccessInfo | None:
    """校验用户与租户成员关系；租户或成员关系不存在返回 ``None``。

    成员关系不存在与租户不存在返回同一结果，避免通过接口探测其他租户。
    """
    tenant = repo.get_tenant(center, tenant_id)
    if tenant is None:
        return None
    membership = repo.get_membership(center, tenant_id, user_id)
    if membership is None:
        return None
    return TenantAccessInfo(
        tenant_id=int(tenant.id),
        tenant_code=tenant.code,
        tenant_name=tenant.name,
        tenant_status=tenant.status,
        timezone=tenant.timezone or "Asia/Shanghai",
        member_id=int(membership.id),
        member_status=membership.status,
        role_summary=(),
        member_no=int(membership.member_no),
    )


def load_tenant_db_route(center: Session, tenant_id: int) -> TenantDbRoute | None:
    """从中心库受控映射读取租户库连接信息（含加密凭据解密）。"""
    from app.core.security import decrypt_secret

    database = repo.get_tenant_database(center, tenant_id)
    if database is None or database.status != "ready":
        return None
    try:
        password = decrypt_secret(database.password_cipher)
    except Exception as exc:  # noqa: BLE001 - 密钥轮换或密文损坏统一按不可用处理
        logger.error("租户库凭据解密失败 tenant=%s: %s", tenant_id, exc)
        raise AppError(ErrorCode.TENANT_DATABASE_UNAVAILABLE, "租户数据库凭据不可用") from exc
    return TenantDbRoute(
        tenant_id=int(database.tenant_id),
        host=database.host,
        port=int(database.port),
        database=database.database_name,
        username=database.username,
        password=password,
        credentials_version=int(database.credentials_version or 1),
    )


def platform_roles(center: Session, user_id: int) -> tuple[str, ...]:
    """返回用户拥有的平台侧角色编码列表（platform_admin / platform_ops）。"""
    return tuple(repo.platform_role_codes(center, user_id))


def is_platform_admin(center: Session, user_id: int) -> bool:
    """是否拥有平台管理员角色。"""
    return PLATFORM_ROLE_ADMIN in platform_roles(center, user_id)


def is_platform_ops(center: Session, user_id: int) -> bool:
    """是否拥有平台运维只读/可观测性角色。"""
    return PLATFORM_ROLE_OPS in platform_roles(center, user_id)


def verify_step_up_password(
    center: Session, user_id: int, password: str, *, ip: str = ""
) -> User:
    """高危运维操作二次密码认证；复用登录失败限流保护。"""
    user = repo.get_user(center, user_id)
    if user is None or user.status != UserStatus.ACTIVE.value:
        raise AppError(ErrorCode.AUTH_ACCOUNT_DISABLED)
    normalized = normalize_email(user.email)
    rate_limit.ensure_login_allowed(normalized, ip)
    if not user.password_hash or not verify_password(password, user.password_hash):
        rate_limit.record_login_failure(normalized, ip)
        raise AppError(ErrorCode.AUTH_INVALID_CREDENTIALS, "当前密码不正确")
    rate_limit.clear_login_failures(normalized, ip)
    return user


# --------------------------------------------------------------------------- 登录
def authenticate(center: Session, email: str, password: str, *, ip: str = "") -> User:
    """校验邮箱与密码；失败抛 ``AUTH_INVALID_CREDENTIALS``，停用抛 ``AUTH_ACCOUNT_DISABLED``。

    连续失败达到阈值（同一邮箱 + IP，15 分钟内 5 次）抛 ``AUTH_RATE_LIMITED``；
    成功登录清零计数。限流组件故障时降级放行。
    """
    normalized = normalize_email(email)
    rate_limit.ensure_login_allowed(normalized, ip)
    user = repo.get_user_by_email(center, normalized)
    if user is None or not user.password_hash or not verify_password(password, user.password_hash):
        rate_limit.record_login_failure(normalized, ip)
        raise AppError(ErrorCode.AUTH_INVALID_CREDENTIALS)
    if user.status != UserStatus.ACTIVE.value:
        raise AppError(ErrorCode.AUTH_ACCOUNT_DISABLED)
    rate_limit.clear_login_failures(normalized, ip)
    return user


def record_login(center: Session, user: User) -> None:
    """记录最近登录时间（会话由 core.redis 维护，不在这里处理）。"""
    with run_in_transaction(center):
        user.last_login_at = utc_now()
        center.add(user)


def change_password(center: Session, user_id: int, current_password: str, new_password: str) -> None:
    """修改密码：校验原密码、强度，成功后撤销该用户全部会话。"""
    user = repo.get_user(center, user_id)
    if user is None:
        raise AppError(ErrorCode.AUTH_SESSION_REQUIRED)
    if not user.password_hash or not verify_password(current_password, user.password_hash):
        raise AppError(ErrorCode.AUTH_INVALID_CREDENTIALS, "当前密码不正确")
    validate_password_strength(new_password)
    with run_in_transaction(center):
        user.password_hash = hash_password(new_password)
        center.add(user)
    _svc().revoke_user_sessions(int(user.id))


def list_user_tenants(center: Session, user_id: int) -> list[dict[str, Any]]:
    """当前账号可访问的租户基础信息（仅查询中心库，不逐租户开池）。

    ``roles`` 字段保持空数组以兼容既定响应结构与前端渲染。
    """
    result: list[dict[str, Any]] = []
    for membership, tenant in repo.list_user_memberships(center, user_id):
        result.append(
            {
                "id": str(tenant.id),
                "code": tenant.code,
                "name": tenant.name,
                "status": tenant.status,
                "timezone": tenant.timezone,
                "member_status": membership.status,
                "member_no": str(membership.member_no),
                "is_owner": bool(membership.is_owner),
                "roles": [],
            }
        )
    return result
