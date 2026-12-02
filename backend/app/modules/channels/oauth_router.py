"""店铺 OAuth 授权发起、回调落地与解绑路由。"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import RedirectResponse, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.api.deps import get_center_db, get_tenant_db, require_permission, tenant_context
from app.core.config import settings as app_settings
from app.core.context import TenantContext
from app.core.errors import AppError, ErrorCode
from app.core.http import ApiEnvelope, success
from app.core.permissions import Permission
from app.core.rate_limit import check_sliding_window_rate_limit, client_ip_from_request
from app.modules.access.service import AccessSnapshot
from app.modules.channels import schemas
from app.modules.channels.constants import CHANNEL_TIKTOK

logger = logging.getLogger("ventasync.channels.router")


def _router():
    from app.modules.channels import router as channels_router

    return channels_router


class RevokeLinkOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    revoked: bool = True


def revoke_authorization_link(
    tenant_id: int,
    store_id: int,
    ctx: TenantContext = Depends(tenant_context),
    db: Session = Depends(get_tenant_db),
    center: Session = Depends(get_center_db),
    snapshot: AccessSnapshot = Depends(require_permission(Permission.STORE_CONNECT.value)),
) -> dict[str, Any]:
    from sqlalchemy import select

    from app.modules.channels.models_center import AuthorizationLink
    from app.modules.identity.models_center import Tenant

    service = _router().service
    if not snapshot.effective.covers(Permission.STORE_CONNECT.value, store_id=store_id):
        raise AppError(ErrorCode.NOT_FOUND)
    service.get_store_or_raise(db, tenant_id, store_id)
    center.execute(select(Tenant).where(Tenant.id == tenant_id).with_for_update()).scalar_one()
    rows = list(
        center.execute(
            select(AuthorizationLink)
            .where(
                AuthorizationLink.tenant_id == tenant_id,
                AuthorizationLink.store_id == store_id,
                AuthorizationLink.status.in_(["active", "pending_save"]),
            )
            .with_for_update()
        ).scalars()
    )
    if any(row.status == "pending_save" for row in rows):
        raise AppError(ErrorCode.CONFLICT, "授权结果待恢复，请先打开原链接完成保存")
    for row in rows:
        row.status = "revoked"
    center.commit()
    service.record_audit(
        db,
        tenant_id=tenant_id,
        action="store.authorization_link.revoke",
        resource_type="store",
        resource_id=store_id,
        actor_id=ctx.user_id,
        summary="撤销店铺授权邀请",
    )
    db.commit()
    return success({"revoked": True})


def authorize_shopee_store_link(
    request: Request,
    tenant_id: int = Path(ge=1),
    store_id: int = Path(ge=1),
    ctx: TenantContext = Depends(tenant_context),
    db: Session = Depends(get_tenant_db),
    center: Session = Depends(get_center_db),
    snapshot: AccessSnapshot = Depends(require_permission(Permission.STORE_CONNECT.value)),
) -> dict[str, Any]:
    """为「待授权」店铺生成 Shopee 授权会话。"""
    rmod = _router()
    service = rmod.service
    allowed = service.allowed_store_ids(snapshot.effective, Permission.STORE_CONNECT.value)
    if not service.store_in_scope(store_id, allowed):
        raise AppError(ErrorCode.NOT_FOUND, "店铺不存在或不可见")
    store = service.get_store_or_raise(db, tenant_id, store_id)
    if store.channel != "shopee":
        raise AppError(ErrorCode.VALIDATION_ERROR, "该店铺不是 Shopee 渠道")
    result = service.start_shopee_authorization(
        center,
        db,
        tenant_id=tenant_id,
        member_id=ctx.member_id,
        store_id=store_id,
        environment=store.environment,
        redirect_path="/stores",
        actor_id=ctx.user_id,
        request_id=ctx.request_id,
        ip=rmod._client_ip(request),
    )
    return success(schemas.authorize_payload(result))


def authorize_shopee_store(
    request: Request,
    body: schemas.ShopeeAuthorizeIn | None = None,
    tenant_id: int = Path(ge=1),
    ctx: TenantContext = Depends(tenant_context),
    db: Session = Depends(get_tenant_db),
    center: Session = Depends(get_center_db),
    _: AccessSnapshot = Depends(require_permission(Permission.STORE_CONNECT.value)),
) -> dict[str, Any]:
    """发起 Shopee 店铺授权：生成一次性授权会话并返回 auth_url。

    ``body`` 可选：前端只需默认环境时可以不传请求体（兼容旧客户端）。
    """
    rmod = _router()
    result = rmod.service.start_shopee_authorization(
        center,
        db,
        tenant_id=tenant_id,
        member_id=ctx.member_id,
        environment=body.environment if body else None,
        redirect_path=body.redirect_path if body else None,
        actor_id=ctx.user_id,
        request_id=ctx.request_id,
        ip=rmod._client_ip(request),
    )
    return success(schemas.authorize_payload(result))


def disconnect_shopee_store(
    request: Request,
    tenant_id: int = Path(ge=1),
    store_id: int = Path(ge=1),
    ctx: TenantContext = Depends(tenant_context),
    db: Session = Depends(get_tenant_db),
    center: Session = Depends(get_center_db),
    snapshot: AccessSnapshot = Depends(require_permission(Permission.STORE_CONNECT.value)),
) -> dict[str, Any]:
    """断开店铺授权：清空令牌、释放外部店铺归属、停止依赖任务。"""
    rmod = _router()
    service = rmod.service
    allowed = service.allowed_store_ids(snapshot.effective, Permission.STORE_CONNECT.value)
    if not service.store_in_scope(store_id, allowed):
        raise AppError(ErrorCode.NOT_FOUND, "店铺不存在或不可见")
    result = service.disconnect_store(
        center,
        db,
        tenant_id=tenant_id,
        store_id=store_id,
        actor_id=ctx.user_id,
        request_id=ctx.request_id,
        ip=rmod._client_ip(request),
    )
    return success(
        {"store_id": schemas.id_string(result["store_id"]), "status": result["status"]}
    )


def shopee_oauth_callback(
    request: Request,
    code: str | None = Query(default=None),
    shop_id: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
) -> RedirectResponse:
    check_sliding_window_rate_limit(
        "oauth:shopee",
        client_ip_from_request(request),
        limit=app_settings.rate_limit_oauth_per_minute,
        fail_open=True,
    )
    return _router()._handle_shopee_callback(code=code, shop_id=shop_id, state=state, error=error)


def _handle_shopee_callback(
    *, code: str | None, shop_id: str | None, state: str | None, error: str | None
) -> RedirectResponse:
    from app.modules.channels.authorization import persist_result, validate_link

    rmod = _router()
    oauth = rmod.oauth
    redirect_path = None
    try:
        session = oauth.consume_authorization_session(state)
        redirect_path = session["redirect_path"]
        if error:
            raise AppError(ErrorCode.CHANNEL_CALLBACK_UNKNOWN, "平台拒绝授权")
        code_value, shop_value = oauth.validate_callback_params(code, shop_id)
        with rmod.center_session() as center:
            validate_link(center, session["authorization_link_id"])
            config = rmod.service.require_channel_app(center, session["environment"])
        exchanged = rmod.exchange_authorization_code(
            environment=session["environment"],
            partner_id=int(config.partner_id),
            partner_key=config.partner_key,
            code=code_value,
            shop_id=shop_value,
        )
        output = persist_result(session, {**exchanged, "shop_id": shop_value})
        return RedirectResponse(
            oauth.frontend_redirect_url(output["redirect_path"], params={"shopee": "connected"}),
            status_code=302,
        )
    except AppError as exc:
        return RedirectResponse(
            rmod.callback_error_redirect(redirect_path=redirect_path, reason=exc.code.value),
            status_code=302,
        )
    except Exception:
        logger.exception("保存 Shopee 授权结果失败")
        return RedirectResponse(
            rmod.callback_error_redirect(redirect_path=redirect_path, reason="internal_error"),
            status_code=302,
        )


def authorize_tiktok_store_link(
    request: Request,
    tenant_id: int = Path(ge=1),
    store_id: int = Path(ge=1),
    ctx: TenantContext = Depends(tenant_context),
    db: Session = Depends(get_tenant_db),
    center: Session = Depends(get_center_db),
    snapshot: AccessSnapshot = Depends(require_permission(Permission.STORE_CONNECT.value)),
) -> dict[str, Any]:
    """为「待授权」店铺生成 TikTok Shop 授权链接（Service ID + state）。"""
    rmod = _router()
    service = rmod.service
    allowed = service.allowed_store_ids(snapshot.effective, Permission.STORE_CONNECT.value)
    if not service.store_in_scope(store_id, allowed):
        raise AppError(ErrorCode.NOT_FOUND, "店铺不存在或不可见")
    store = service.get_store_or_raise(db, tenant_id, store_id)
    if store.channel != CHANNEL_TIKTOK:
        raise AppError(ErrorCode.VALIDATION_ERROR, "该店铺不是 TikTok Shop 渠道")
    result = rmod.tiktok_oauth.start_authorization(
        center,
        db,
        tenant_id=tenant_id,
        member_id=ctx.member_id,
        store_id=store_id,
        environment=store.environment,
        redirect_path="/stores",
        actor_id=ctx.user_id,
        request_id=ctx.request_id,
        ip=rmod._client_ip(request),
    )
    return success(schemas.authorize_payload(result))


def authorize_tiktok_store(
    request: Request,
    body: schemas.TikTokAuthorizeIn | None = None,
    tenant_id: int = Path(ge=1),
    ctx: TenantContext = Depends(tenant_context),
    db: Session = Depends(get_tenant_db),
    center: Session = Depends(get_center_db),
    _: AccessSnapshot = Depends(require_permission(Permission.STORE_CONNECT.value)),
) -> dict[str, Any]:
    """发起 TikTok Shop 店铺授权：生成一次性授权会话并返回 auth_url。"""
    rmod = _router()
    result = rmod.tiktok_oauth.start_authorization(
        center,
        db,
        tenant_id=tenant_id,
        member_id=ctx.member_id,
        environment=body.environment if body else None,
        redirect_path=body.redirect_path if body else None,
        actor_id=ctx.user_id,
        request_id=ctx.request_id,
        ip=rmod._client_ip(request),
    )
    return success(schemas.authorize_payload(result))


def tiktok_oauth_callback(
    request: Request,
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
) -> Response:
    check_sliding_window_rate_limit(
        "oauth:tiktok",
        client_ip_from_request(request),
        limit=app_settings.rate_limit_oauth_per_minute,
        fail_open=True,
    )
    return _router()._handle_tiktok_callback(code=code, state=state, error=error)


def _handle_tiktok_callback(
    *, code: str | None, state: str | None, error: str | None
) -> Response:
    from app.modules.channels.authorization import persist_result, selection_response, validate_link

    rmod = _router()
    tiktok_oauth = rmod.tiktok_oauth
    redirect_path = None
    try:
        session = tiktok_oauth.consume_authorization_session(state)
        redirect_path = session["redirect_path"]
        if error or not code:
            raise AppError(ErrorCode.CHANNEL_CALLBACK_UNKNOWN, "平台拒绝授权或缺少授权码")
        with rmod.center_session() as center:
            validate_link(center, session["authorization_link_id"])
            config = rmod.service.require_channel_app(
                center, session["environment"], channel=CHANNEL_TIKTOK
            )
        result = tiktok_oauth.exchange_code(config.app_key, config.app_secret, code)
        if result.get("shops"):
            return selection_response(session, result)
        output = persist_result(session, result)
        return RedirectResponse(
            tiktok_oauth.frontend_redirect_url(output["redirect_path"], params={"tiktok": "connected"}),
            status_code=302,
        )
    except AppError as exc:
        return RedirectResponse(
            tiktok_oauth.callback_error_redirect(redirect_path=redirect_path, reason=exc.code.value),
            status_code=302,
        )
    except Exception:
        logger.exception("保存 TikTok 授权结果失败")
        return RedirectResponse(
            tiktok_oauth.callback_error_redirect(redirect_path=redirect_path, reason="internal_error"),
            status_code=302,
        )


def gateway_oauth_callback(
    request: Request,
    channel: str | None = Query(default=None),
    gateway_channel: str | None = Query(default=None),
    code: str | None = Query(default=None),
    shop_id: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
) -> Response:
    """网关 OAuth callback 统一落地：按 gateway_channel 分发到 Shopee / TikTok 回调。

    网关实例 callback_url 建议配置为本路径，state 已由网关一次性校验；本端点继续
    使用 ``consume_state`` 的网关 resolve 分支完成租户侧一次性消费。
    """
    check_sliding_window_rate_limit(
        "oauth:gateway",
        client_ip_from_request(request),
        limit=app_settings.rate_limit_oauth_per_minute,
        fail_open=True,
    )
    rmod = _router()
    selected = (channel or gateway_channel or "").strip().lower()
    if selected == "shopee":
        return rmod._handle_shopee_callback(code=code, shop_id=shop_id, state=state, error=error)
    if selected == "tiktok":
        return rmod._handle_tiktok_callback(code=code, state=state, error=error)
    raise AppError(ErrorCode.CHANNEL_CALLBACK_UNKNOWN, "未知的网关授权渠道")


def register_oauth_routes(
    router: APIRouter,
    integration_router: APIRouter,
    tiktok_integration_router: APIRouter,
    tiktok_legacy_router: APIRouter,
) -> None:
    """挂载 Shopee/TikTok/Gateway 授权与解绑路由。"""
    router.add_api_route(
        "/tenants/{tenant_id}/stores/{store_id}/authorization-link",
        revoke_authorization_link,
        methods=["DELETE"],
        response_model=ApiEnvelope[RevokeLinkOut],
    )
    router.add_api_route(
        "/tenants/{tenant_id}/stores/{store_id}/shopee/authorize",
        authorize_shopee_store_link,
        methods=["POST"],
        response_model=ApiEnvelope[schemas.AuthorizeOut],
    )
    router.add_api_route(
        "/tenants/{tenant_id}/stores/shopee/authorize",
        authorize_shopee_store,
        methods=["POST"],
        response_model=ApiEnvelope[schemas.AuthorizeOut],
    )
    router.add_api_route(
        "/tenants/{tenant_id}/stores/{store_id}/disconnect",
        disconnect_shopee_store,
        methods=["POST"],
        response_model=ApiEnvelope[schemas.DisconnectOut],
    )
    integration_router.add_api_route(
        "/oauth/callback",
        shopee_oauth_callback,
        methods=["GET"],
    )
    router.add_api_route(
        "/tenants/{tenant_id}/stores/{store_id}/tiktok/authorize",
        authorize_tiktok_store_link,
        methods=["POST"],
        response_model=ApiEnvelope[schemas.AuthorizeOut],
    )
    router.add_api_route(
        "/tenants/{tenant_id}/stores/tiktok/authorize",
        authorize_tiktok_store,
        methods=["POST"],
        response_model=ApiEnvelope[schemas.AuthorizeOut],
    )
    tiktok_integration_router.add_api_route(
        "/oauth/callback",
        tiktok_oauth_callback,
        methods=["GET"],
    )
    tiktok_legacy_router.add_api_route(
        "/auth/callback",
        tiktok_oauth_callback,
        methods=["GET"],
    )
    router.add_api_route(
        "/integrations/gateway/oauth/callback",
        gateway_oauth_callback,
        methods=["GET"],
        include_in_schema=False,
    )
