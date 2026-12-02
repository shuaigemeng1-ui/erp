"""FastAPI 依赖：会话、租户上下文、权限检查、数据库会话。

依赖顺序固定：请求中间件 -> 登录用户 -> 租户上下文（校验成员关系与租户状态）
-> 租户库会话 -> 权限依赖 -> 路由处理。
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator, Iterator
from contextlib import AbstractContextManager
from typing import Annotated

import anyio
from fastapi import Depends, Path, Request
from sqlalchemy.orm import Session

from app.core.auth import AuthenticatedUser, TenantAccessInfo, session_scope
from app.core.context import (
    TenantContext,
    TenantDbRoute,
    reset_tenant_context,
    set_tenant_context,
)
from app.core.errors import AppError, ErrorCode
from app.core.http import (  # noqa: F401 - 供各模块路由统一引用
    PageParams,
    PageResult,
    accepted,
    error_body,
    paged,
    success,
)
from app.db.session import center_session, tenant_session
from app.modules.access.service import (
    AccessSnapshot,
    load_access_snapshot,
)
from app.modules.identity.service import (
    load_authenticated_user,
    load_tenant_access,
    load_tenant_db_route,
)


# --------------------------------------------------------------------------- 中心库
def get_center_db() -> Iterator[Session]:
    with center_session() as session:
        yield session


CenterDb = Annotated[Session, Depends(get_center_db)]


# --------------------------------------------------------------------------- 登录用户
def current_user(request: Request, center: CenterDb) -> AuthenticatedUser:
    payload = getattr(request.state, "session_payload", None)
    if not payload:
        raise AppError(ErrorCode.AUTH_SESSION_REQUIRED)
    user = load_authenticated_user(center, int(payload["user_id"]))
    if user is None:
        raise AppError(ErrorCode.AUTH_SESSION_REQUIRED)
    if user.status != "active":
        raise AppError(ErrorCode.AUTH_ACCOUNT_DISABLED)
    request.state.current_user = user
    return user


CurrentUser = Annotated[AuthenticatedUser, Depends(current_user)]


def optional_user(request: Request, center: CenterDb) -> AuthenticatedUser | None:
    payload = getattr(request.state, "session_payload", None)
    if not payload:
        return None
    user = load_authenticated_user(center, int(payload["user_id"]))
    if user is None or user.status != "active":
        return None
    return user


OptionalUser = Annotated[AuthenticatedUser | None, Depends(optional_user)]


def platform_admin(request: Request, user: CurrentUser) -> AuthenticatedUser:
    if not user.is_platform_admin:
        raise AppError(ErrorCode.PLATFORM_PERMISSION_REQUIRED)
    scope = session_scope(getattr(request.state, "session_payload", None))
    if scope != "platform":
        raise AppError(
            ErrorCode.SCOPE_DENIED,
            "请使用平台管理登录入口重新登录后操作",
        )
    return user


PlatformAdmin = Annotated[AuthenticatedUser, Depends(platform_admin)]


def platform_viewer(request: Request, user: CurrentUser) -> AuthenticatedUser:
    """平台只读与运维监控权限：允许 ``platform_admin`` 与 ``platform_ops``。"""
    if not (user.is_platform_admin or user.is_platform_ops):
        raise AppError(ErrorCode.PLATFORM_PERMISSION_REQUIRED)
    scope = session_scope(getattr(request.state, "session_payload", None))
    if scope != "platform":
        raise AppError(
            ErrorCode.SCOPE_DENIED,
            "请使用平台管理登录入口重新登录后查看",
        )
    return user


PlatformViewer = Annotated[AuthenticatedUser, Depends(platform_viewer)]


# --------------------------------------------------------------------------- 租户上下文
def _load_center_access_and_route(
    tenant_id: int,
    user_id: int,
) -> tuple[TenantAccessInfo, TenantDbRoute]:
    with center_session() as center:
        access: TenantAccessInfo | None = load_tenant_access(center, tenant_id, user_id)
        if access is None:
            # 成员关系不存在与租户不存在返回同一结果，避免探测其他租户
            raise AppError(ErrorCode.TENANT_NOT_FOUND)
        if access.tenant_status in {"suspended", "provision_failed"}:
            raise AppError(ErrorCode.TENANT_SUSPENDED)
        if access.tenant_status != "active":
            raise AppError(ErrorCode.TENANT_NOT_ACTIVE)
        if access.member_status != "active":
            raise AppError(ErrorCode.MEMBER_DISABLED)
        route = load_tenant_db_route(center, tenant_id)
        if route is None:
            raise AppError(ErrorCode.TENANT_DATABASE_UNAVAILABLE)
        return access, route


async def tenant_context(
    request: Request,
    user: CurrentUser,
    tenant_id: int = Path(ge=1),
) -> AsyncIterator[TenantContext]:
    """构造不可变租户上下文并放入 ContextVar。

    必须是 **async 生成器依赖**：FastAPI 对同步生成器依赖会在不同线程上下文里
    执行 enter/exit，ContextVar 的 Token 无法跨上下文 reset，且设置的值不会传播到
    端点线程（历史缺陷）。async 生成器在事件循环同一任务上下文中运行，同步端点
    通过 ``anyio.to_thread.run_sync`` 复制上下文，能正确读到租户上下文。

    同步 SQLAlchemy Session 打开/关闭及中心库/快照查询通过
    ``anyio.to_thread.run_sync`` 下沉到工作线程，避免阻塞事件循环。
    """
    scope = session_scope(getattr(request.state, "session_payload", None))
    if scope != "tenant":
        raise AppError(
            ErrorCode.SCOPE_DENIED,
            "请使用租户登录入口重新登录后访问",
        )
    access, route = await anyio.to_thread.run_sync(
        _load_center_access_and_route,
        tenant_id,
        user.user_id,
    )

    cm: AbstractContextManager[Session] | None = None
    token = None
    try:
        def _open_tenant_db_and_snapshot() -> tuple[Session, AccessSnapshot]:
            nonlocal cm
            opened_cm = tenant_session(route)
            db = opened_cm.__enter__()
            try:
                snapshot = load_access_snapshot(db, tenant_id, access.member_id)
            except BaseException:
                opened_cm.__exit__(*sys.exc_info())
                raise
            cm = opened_cm
            return db, snapshot

        db, snapshot = await anyio.to_thread.run_sync(_open_tenant_db_and_snapshot)
        context = TenantContext(
            tenant_id=access.tenant_id,
            tenant_code=access.tenant_code,
            tenant_name=access.tenant_name,
            tenant_status=access.tenant_status,
            timezone=access.timezone,
            member_id=access.member_id,
            member_no=access.member_no,
            member_status=access.member_status,
            user_id=user.user_id,
            db_route=route,
            permission_version=snapshot.permission_version,
            permissions=snapshot.effective.permissions,
            scope_grants=snapshot.effective.grants,
            is_automation=False,
            actor_id=user.user_id,
            feature_flags=snapshot.feature_flags,
        )
        request.state.tenant_db = db
        request.state.tenant_access = access
        request.state.access_snapshot = snapshot
        token = set_tenant_context(context)
        yield context
    finally:
        if token is not None:
            reset_tenant_context(token)
        request.state.tenant_db = None
        if cm is not None:
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(cm.__exit__, None, None, None)


TenantCtx = Annotated[TenantContext, Depends(tenant_context)]


def get_tenant_db(request: Request) -> Session:
    db = getattr(request.state, "tenant_db", None)
    if db is None:
        raise AppError(ErrorCode.TENANT_CONTEXT_MISSING)
    return db


TenantDb = Annotated[Session, Depends(get_tenant_db)]


def access_snapshot(request: Request) -> AccessSnapshot:
    snapshot = getattr(request.state, "access_snapshot", None)
    if snapshot is None:
        raise AppError(ErrorCode.TENANT_CONTEXT_MISSING)
    return snapshot


AccessSnapshotDep = Annotated[AccessSnapshot, Depends(access_snapshot)]


# --------------------------------------------------------------------------- 权限
class RequirePermission:
    """路由级功能权限校验。数据范围由 Service 层按目标对象校验。"""

    def __init__(self, permission: str) -> None:
        self.permission = permission

    def __call__(self, snapshot: AccessSnapshotDep) -> AccessSnapshot:
        if not snapshot.effective.has(self.permission):
            raise AppError(ErrorCode.PERMISSION_DENIED)
        return snapshot


def require_permission(permission: str) -> RequirePermission:
    return RequirePermission(permission)


def require_any_permission(*permissions: str) -> RequireAnyPermission:
    return RequireAnyPermission(permissions)


class RequireAnyPermission:
    def __init__(self, permissions: tuple[str, ...]) -> None:
        self.permissions = permissions

    def __call__(self, snapshot: AccessSnapshotDep) -> AccessSnapshot:
        if not any(snapshot.effective.has(item) for item in self.permissions):
            raise AppError(ErrorCode.PERMISSION_DENIED)
        return snapshot


def ensure_permission(user_id: int, tenant_id: int, permission: str, *, member_id: int) -> None:
    """Worker / 手动任务执行前复核权限（见 plan.txt §4「手动任务执行前复核成员权限」）。"""
    with center_session() as center:
        access = load_tenant_access(center, tenant_id, user_id)
        if access is None:
            raise AppError(ErrorCode.TENANT_FORBIDDEN)
        if access.tenant_status != "active" or access.member_status != "active":
            raise AppError(ErrorCode.PERMISSION_DENIED)
        route = load_tenant_db_route(center, tenant_id)
        if route is None:
            raise AppError(ErrorCode.TENANT_DATABASE_UNAVAILABLE)
    with tenant_session(route) as db:
        snapshot = load_access_snapshot(db, tenant_id, member_id)
        if not snapshot.effective.has(permission):
            raise AppError(ErrorCode.PERMISSION_DENIED)
