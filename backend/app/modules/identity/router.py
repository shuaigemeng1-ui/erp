"""身份与租户路由。

认证与本人（``/auth``、``/me``）：

* ``GET  /auth/csrf``：签发匿名 CSRF 令牌并写 ``vs_csrf`` Cookie（登录前）
* ``POST /auth/login``：同源 Cookie 会话登录，成功后轮换会话与 CSRF
* ``POST /auth/logout``：撤销当前会话
* ``POST /auth/password``：修改密码，成功后撤销该用户全部会话并重签当前会话
* ``GET  /auth/invitations/{token}``：邀请信息预览
* ``POST /auth/invitations/accept``：接受邀请并设置密码
* ``GET  /me`` / ``GET /me/tenants``

租户内（``/tenants/{tenant_id}``）：

* ``GET    /bootstrap``：当前租户、成员角色与绑定、有效权限、功能开关、权限版本
* ``GET    /members``：成员分页列表
* ``POST   /members/invitations``：邀请成员（防提权，一次有效令牌）
* ``PATCH  /members/{member_id}``：启用 / 停用成员
* ``PUT    /members/{member_id}/roles``：整体覆盖角色与数据范围
* ``GET/POST /roles``、``PATCH/DELETE /roles/{role_id}``：角色管理
* ``GET    /permissions``：权限编码目录

CSRF / 来源校验由 ``RequestContextMiddleware`` 统一完成，路由内不重复实现。
依赖声明顺序固定为「租户上下文 → 权限快照 → 权限校验」，确保 request.state 已就绪。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from app.api.deps import (
    AccessSnapshotDep,
    CenterDb,
    CurrentUser,
    OptionalUser,
    RequirePermission,
    TenantCtx,
    TenantDb,
    require_permission,
)
from app.core.auth import (
    clear_session_cookies,
    session_scope,
    set_csrf_cookie,
    set_session_cookies,
)
from app.core.config import settings
from app.core.errors import AppError, ErrorCode
from app.core.http import ApiEnvelope, IdStr, PagedEnvelope, PageParams, paged, success
from app.core.permissions import Permission
from app.core.redis import (
    check_csrf_rate_limit,
    create_session,
    delete_session,
    issue_anonymous_csrf,
    refresh_anonymous_csrf,
    revoke_user_sessions,
)
from app.modules.identity import repository as repo
from app.modules.identity import service
from app.modules.identity.schemas import (
    InvitationAcceptRequest,
    InviteMemberRequest,
    LoginRequest,
    MemberStatusRequest,
    OwnerTransferRequest,
    PasswordChangeRequest,
    ReplaceMemberRolesRequest,
    RoleCreateRequest,
    RoleUpdateRequest,
    to_choices,
)

router = APIRouter(tags=["identity"])
tenant_router = APIRouter(tags=["tenant"])


class CsrfTokenOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    csrf_token: str


class AuthUserOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: IdStr
    email: str = ""
    display_name: str = ""
    status: str = ""


class AuthSessionOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    user: AuthUserOut
    session_scope: str = "tenant"


class LogoutOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    logged_out: bool = True


class PasswordUpdateOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    updated: bool = True


class InvitationPreviewOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    tenant_id: IdStr
    email: str = ""


class TenantSummaryOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: IdStr
    member_no: IdStr | None = None


class BootstrapOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    tenant: dict = {}
    permissions: list[str] = []


class MemberOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: IdStr | None = None
    user_id: IdStr | None = None
    member_id: IdStr | None = None


class InvitationOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: IdStr | None = None
    tenant_id: IdStr | None = None


class OwnerTransferOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    owner_member_id: IdStr
    owner_user_id: IdStr


class RoleOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: IdStr


class RoleDeleteOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    deleted: bool = True
    id: IdStr


class PermissionItemOut(BaseModel):
    code: str
    name: str


class PermissionGroupOut(BaseModel):
    code: str
    name: str
    permissions: list[PermissionItemOut]


class PermissionCatalogOut(BaseModel):
    groups: list[PermissionGroupOut]
    permissions: list[str]


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


# --------------------------------------------------------------------------- 认证
@router.get("/auth/csrf", summary="签发匿名 CSRF 令牌", response_model=ApiEnvelope[CsrfTokenOut])
def get_csrf_token(request: Request, response: Response) -> dict:
    """登录前获取 CSRF 令牌：按 IP 限流，复用已有有效匿名 Cookie 并续期。"""
    check_csrf_rate_limit(_client_ip(request))
    existing = request.cookies.get(settings.csrf_cookie_name, "")
    if existing and refresh_anonymous_csrf(existing):
        token = existing
    else:
        token = issue_anonymous_csrf()
    set_csrf_cookie(response, token)
    return success({"csrf_token": token})


@router.post("/auth/login", summary="登录", response_model=ApiEnvelope[AuthSessionOut])
def login(payload: LoginRequest, request: Request, center: CenterDb) -> JSONResponse:
    """邮箱 + 密码登录，成功后下发 HttpOnly 会话 Cookie 与 CSRF Cookie。

    ``scope`` 区分两个独立入口：租户登录（tenant）与平台管理登录（platform）。
    平台管理端只允许平台管理员或平台运维登录；会话内记录 scope，后续平台/租户接口分别校验。

    连续失败 5 次 / 15 分钟（同一邮箱 + IP）返回 ``429 AUTH_RATE_LIMITED``。
    """
    user = service.authenticate(center, payload.email, payload.password, ip=_client_ip(request))
    roles = service.platform_roles(center, int(user.id))
    is_platform_admin = service.PLATFORM_ROLE_ADMIN in roles
    is_platform_ops = service.PLATFORM_ROLE_OPS in roles
    if payload.scope == "platform" and not (is_platform_admin or is_platform_ops):
        raise AppError(ErrorCode.PLATFORM_PERMISSION_REQUIRED, "该账号不是平台管理员或运维人员")
    if settings.deployment_mode == "center" and payload.scope != "platform":
        # 独立租户必须回到自己的域名；中心只保留 shared 租户的旧入口兼容。
        from app.shared.contracts.ops_read import has_independent_tenant_instance

        tenant_ids = [
            int(item["id"])
            for item in service.list_user_tenants(center, int(user.id))
            if item.get("id") is not None
        ]
        if has_independent_tenant_instance(center, tenant_ids):
            raise AppError(
                ErrorCode.SCOPE_DENIED,
                "该租户为独立部署，请使用租户独立域名登录",
            )
    service.record_login(center, user)
    # 轮换会话：旧会话（若存在）立即失效
    old_session_id = getattr(request.state, "session_id", "")
    if old_session_id:
        delete_session(old_session_id)
    session_id, _session_payload, csrf_token = create_session(
        int(user.id), scope=payload.scope
    )
    data = {
        "user": service.user_payload(
            user, is_platform_admin=is_platform_admin, platform_roles=roles
        ),
        "tenants": service.list_user_tenants(center, int(user.id)),
        "session_scope": payload.scope,
    }
    response = JSONResponse(status_code=200, content=success(data))
    set_session_cookies(response, session_id, csrf_token)
    return response


@router.post("/auth/logout", summary="退出登录", response_model=ApiEnvelope[LogoutOut])
def logout(request: Request, user: CurrentUser) -> JSONResponse:
    """只撤销当前会话，并清理 Cookie。"""
    session_id = getattr(request.state, "session_id", "")
    if session_id:
        delete_session(session_id, user.user_id)
    response = JSONResponse(status_code=200, content=success({"logged_out": True}))
    clear_session_cookies(response)
    return response


@router.post("/auth/password", summary="修改密码", response_model=ApiEnvelope[PasswordUpdateOut])
def change_password(
    payload: PasswordChangeRequest, request: Request, center: CenterDb, user: CurrentUser
) -> JSONResponse:
    """修改密码后撤销该用户全部会话，并为当前请求重新签发会话。"""
    current_scope = session_scope(getattr(request.state, "session_payload", None))
    if current_scope not in {"tenant", "platform"}:
        raise AppError(ErrorCode.AUTH_SESSION_REQUIRED)
    service.change_password(center, user.user_id, payload.current_password, payload.new_password)
    old_session_id = getattr(request.state, "session_id", "")
    if old_session_id:
        delete_session(old_session_id, user.user_id)
    revoke_user_sessions(user.user_id)
    session_id, _session_payload, csrf_token = create_session(
        user.user_id, scope=current_scope
    )
    response = JSONResponse(status_code=200, content=success({"updated": True}))
    set_session_cookies(response, session_id, csrf_token)
    return response


@router.get("/auth/invitations/{token}", summary="邀请信息预览", response_model=ApiEnvelope[InvitationPreviewOut])
def preview_invitation(
    center: CenterDb,
    token: str = Path(min_length=10, max_length=256, description="邀请令牌原文"),
) -> dict:
    return success(service.preview_invitation(center, token))


@router.post("/auth/invitations/accept", summary="接受邀请并设置密码", response_model=ApiEnvelope[AuthSessionOut])
def accept_invitation(
    payload: InvitationAcceptRequest, center: CenterDb, request: Request, user: OptionalUser,
) -> JSONResponse:
    """激活邀请：校验一次性令牌后建立成员关系、写入角色绑定并签发会话。"""
    if user is not None and session_scope(getattr(request.state, "session_payload", None)) != "tenant":
        raise AppError(ErrorCode.SCOPE_DENIED, "请使用租户登录入口接受邀请")
    accepted_user, tenants = service.accept_invitation(
        center,
        token=payload.token,
        password=payload.password,
        display_name=payload.display_name,
        authenticated_user_id=user.user_id if user is not None else None,
    )
    # 只有新账号激活或已经通过本人登录验证的账号会到达这里。
    old_session_id = getattr(request.state, "session_id", "")
    if old_session_id:
        delete_session(old_session_id)
    session_id, _session_payload, csrf_token = create_session(
        int(accepted_user.id), scope="tenant"
    )
    roles = service.platform_roles(center, int(accepted_user.id))
    data = {
        "user": service.user_payload(
            accepted_user,
            is_platform_admin=service.PLATFORM_ROLE_ADMIN in roles,
            platform_roles=roles,
        ),
        "tenants": tenants,
        "session_scope": "tenant",
    }
    response = JSONResponse(status_code=200, content=success(data))
    set_session_cookies(response, session_id, csrf_token)
    return response


# --------------------------------------------------------------------------- 本人
@router.get("/me", summary="当前账号", response_model=ApiEnvelope[AuthUserOut])
def me(request: Request, user: CurrentUser) -> dict:
    scope = session_scope(getattr(request.state, "session_payload", None))
    if scope not in {"tenant", "platform"}:
        raise AppError(ErrorCode.AUTH_SESSION_REQUIRED)
    return success(
        {
            "id": str(user.user_id),
            "email": user.email,
            "display_name": user.display_name,
            "status": user.status,
            "is_platform_admin": user.is_platform_admin,
            "platform_roles": list(user.platform_roles),
            "is_platform_ops": user.is_platform_ops,
            "locale": user.locale,
            "session_scope": scope,
        }
    )


@router.get("/me/tenants", summary="当前账号可访问租户", response_model=ApiEnvelope[list[TenantSummaryOut]])
def my_tenants(center: CenterDb, user: CurrentUser) -> dict:
    return success(service.list_user_tenants(center, user.user_id))


# --------------------------------------------------------------------------- 租户启动数据
@tenant_router.get("/tenants/{tenant_id}/bootstrap", summary="租户启动数据", response_model=ApiEnvelope[BootstrapOut])
def bootstrap(ctx: TenantCtx, snapshot: AccessSnapshotDep, db: TenantDb) -> dict:
    return success(service.bootstrap_payload(db, ctx, snapshot))


# --------------------------------------------------------------------------- 成员
@tenant_router.get("/tenants/{tenant_id}/members", summary="成员列表", response_model=PagedEnvelope[MemberOut])
def list_members(
    ctx: TenantCtx,
    snapshot: AccessSnapshotDep,
    db: TenantDb,
    center: CenterDb,
    pagination: PageParams = Depends(),
    q: str = Query(default="", max_length=100, description="按邮箱或名称搜索"),
    status: str | None = Query(default=None, description="成员状态过滤"),
    _: RequirePermission = Depends(require_permission(Permission.MEMBER_READ.value)),
) -> dict:
    data = service.list_members(
        center,
        db,
        tenant_id=ctx.tenant_id,
        page=pagination.page,
        page_size=pagination.page_size,
        keyword=q,
        status=status,
    )
    return paged(data["items"], data["total"], data["page"], data["page_size"])


@tenant_router.post("/tenants/{tenant_id}/members/invitations", summary="邀请成员", response_model=ApiEnvelope[InvitationOut])
def invite_member(
    payload: InviteMemberRequest,
    ctx: TenantCtx,
    snapshot: AccessSnapshotDep,
    db: TenantDb,
    center: CenterDb,
    _: RequirePermission = Depends(require_permission(Permission.MEMBER_INVITE.value)),
) -> dict:
    data = service.create_member_invitation(
        center,
        db,
        tenant_id=ctx.tenant_id,
        email=payload.email,
        bindings=to_choices(payload.role_bindings),
        actor_id=ctx.user_id,
        actor_effective=snapshot.effective,
    )
    return success(data)


@tenant_router.patch("/tenants/{tenant_id}/members/{member_id}", summary="启用或停用成员", response_model=ApiEnvelope[MemberOut])
def update_member(
    payload: MemberStatusRequest,
    ctx: TenantCtx,
    snapshot: AccessSnapshotDep,
    db: TenantDb,
    center: CenterDb,
    member_id: int = Path(ge=1, description="成员ID"),
    _: RequirePermission = Depends(require_permission(Permission.MEMBER_INVITE.value)),
) -> dict:
    return success(
        service.update_member_status(
            center,
            db,
            tenant_id=ctx.tenant_id,
            member_id=member_id,
            status=payload.status,
            actor_id=ctx.user_id,
        )
    )


@tenant_router.put("/tenants/{tenant_id}/members/{member_id}/roles", summary="整体覆盖成员角色与数据范围", response_model=ApiEnvelope[MemberOut])
def replace_member_roles(
    payload: ReplaceMemberRolesRequest,
    ctx: TenantCtx,
    snapshot: AccessSnapshotDep,
    db: TenantDb,
    center: CenterDb,
    member_id: int = Path(ge=1, description="成员ID"),
    _: RequirePermission = Depends(require_permission(Permission.ROLE_ASSIGN.value)),
) -> dict:
    return success(
        service.replace_member_bindings(
            center,
            db,
            tenant_id=ctx.tenant_id,
            member_id=member_id,
            bindings=to_choices(payload.role_bindings),
            actor_id=ctx.user_id,
            actor_effective=snapshot.effective,
        )
    )


@tenant_router.post("/tenants/{tenant_id}/owner-transfer", summary="转移租户所有者", response_model=ApiEnvelope[OwnerTransferOut])
def transfer_owner(
    payload: OwnerTransferRequest,
    ctx: TenantCtx,
    db: TenantDb,
    center: CenterDb,
    user: CurrentUser,
) -> dict:
    """仅当前有效所有者（或平台管理员）可调用；最后有效所有者保护见成员停用 / 角色覆盖。

    两个库无法跨库事务：先写租户库（角色绑定 + 权限版本），再写中心库（归属标记）。
    """
    return success(
        service.transfer_owner(
            center,
            db,
            tenant_id=ctx.tenant_id,
            target_member_id=payload.target_member_id,
            actor_user_id=ctx.user_id,
            actor_member_id=ctx.member_id,
            actor_is_platform_admin=user.is_platform_admin,
        )
    )


@tenant_router.post(
    "/tenants/{tenant_id}/members/invitations/{invitation_id}/resend",
    summary="重新签发成员邀请",
    response_model=ApiEnvelope[InvitationOut],
)
def resend_invitation(
    ctx: TenantCtx,
    snapshot: AccessSnapshotDep,
    db: TenantDb,
    center: CenterDb,
    invitation_id: int = Path(ge=1, description="邀请ID"),
    _: RequirePermission = Depends(require_permission(Permission.MEMBER_INVITE.value)),
) -> dict:
    """轮换邀请令牌（旧令牌立即失效），返回明文 token 与激活链接一次。"""
    return success(
        service.resend_invitation(
            center,
            db,
            tenant_id=ctx.tenant_id,
            invitation_id=invitation_id,
            actor_id=ctx.user_id,
        )
    )


# --------------------------------------------------------------------------- 角色与权限
@tenant_router.get("/tenants/{tenant_id}/roles", summary="角色列表", response_model=ApiEnvelope[list[RoleOut]])
def list_roles(
    ctx: TenantCtx,
    snapshot: AccessSnapshotDep,
    db: TenantDb,
    _: RequirePermission = Depends(require_permission(Permission.ROLE_MANAGE.value)),
) -> dict:
    return success(service.list_roles(db, ctx.tenant_id))


@tenant_router.post("/tenants/{tenant_id}/roles", summary="创建角色", response_model=ApiEnvelope[RoleOut])
def create_role(
    payload: RoleCreateRequest,
    ctx: TenantCtx,
    snapshot: AccessSnapshotDep,
    db: TenantDb,
    _: RequirePermission = Depends(require_permission(Permission.ROLE_MANAGE.value)),
) -> dict:
    return success(
        service.create_role(
            db,
            tenant_id=ctx.tenant_id,
            code=payload.code,
            name=payload.name,
            description=payload.description,
            permissions=payload.permissions,
            copy_from_role_id=payload.copy_from_role_id,
            actor_id=ctx.user_id,
            actor_effective=snapshot.effective,
        )
    )


@tenant_router.patch("/tenants/{tenant_id}/roles/{role_id}", summary="修改角色", response_model=ApiEnvelope[RoleOut])
def update_role(
    payload: RoleUpdateRequest,
    ctx: TenantCtx,
    snapshot: AccessSnapshotDep,
    db: TenantDb,
    role_id: int = Path(ge=1, description="角色ID"),
    _: RequirePermission = Depends(require_permission(Permission.ROLE_MANAGE.value)),
) -> dict:
    return success(
        service.update_role(
            db,
            tenant_id=ctx.tenant_id,
            role_id=role_id,
            name=payload.name,
            description=payload.description,
            permissions=payload.permissions,
            actor_id=ctx.user_id,
            actor_effective=snapshot.effective,
        )
    )


@tenant_router.delete("/tenants/{tenant_id}/roles/{role_id}", summary="删除角色", response_model=ApiEnvelope[RoleDeleteOut])
def delete_role(
    ctx: TenantCtx,
    snapshot: AccessSnapshotDep,
    db: TenantDb,
    role_id: int = Path(ge=1, description="角色ID"),
    _: RequirePermission = Depends(require_permission(Permission.ROLE_MANAGE.value)),
) -> dict:
    service.delete_role(db, tenant_id=ctx.tenant_id, role_id=role_id, actor_id=ctx.user_id)
    return success({"deleted": True, "id": str(role_id)})


@tenant_router.get("/tenants/{tenant_id}/permissions", summary="权限编码目录", response_model=ApiEnvelope[PermissionCatalogOut])
def permission_catalogue(
    ctx: TenantCtx,
    snapshot: AccessSnapshotDep,
    _: RequirePermission = Depends(require_permission(Permission.ROLE_MANAGE.value)),
) -> dict:
    return success(service.permission_codes_catalog())


# --------------------------------------------------------------------------- 邀请列表（辅助）
@tenant_router.get("/tenants/{tenant_id}/invitations", summary="待处理邀请列表", response_model=PagedEnvelope[InvitationOut])
def list_invitations(
    ctx: TenantCtx,
    snapshot: AccessSnapshotDep,
    center: CenterDb,
    pagination: PageParams = Depends(),
    _: RequirePermission = Depends(require_permission(Permission.MEMBER_INVITE.value)),
) -> dict:
    rows, total = repo.list_invitations_with_total(
        center,
        ctx.tenant_id,
        offset=(pagination.page - 1) * pagination.page_size,
        limit=pagination.page_size,
    )
    items = [
        {
            "id": str(row.id),
            "email": row.email,
            "status": row.status,
            "expires_at": service.iso_utc(row.expires_at),
            "invited_by": str(row.invited_by) if row.invited_by else None,
            "created_at": service.iso_utc(row.created_at),
        }
        for row in rows
    ]
    return paged(items, total, pagination.page, pagination.page_size)


__all__ = ["router", "tenant_router"]
