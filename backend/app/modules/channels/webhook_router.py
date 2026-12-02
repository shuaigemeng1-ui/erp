"""渠道 Webhook 接收、验签与中继状态路由。"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from fastapi import APIRouter, Depends, Path, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.deps import get_tenant_db, require_permission, tenant_context
from app.core.config import settings as app_settings
from app.core.context import TenantContext
from app.core.errors import AppError, ErrorCode
from app.core.http import ApiEnvelope, IdStr, success
from app.core.mode import ensure_tenant_id_matches
from app.core.permissions import Permission
from app.core.rate_limit import check_sliding_window_rate_limit, client_ip_from_request
from app.modules.access.service import AccessSnapshot
from app.modules.channels.constants import CHANNEL_TIKTOK

logger = logging.getLogger("ventasync.channels.router")


def _router():
    from app.modules.channels import router as channels_router

    return channels_router


class WebhookStatusOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    store_id: IdStr
    enabled: bool = False


class TiktokWebhookReceiptOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    received: bool
    duplicate: bool = False
    mapping_missing: bool = False
    event_id: IdStr | None = None
    external_event_id: str = ""
    reason: str = ""
    status: str = ""


async def shopee_webhook(request: Request) -> dict[str, Any]:
    """Shopee 推送入口：读取原始报文后在线程池中做验签、防重与订单同步触发。"""
    check_sliding_window_rate_limit(
        "webhook:shopee",
        client_ip_from_request(request),
        limit=app_settings.rate_limit_webhook_per_minute,
        fail_open=True,
    )
    raw_body = await request.body()
    signature = (
        request.headers.get("authorization")
        or request.headers.get("x-shopee-signature")
        or ""
    )
    request_url = str(request.url)
    return await run_in_threadpool(_router()._handle_webhook, raw_body, signature, request_url)


def _handle_webhook(raw_body: bytes, signature: str, request_url: str) -> dict[str, Any]:
    """推送处理：验签 → 防重写 webhook_events → 触发订单同步（均在线程池执行）。"""
    rmod = _router()
    service = rmod.service
    try:
        payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AppError(ErrorCode.VALIDATION_ERROR, "推送报文不是合法 JSON") from exc
    if not isinstance(payload, dict):
        raise AppError(ErrorCode.VALIDATION_ERROR, "推送报文格式不正确")
    shop_id = str(payload.get("shop_id") or "").strip()
    if not shop_id:
        logger.warning("Shopee 推送缺少 shop_id，忽略")
        return success({"received": False, "reason": "missing_shop_id"})
    with rmod.center_session() as center:
        context = service.resolve_webhook_store(center, shop_id=shop_id)
        if context is None:
            logger.warning("Shopee 推送的店铺未登记归属，忽略：shop_id=%s", shop_id)
            return success({"received": False, "reason": "unknown_shop"})
        if not service.verify_shopee_webhook(
            context.app,
            request_url=request_url,
            raw_body=raw_body,
            received_signature=signature,
        ):
            raise AppError(ErrorCode.CHANNEL_SIGNATURE_INVALID)
        tenant_status = service.load_tenant_status(center, context.tenant_id)
        route = rmod._load_tenant_route(center, context.tenant_id)
    event_type = service.webhook_event_type(payload)
    dedupe_key = service.webhook_dedupe_key(payload)
    with rmod.tenant_session(route) as db:
        _, duplicate = service.record_webhook_event(
            db,
            context.tenant_id,
            store_id=context.store_id,
            event_type=event_type,
            external_event_id=dedupe_key,
            payload=payload,
            signature_ok=True,
        )
        # 租户暂停时：已验签回调只暂存事件，不改变库存 / 不触发订单同步
        if (
            tenant_status == "active"
            and not duplicate
            and event_type in {"order_status", "order_tracking", "return_update"}
        ):
            try:
                service.enqueue_order_sync(db, context.tenant_id, context.store_id)
            except AppError as exc:
                # 事件已落库（status=received），同步触发失败不向平台返回 5xx
                logger.warning(
                    "推送触发订单同步失败：tenant=%s store=%s code=%s",
                    context.tenant_id,
                    context.store_id,
                    exc.code.value,
                )
        db.commit()
    return success(
        {
            "received": True,
            "event_type": event_type,
            "duplicate": duplicate,
            "tenant_active": tenant_status == "active",
        }
    )


async def tiktok_webhook_relay(request: Request) -> Response:
    """接受 Gateway 已完成 TikTok 验签的事件。

    严格回执（Gateway 只在 received/duplicate 时视为已投递）：
    * 事件 + 订单刷新队列必须在同一租户 MySQL 事务内提交，否则返回 503；
    * 店铺映射缺失返回 503 + ``mapping_missing=true``，Gateway 保持 pending 重试等待修复；
    * 重复事件返回 200 + ``duplicate=true``，不重复递增 generation；
    * 成功返回 200 + ``received=true`` + ``event_id``。
    """
    rmod = _router()
    service = rmod.service
    settings = rmod.settings
    tiktok_webhook = rmod.tiktok_webhook

    check_sliding_window_rate_limit(
        "webhook:tiktok",
        client_ip_from_request(request),
        limit=app_settings.rate_limit_webhook_per_minute,
        fail_open=True,
    )
    raw_body = await request.body()
    if len(raw_body) > 1024 * 1024:
        return rmod._tiktok_receipt(status=413, received=False, reason="payload_too_large")
    timestamp = (request.headers.get("x-gateway-timestamp") or "").strip()
    try:
        timestamp_value = int(timestamp)
    except ValueError:
        return rmod._tiktok_receipt(status=401, received=False, reason="invalid_timestamp")
    if abs(int(time.time()) - timestamp_value) > 300:
        return rmod._tiktok_receipt(status=401, received=False, reason="expired_timestamp")
    received_signature = (request.headers.get("x-gateway-signature") or "").strip()
    raw_tenant_id = (request.headers.get("x-gateway-tenant-id") or "").strip()
    if not raw_tenant_id.isdigit() or int(raw_tenant_id) <= 0:
        return rmod._tiktok_receipt(status=400, received=False, reason="invalid_payload")
    tenant_id = int(raw_tenant_id)
    try:
        ensure_tenant_id_matches(tenant_id)
    except AppError:
        return rmod._tiktok_receipt(status=403, received=False, reason="tenant_mismatch")
    relay_secret = str(
        settings.gateway_webhook_relay_secrets.get(str(tenant_id))
        or getattr(settings, "gateway_webhook_relay_secret", "")
        or ""
    )
    if not tiktok_webhook.verify_relay_signature(
        relay_secret=relay_secret,
        timestamp=timestamp,
        raw_body=raw_body,
        received_signature=received_signature,
    ):
        return rmod._tiktok_receipt(status=401, received=False, reason="invalid_signature")
    try:
        notification_id, type_code, event_type, shop_id, payload = tiktok_webhook.parse_event(
            raw_body
        )
    except (TypeError, ValueError):
        return rmod._tiktok_receipt(status=400, received=False, reason="invalid_payload")
    with rmod.center_session() as center:
        route = rmod._load_tenant_route(center, tenant_id)
        tenant_status = service.load_tenant_status(center, tenant_id)
    if route is None:
        return rmod._tiktok_receipt(
            status=503,
            received=False,
            external_event_id=notification_id,
            reason="tenant_unavailable",
        )
    duplicate = False
    ensured = 0
    order_ids: list[str] = []
    try:
        with rmod.tenant_session(route) as db:
            store = service.find_tiktok_store_by_shop(db, tenant_id, shop_id)
            if store is None:
                logger.warning("TikTok Webhook 未知店铺：tenant=%s shop=%s", tenant_id, shop_id)
                return rmod._tiktok_receipt(
                    status=503,
                    received=False,
                    mapping_missing=True,
                    external_event_id=notification_id,
                )
            sanitized = tiktok_webhook.sanitized_payload(
                notification_id=notification_id,
                type_code=type_code,
                type_name=event_type,
                shop_id=shop_id,
                payload=payload,
            )
            order_ids = list(sanitized.get("order_ids") or [])
            event_id, duplicate = service.record_tiktok_webhook_event(
                db,
                tenant_id,
                store=store,
                notification_id=notification_id,
                event_type=event_type,
                payload=sanitized,
                order_ids=order_ids,
            )
            if duplicate and order_ids:
                from app.modules.tasks.models_tenant import WebhookEvent

                existing_event = db.get(WebhookEvent, int(event_id))
                if existing_event is not None and str(existing_event.status or "") == "received":
                    ensured = service.ensure_tiktok_order_refresh_rows(
                        db, tenant_id, int(store.id), order_ids, reason="webhook_duplicate"
                    )
            elif not duplicate and event_type == "SELLER_DEAUTHORIZATION":
                service.handle_tiktok_deauthorization(db, tenant_id, store)
            db.commit()
    except Exception:  # noqa: BLE001 - 事件/队列未在同一事务提交，必须让 Gateway 重试
        logger.exception("TikTok Webhook relay 持久化失败：tenant=%s", tenant_id)
        return rmod._tiktok_receipt(
            status=503,
            received=False,
            external_event_id=notification_id,
            reason="persist_failed",
        )
    if tenant_status == "active" and order_ids and (not duplicate or ensured > 0):
        try:
            rmod._dispatch_task("process_tiktok_webhook_events", tenant_id=tenant_id)
        except AppError as exc:
            # 事件与刷新队列已提交；Celery 暂时不可用时由调度进程扫描后再唤醒。
            logger.warning("TikTok Webhook 入队失败：tenant=%s code=%s", tenant_id, exc.code.value)
    return rmod._tiktok_receipt(
        status=200,
        received=True,
        duplicate=duplicate,
        event_id=str(event_id),
        external_event_id=notification_id,
    )


def _tiktok_receipt(
    *,
    status: int,
    received: bool,
    duplicate: bool = False,
    mapping_missing: bool = False,
    event_id: str | None = None,
    external_event_id: str = "",
    reason: str = "",
) -> JSONResponse:
    """统一严格回执（状态码 + JSON），由 service.tiktok_webhook_receipt 生成，便于测试。"""
    service = _router().service
    status_code, payload = service.tiktok_webhook_receipt(
        received=received,
        duplicate=duplicate,
        mapping_missing=mapping_missing,
        event_id=event_id,
        external_event_id=external_event_id,
        reason=reason,
    )
    # 解析/鉴权失败需要保留 4xx 状态码，其余由回执语义决定
    if status in (400, 401, 403, 413):
        payload = dict(payload)
        payload.update({"received": False, "duplicate": False, "mapping_missing": False})
        payload["reason"] = reason or payload.get("reason") or "invalid_request"
        payload["status"] = "rejected"
        return JSONResponse(status_code=status, content=payload)
    return JSONResponse(status_code=status_code, content=payload)


def _tiktok_webhook_store(
    db: Session, center: Session, tenant_id: int, store_id: int, snapshot: AccessSnapshot
) -> Any:
    service = _router().service
    allowed = service.allowed_store_ids(snapshot.effective, Permission.STORE_CONNECT.value)
    if not service.store_in_scope(store_id, allowed):
        raise AppError(ErrorCode.NOT_FOUND, "店铺不存在或不可见")
    store = service.get_store_or_raise(db, tenant_id, store_id)
    if store.channel != CHANNEL_TIKTOK:
        raise AppError(ErrorCode.VALIDATION_ERROR, "该店铺不是 TikTok Shop 渠道")
    return store


def tiktok_webhook_status(
    tenant_id: int = Path(ge=1),
    store_id: int = Path(ge=1),
    ctx: TenantContext = Depends(tenant_context),
    db: Session = Depends(get_tenant_db),
    snapshot: AccessSnapshot = Depends(require_permission(Permission.STORE_READ.value)),
) -> dict[str, Any]:
    service = _router().service
    store = service.get_store_or_raise(db, ctx.tenant_id, store_id)
    allowed = service.allowed_store_ids(snapshot.effective, Permission.STORE_READ.value)
    if not service.store_in_scope(store_id, allowed):
        raise AppError(ErrorCode.NOT_FOUND, "店铺不存在或不可见")
    rows = service.list_tiktok_webhook_subscriptions(db, ctx.tenant_id, store_id)
    return success(
        {
            "store_id": str(store_id),
            "enabled": bool(store.webhook_enabled),
            "last_event_at": store.webhook_last_event_at,
            "callback_url": service.tiktok_webhook_callback_url(),
            "subscriptions": [
                {
                    "event_type": row.event_type,
                    "status": row.status,
                    "callback_url": row.callback_url,
                    "last_checked_at": row.last_checked_at,
                    "last_error": row.last_error,
                }
                for row in rows
            ],
        }
    )


def register_webhook_routes(
    router: APIRouter,
    integration_router: APIRouter,
    tiktok_integration_router: APIRouter,
) -> None:
    """挂载 Shopee/TikTok Webhook 接收与状态查询路由。"""
    integration_router.add_api_route(
        "/webhook",
        shopee_webhook,
        methods=["POST"],
        response_model=ApiEnvelope[dict[str, object]],
    )
    tiktok_integration_router.add_api_route(
        "/webhook/relay",
        tiktok_webhook_relay,
        methods=["POST"],
        response_model=TiktokWebhookReceiptOut,
    )
    router.add_api_route(
        "/tenants/{tenant_id}/stores/{store_id}/webhook/status",
        tiktok_webhook_status,
        methods=["GET"],
        summary="TikTok Webhook 状态",
        response_model=ApiEnvelope[WebhookStatusOut],
    )
