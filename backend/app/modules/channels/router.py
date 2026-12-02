"""店铺与渠道路由。

包含两组路由（见 docs/api-contract.md）：

* 租户内（需要用户会话 + 租户上下文 + 权限）::

    GET  /tenants/{tenant_id}/stores                    店铺列表
    POST /tenants/{tenant_id}/stores/shopee/authorize   发起授权（返回 auth_url）
    POST /tenants/{tenant_id}/stores/{store_id}/disconnect  断开授权
    GET  /tenants/{tenant_id}/listings                  平台商品与映射状态
    POST /tenants/{tenant_id}/listings/sync             同步平台商品（202 + task_id）
    POST /tenants/{tenant_id}/listings/{listing_id}/link    人工映射
    POST /tenants/{tenant_id}/listings/{listing_id}/unlink  解除映射

* 平台回调（不使用用户会话，只信一次性授权会话 / 签名）::

    GET  /integrations/shopee/oauth/callback
    POST /integrations/shopee/webhook

实现负责人：backend-channels。
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.api.deps import PageParams, get_tenant_db, require_permission, tenant_context
from app.core.config import settings as settings
from app.core.context import TenantContext
from app.core.errors import AppError, ErrorCode
from app.core.http import ApiEnvelope, IdStr, PagedEnvelope, accepted, paged, success
from app.core.permissions import Permission
from app.db.session import center_session as center_session
from app.db.session import tenant_session as tenant_session
from app.modules.access.service import AccessSnapshot
from app.modules.channels import schemas, service
from app.modules.channels.constants import (
    LINK_STATUSES,
    LISTING_FILTER_UNMAPPED,
    STORE_STATUS_CONNECTED,
    STORE_STATUS_REAUTH_REQUIRED,
)
from app.modules.channels.models_tenant import ChannelListing
from app.modules.channels.oauth_router import (
    RevokeLinkOut as RevokeLinkOut,
)
from app.modules.channels.oauth_router import (
    _handle_shopee_callback as _handle_shopee_callback,
)
from app.modules.channels.oauth_router import (
    _handle_tiktok_callback as _handle_tiktok_callback,
)
from app.modules.channels.oauth_router import (
    authorize_shopee_store,
    authorize_shopee_store_link,
    authorize_tiktok_store,
    authorize_tiktok_store_link,
    disconnect_shopee_store,
    gateway_oauth_callback,
    register_oauth_routes,
    revoke_authorization_link,
    shopee_oauth_callback,
    tiktok_oauth_callback,
)
from app.modules.channels.shopee import oauth as oauth
from app.modules.channels.shopee.oauth import (
    callback_error_redirect as callback_error_redirect,
)
from app.modules.channels.shopee.oauth import (
    exchange_authorization_code as exchange_authorization_code,
)
from app.modules.channels.tiktok import oauth as tiktok_oauth  # noqa: F401
from app.modules.channels.tiktok import webhook as tiktok_webhook  # noqa: F401
from app.modules.channels.webhook_router import (
    TiktokWebhookReceiptOut as TiktokWebhookReceiptOut,
)
from app.modules.channels.webhook_router import (
    WebhookStatusOut as WebhookStatusOut,
)
from app.modules.channels.webhook_router import (
    _handle_webhook as _handle_webhook,
)
from app.modules.channels.webhook_router import (
    _tiktok_receipt as _tiktok_receipt,
)
from app.modules.channels.webhook_router import (
    _tiktok_webhook_store as _tiktok_webhook_store,
)
from app.modules.channels.webhook_router import (
    register_webhook_routes,
    shopee_webhook,
    tiktok_webhook_relay,
    tiktok_webhook_status,
)

logger = logging.getLogger("ventasync.channels.router")

router = APIRouter(tags=["channels"])
integration_router = APIRouter(prefix="/integrations/shopee", tags=["shopee"])
tiktok_integration_router = APIRouter(prefix="/integrations/tiktok", tags=["tiktok"])
# 兼容参考项目 / TikTok 应用里常见的历史回调路径
tiktok_legacy_router = APIRouter(prefix="/tiktok", tags=["tiktok"])

_VALID_MAPPING_FILTERS = frozenset({LISTING_FILTER_UNMAPPED}) | LINK_STATUSES


class AsyncSyncOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    task_id: IdStr


# --------------------------------------------------------------------------- 店铺
@router.get("/tenants/{tenant_id}/stores", response_model=PagedEnvelope[schemas.StoreOut])
def list_stores(
    tenant_id: int = Path(ge=1, description="租户ID"),
    page: PageParams = Depends(),
    ctx: TenantContext = Depends(tenant_context),
    db: Session = Depends(get_tenant_db),
    snapshot: AccessSnapshot = Depends(require_permission(Permission.STORE_READ.value)),
) -> dict[str, Any]:
    """店铺列表：凭据只返回状态与过期时间，按店铺数据范围过滤。"""
    allowed = service.allowed_store_ids(snapshot.effective, Permission.STORE_READ.value)
    items, total = service.list_store_summaries(
        db,
        tenant_id,
        store_ids=allowed,
        offset=(page.page - 1) * page.page_size,
        limit=page.page_size,
    )
    return paged(
        [schemas.store_payload(item) for item in items],
        total,
        page.page,
        page.page_size,
    )


@router.post("/tenants/{tenant_id}/stores", response_model=ApiEnvelope[schemas.StoreOut])
def create_tenant_store(
    request: Request,
    body: schemas.StoreCreateIn,
    tenant_id: int = Path(ge=1),
    ctx: TenantContext = Depends(tenant_context),
    db: Session = Depends(get_tenant_db),
    _: AccessSnapshot = Depends(require_permission(Permission.STORE_CONNECT.value)),
) -> dict[str, Any]:
    """新建店铺：选择渠道 + 填写 ERP 名称，状态为待授权，之后复制授权链接。"""
    store_id = service.create_store(
        db,
        tenant_id=tenant_id,
        channel=body.channel,
        name=body.name,
        environment=body.environment,
        region=body.region,
        actor_id=ctx.user_id,
        request_id=ctx.request_id,
        ip=_client_ip(request),
    )
    items, _total = service.list_store_summaries(
        db, tenant_id, store_ids=frozenset({store_id}), offset=0, limit=1
    )
    if not items:
        raise AppError(ErrorCode.INTERNAL_ERROR, "店铺创建成功但读取失败")
    return success(schemas.store_payload(items[0]))


# --------------------------------------------------------------------------- 平台商品
@router.get("/tenants/{tenant_id}/listings", response_model=PagedEnvelope[schemas.ListingOut])
def list_channel_listings(
    tenant_id: int = Path(ge=1),
    page: PageParams = Depends(),
    store_id: int | None = Query(default=None, ge=1, description="按店铺筛选"),
    mapping_status: str | None = Query(
        default=None, description="映射状态筛选：mapped/pending/ambiguous/missing/unmapped"
    ),
    ctx: TenantContext = Depends(tenant_context),
    db: Session = Depends(get_tenant_db),
    snapshot: AccessSnapshot = Depends(
        require_permission(Permission.CHANNEL_LISTING_READ.value)
    ),
) -> dict[str, Any]:
    """平台商品列表（含映射状态），按店铺数据范围过滤。"""
    if mapping_status and mapping_status not in _VALID_MAPPING_FILTERS:
        raise AppError(ErrorCode.VALIDATION_ERROR, f"不支持的映射状态：{mapping_status}")
    allowed = service.allowed_store_ids(
        snapshot.effective, Permission.CHANNEL_LISTING_READ.value
    )
    if store_id is not None and not service.store_in_scope(store_id, allowed):
        raise AppError(ErrorCode.NOT_FOUND, "店铺不存在或不可见")
    items, total = service.list_listing_summaries(
        db,
        tenant_id,
        store_ids=allowed,
        store_id=store_id,
        mapping_status=mapping_status,
        offset=(page.page - 1) * page.page_size,
        limit=page.page_size,
    )
    return paged(
        [schemas.listing_payload(item) for item in items],
        total,
        page.page,
        page.page_size,
    )


@router.post("/tenants/{tenant_id}/listings/sync", status_code=202, response_model=ApiEnvelope[AsyncSyncOut])
def sync_channel_listings(
    body: schemas.ListingSyncIn,
    tenant_id: int = Path(ge=1),
    ctx: TenantContext = Depends(tenant_context),
    db: Session = Depends(get_tenant_db),
    snapshot: AccessSnapshot = Depends(
        require_permission(Permission.CHANNEL_LISTING_MAP.value)
    ),
) -> Response:
    """同步平台商品（异步）：返回 202 + task_id。"""
    allowed = service.allowed_store_ids(snapshot.effective, Permission.CHANNEL_LISTING_MAP.value)
    if not service.store_in_scope(body.store_id_int, allowed):
        raise AppError(ErrorCode.NOT_FOUND, "店铺不存在或不可见")
    store = service.get_store_or_raise(db, tenant_id, body.store_id_int)
    if store.status == STORE_STATUS_REAUTH_REQUIRED:
        raise AppError(ErrorCode.STORE_REAUTH_REQUIRED)
    if store.status != STORE_STATUS_CONNECTED:
        raise AppError(ErrorCode.STORE_NOT_CONNECTED)
    from app.modules.tasks import service as task_service

    task_id = task_service.request_sync_run(
        db,
        tenant_id=tenant_id,
        job_type=task_service.JOB_LISTING_SYNC,
        store_id=body.store_id_int,
        requested_by=ctx.user_id,
        triggered_by="manual",
    )
    db.commit()
    return accepted({"task_id": str(task_id)})


@router.post("/tenants/{tenant_id}/listings/{listing_id}/link", response_model=ApiEnvelope[schemas.ListingLinkOut])
def link_channel_listing(
    request: Request,
    body: schemas.ListingLinkIn,
    tenant_id: int = Path(ge=1),
    listing_id: int = Path(ge=1),
    ctx: TenantContext = Depends(tenant_context),
    db: Session = Depends(get_tenant_db),
    snapshot: AccessSnapshot = Depends(
        require_permission(Permission.CHANNEL_LISTING_MAP.value)
    ),
) -> dict[str, Any]:
    """人工建立平台商品 → 本地 SKU 映射（SKU 必须属于本租户）。"""
    listing = _scoped_listing(
        db, tenant_id, listing_id, snapshot, Permission.CHANNEL_LISTING_MAP.value
    )
    result = service.link_listing(
        db,
        tenant_id,
        listing_id=listing.id,
        product_id=body.product_id_int,
        sku_id=body.sku_id_int,
        actor_id=ctx.user_id,
        request_id=ctx.request_id,
        ip=_client_ip(request),
    )
    return success(schemas.link_payload(result))


@router.post("/tenants/{tenant_id}/listings/{listing_id}/unlink", response_model=ApiEnvelope[schemas.ListingLinkOut])
def unlink_channel_listing(
    request: Request,
    tenant_id: int = Path(ge=1),
    listing_id: int = Path(ge=1),
    ctx: TenantContext = Depends(tenant_context),
    db: Session = Depends(get_tenant_db),
    snapshot: AccessSnapshot = Depends(
        require_permission(Permission.CHANNEL_LISTING_MAP.value)
    ),
) -> dict[str, Any]:
    """解除平台商品映射（保留人工标记，避免自动匹配立即重绑）。"""
    listing = _scoped_listing(
        db, tenant_id, listing_id, snapshot, Permission.CHANNEL_LISTING_MAP.value
    )
    result = service.unlink_listing(
        db,
        tenant_id,
        listing_id=listing.id,
        actor_id=ctx.user_id,
        request_id=ctx.request_id,
        ip=_client_ip(request),
    )
    return success(schemas.link_payload(result))


# --------------------------------------------------------------------------- 内部工具
def _client_ip(request: Request) -> str:
    return (request.client.host if request.client else "")[:64]


def _dispatch_task(task_name: str, **kwargs: Any) -> str:
    """投递渠道 Celery 任务并返回 task_id（队列不可用转 503）。"""
    from app.modules.channels import tasks as channel_tasks

    task = getattr(channel_tasks, task_name, None)
    if task is None:  # pragma: no cover - 任务名是模块内常量
        raise AppError(ErrorCode.INTERNAL_ERROR, f"渠道任务不存在：{task_name}")
    try:
        return channel_tasks.dispatch(task, **kwargs)
    except Exception as exc:  # noqa: BLE001 - 队列不可用统一转 503
        logger.exception("投递渠道任务失败：%s", task_name)
        raise AppError(ErrorCode.SERVICE_UNAVAILABLE, "任务队列不可用，请稍后重试") from exc


def _scoped_listing(
    db: Session,
    tenant_id: int,
    listing_id: int,
    snapshot: AccessSnapshot,
    permission: str,
) -> ChannelListing:
    """读取平台商品并校验其店铺在数据范围内（不可见返回 404，不泄漏存在性）。"""
    listing = service.get_listing_or_raise(db, tenant_id, listing_id)
    allowed = service.allowed_store_ids(snapshot.effective, permission)
    if not service.store_in_scope(listing.store_id, allowed):
        raise AppError(ErrorCode.NOT_FOUND, "平台商品不存在或不可见")
    return listing


def _load_tenant_route(center: Session, tenant_id: int) -> Any:
    """读取租户库路由（identity 契约；未实现时返回 503 而不是 500）。"""
    from app.modules.identity.service import load_tenant_db_route

    try:
        route = load_tenant_db_route(center, tenant_id)
    except NotImplementedError as exc:
        raise AppError(ErrorCode.SERVICE_UNAVAILABLE, "租户数据库路由尚未就绪") from exc
    if route is None:
        raise AppError(ErrorCode.TENANT_DATABASE_UNAVAILABLE)
    return route


register_oauth_routes(
    router,
    integration_router,
    tiktok_integration_router,
    tiktok_legacy_router,
)
register_webhook_routes(
    router,
    integration_router,
    tiktok_integration_router,
)

__all__ = [
    "AsyncSyncOut",
    "RevokeLinkOut",
    "TiktokWebhookReceiptOut",
    "WebhookStatusOut",
    "authorize_shopee_store",
    "authorize_shopee_store_link",
    "authorize_tiktok_store",
    "authorize_tiktok_store_link",
    "create_tenant_store",
    "disconnect_shopee_store",
    "gateway_oauth_callback",
    "integration_router",
    "link_channel_listing",
    "list_channel_listings",
    "list_stores",
    "revoke_authorization_link",
    "router",
    "shopee_oauth_callback",
    "shopee_webhook",
    "sync_channel_listings",
    "tiktok_integration_router",
    "tiktok_legacy_router",
    "tiktok_oauth_callback",
    "tiktok_webhook_relay",
    "tiktok_webhook_status",
    "unlink_channel_listing",
]
