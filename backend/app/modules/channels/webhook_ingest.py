"""Shopee / TikTok Webhook 验签、防重落库、补偿元数据与刷新队列入队。"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import AppError, ErrorCode
from app.core.security import utc_now
from app.modules.channels.app_config import ChannelAppConfig
from app.modules.channels.constants import (
    CHANNEL_SHOPEE,
    CHANNEL_TIKTOK,
    CREDENTIAL_STATUS_REVOKED,
    STORE_STATUS_CONNECTED,
    STORE_STATUS_DISCONNECTED,
    normalize_external_id,
)
from app.modules.channels.models_tenant import (
    Store,
    TiktokOrderRefreshQueue,
    TiktokWebhookSubscription,
)
from app.modules.channels.shopee.signature import verify_webhook_signature
from app.modules.channels.tiktok.client import TikTokClient

logger = logging.getLogger("ventasync.channels")

WEBHOOK_COMPENSATION_MIN_AGE_SECONDS = 120
WEBHOOK_COMPENSATION_MAX_ATTEMPTS = 5
WEBHOOK_COMPENSATION_META_KEY = "_channel_compensation"
COMPENSATION_ORDER_EVENT_TYPES: frozenset[str] = frozenset(
    {"order_status", "order_tracking", "return_update"}
)

TIKTOK_WEBHOOK_EVENT_TYPES = (
    "ORDER_STATUS_CHANGE",
    "RECIPIENT_ADDRESS_UPDATE",
    "PACKAGE_UPDATE",
    "CANCELLATION_STATUS_CHANGE",
    "RETURN_STATUS_CHANGE",
    "SELLER_DEAUTHORIZATION",
    "UPCOMING_AUTHORIZATION_EXPIRATION",
)

TIKTOK_REFRESH_STATUS_DUE = ("pending", "retry_wait")
TIKTOK_REFRESH_STATUS_ACTIVE = ("pending", "processing", "retry_wait")
TIKTOK_REFRESH_STATUS_DEAD = "dead"
TIKTOK_REFRESH_STATUS_IDLE = "idle"


def _svc():
    from app.modules.channels import service

    return service


@dataclass(frozen=True, slots=True)
class WebhookContext:
    """推送回调定位到的租户 / 店铺 / 应用环境。"""

    tenant_id: int
    store_id: int
    environment: str
    app: ChannelAppConfig


# --------------------------------------------------------------------------- Shopee Webhook
def webhook_event_type(payload: Mapping[str, Any] | None) -> str:
    """识别 Shopee 推送类型（参考 ventasync 的 code / ordersn 判别规则）。"""
    data = (payload or {}).get("data")
    data = data if isinstance(data, Mapping) else {}
    code = (payload or {}).get("code")
    if data.get("item_id") is not None and data.get("item_status") is not None:
        return "item_status"
    if str(code) == "4" and data.get("ordersn"):
        return "order_tracking"
    if str(code) == "29":
        return "return_update"
    if data.get("ordersn"):
        return "order_status"
    if code is not None:
        return f"code_{code}"
    return "unknown"


def webhook_dedupe_key(payload: Mapping[str, Any] | None) -> str:
    """推送事件防重键：同店铺同业务状态重复推送只处理一次（不含时间戳）。"""
    data = (payload or {}).get("data")
    data = data if isinstance(data, Mapping) else {}
    business_fields = {
        key: data.get(key)
        for key in (
            "ordersn",
            "order_status",
            "status",
            "return_sn",
            "return_status",
            "item_id",
            "item_status",
        )
        if data.get(key) is not None
    }
    canonical = {
        "channel": CHANNEL_SHOPEE,
        "code": (payload or {}).get("code"),
        "shop_id": (payload or {}).get("shop_id"),
        "data": business_fields,
    }
    raw = json.dumps(canonical, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def webhook_candidate_urls(request_url: str) -> list[str]:
    """推送验签可能的回调地址写法（含 http/https 互换、去掉查询串）。"""
    urls: list[str] = []
    for url in (request_url, request_url.split("?")[0]):
        if not url:
            continue
        urls.append(url)
        if url.startswith("http://"):
            urls.append("https://" + url[len("http://") :])
        elif url.startswith("https://"):
            urls.append("http://" + url[len("https://") :])
    return list(dict.fromkeys(urls))


def verify_shopee_webhook(
    config: ChannelAppConfig,
    *,
    request_url: str,
    raw_body: bytes,
    received_signature: str,
) -> bool:
    """用平台应用密钥校验推送签名（推送密钥优先，缺省回退合作方密钥）。"""
    secrets = [item for item in (config.partner_secret, config.partner_key) if item]
    for secret in secrets:
        if verify_webhook_signature(
            secret, webhook_candidate_urls(request_url), raw_body, received_signature
        ):
            return True
    return False


def resolve_webhook_store(
    center: Session, *, shop_id: str
) -> WebhookContext | None:
    """按推送里的 shop_id 从中心库归属登记定位租户 / 店铺（不信任请求体租户）。"""
    external_id = normalize_external_id(shop_id)
    if not external_id:
        return None
    svc = _svc()
    entries = svc.repo.list_registry_by_external(center, CHANNEL_SHOPEE, external_id)
    for entry in entries:
        if entry.status != "bound" or not entry.tenant_id or not entry.store_id:
            continue
        config = svc.load_channel_app(center, CHANNEL_SHOPEE, entry.environment)
        if config is None or not config.configured:
            continue
        return WebhookContext(
            tenant_id=int(entry.tenant_id),
            store_id=int(entry.store_id),
            environment=entry.environment,
            app=config,
        )
    return None


# --------------------------------------------------------------------------- Webhook 补偿（纯逻辑）
def webhook_event_due(
    received_at: datetime | None,
    *,
    now: datetime | None = None,
    min_age_seconds: int = WEBHOOK_COMPENSATION_MIN_AGE_SECONDS,
) -> bool:
    """事件是否已超过「未处理宽限时间」，可以进入补偿（纯函数）。"""
    if received_at is None:
        return False
    current = now or utc_now()
    if received_at.tzinfo is not None:
        received_at = received_at.astimezone(UTC).replace(tzinfo=None)
    cutoff = current - timedelta(seconds=max(0, int(min_age_seconds)))
    return received_at <= cutoff


def compensation_meta(payload: Mapping[str, Any] | None) -> dict[str, Any]:
    """读取事件 payload 中的补偿元数据（无则返回空字典）。"""
    if not isinstance(payload, Mapping):
        return {}
    meta = payload.get(WEBHOOK_COMPENSATION_META_KEY)
    return dict(meta) if isinstance(meta, Mapping) else {}


def plan_compensation_attempt(
    attempts: Any,
    error: str = "",
    *,
    max_attempts: int = WEBHOOK_COMPENSATION_MAX_ATTEMPTS,
) -> dict[str, Any]:
    """计算下一次补偿结果：返回新的 attempts、是否达到上限及目标状态。"""
    current = 0
    try:
        current = max(0, int(attempts or 0))
    except (TypeError, ValueError):
        current = 0
    next_attempts = current + 1
    limit = max(1, int(max_attempts))
    failed = next_attempts >= limit
    return {
        "attempts": next_attempts,
        "failed": failed,
        "status": "failed" if failed else "received",
        "last_error": (error or "")[:500],
    }


def merge_compensation_meta(
    payload: Mapping[str, Any] | None,
    *,
    attempts: int,
    last_error: str = "",
    attempted_at: datetime | None = None,
    last_result: str = "",
) -> dict[str, Any]:
    """把补偿元数据合并回事件 payload（保留原始业务字段，不新增表列）。"""
    base: dict[str, Any] = dict(payload) if isinstance(payload, Mapping) else {}
    meta = compensation_meta(base)
    meta["attempts"] = max(0, int(attempts))
    meta["last_error"] = (last_error or "")[:500]
    meta["last_attempt_at"] = (attempted_at or utc_now()).isoformat()
    if last_result:
        meta["last_result"] = last_result
    base[WEBHOOK_COMPENSATION_META_KEY] = meta
    return base


# --------------------------------------------------------------------------- TikTok Webhook
def find_tiktok_store_by_shop(db: Session, tenant_id: int, platform_shop_id: str) -> Store | None:
    shop_id = normalize_external_id(platform_shop_id)
    if not shop_id:
        return None
    return _svc().repo.find_store_by_external(db, tenant_id, CHANNEL_TIKTOK, shop_id)


def _tiktok_refresh_row(
    db: Session, tenant_id: int, store_id: int, external_order_no: str
) -> TiktokOrderRefreshQueue | None:
    return _svc().repo.get_tiktok_refresh_row(db, tenant_id, store_id, external_order_no)


def enqueue_tiktok_order_refresh(
    db: Session, tenant_id: int, store_id: int, external_order_no: str, *, reason: str = "webhook"
) -> bool:
    """同一订单只保留一行；新事件原子递增 generation 并把队列置回 pending。

    * 用单条 ``UPDATE ... generation = generation + 1`` 原子递增，避免并发 Webhook 丢版本；
    * 若该订单正被 Worker 外呼处理（processing），新事件会清空租约并回到 pending，
      Worker 完成时因 generation/lease_token 不匹配而无法确认旧版本；
    * 首次插入遇到唯一键竞争时回退为更新，保证不重复建行。
    """
    order_no = str(external_order_no or "").strip()[:64]
    if not order_no:
        return False
    _svc().repo.enqueue_tiktok_refresh_row(
        db,
        int(tenant_id),
        int(store_id),
        order_no,
        now=utc_now(),
        reason=str(reason or "webhook")[:1000],
    )
    return True


def ensure_tiktok_order_refresh_rows(
    db: Session,
    tenant_id: int,
    store_id: int,
    order_ids: Sequence[str],
    *,
    reason: str = "webhook_duplicate",
) -> int:
    """Gateway 重复投递时补建缺失队列行（不递增已有行 generation，避免重复放大版本）。"""
    svc = _svc()
    created = 0
    now = utc_now()
    for order_id in order_ids:
        order_no = str(order_id or "").strip()[:64]
        if not order_no:
            continue
        row = svc.repo.get_tiktok_refresh_row(db, int(tenant_id), int(store_id), order_no)
        if row is not None:
            if str(row.status or "") == TIKTOK_REFRESH_STATUS_DEAD:
                svc.enqueue_tiktok_order_refresh(
                    db, int(tenant_id), int(store_id), order_no, reason=reason
                )
            continue
        svc.repo.create_tiktok_refresh_row(
            db,
            int(tenant_id),
            int(store_id),
            order_no,
            now=now,
            reason=str(reason or "webhook_duplicate")[:1000],
        )
        created += 1
    db.flush()
    return created


def mark_tiktok_webhook_events_processed(
    db: Session,
    tenant_id: int,
    *,
    store_id: int,
    order_ids: Sequence[str],
    limit: int = 200,
) -> int:
    """订单刷新成功后把关联的 received 事件标为 processed（按 payload.order_ids 关联）。"""
    wanted = {str(item).strip() for item in order_ids if str(item or "").strip()}
    if not wanted:
        return 0
    rows = _svc().repo.list_received_webhook_events(
        db,
        int(tenant_id),
        channel=CHANNEL_TIKTOK,
        store_id=int(store_id),
        limit=limit,
    )
    count = 0
    now = utc_now()
    for event in rows:
        payload = event.payload if isinstance(event.payload, dict) else {}
        event_order_ids = {
            str(item).strip() for item in (payload.get("order_ids") or []) if str(item or "").strip()
        }
        if event_order_ids & wanted:
            event.status = "processed"
            event.processed_at = now
            count += 1
    db.flush()
    return count


def tiktok_webhook_receipt(
    *,
    received: bool,
    duplicate: bool,
    mapping_missing: bool,
    event_id: str | int | None,
    external_event_id: str,
    reason: str = "",
) -> tuple[int, dict[str, Any]]:
    """构造 relay 严格回执（状态码 + JSON）：Gateway 只在 received/duplicate 时视为已投递。

    * ``received=true`` → HTTP 200（新建或重复已持久化）；
    * ``mapping_missing=true`` → HTTP 503（网关保持 pending 重试，等待店铺映射修复）；
    * 其它失败（持久化失败等）→ HTTP 503，明确 reason，绝不返回 200。
    """
    event_text = str(event_id if event_id is not None else external_event_id or "")
    if mapping_missing:
        return 503, {
            "received": False,
            "duplicate": False,
            "mapping_missing": True,
            "event_id": event_text,
            "external_event_id": str(external_event_id or ""),
            "reason": "mapping_missing",
            "status": "mapping_missing",
        }
    if received:
        return 200, {
            "received": True,
            "duplicate": bool(duplicate),
            "mapping_missing": False,
            "event_id": event_text,
            "external_event_id": str(external_event_id or ""),
            "reason": "",
            "status": "duplicate" if duplicate else "received",
        }
    return 503, {
        "received": False,
        "duplicate": bool(duplicate),
        "mapping_missing": False,
        "event_id": event_text,
        "external_event_id": str(external_event_id or ""),
        "reason": (reason or "persist_failed")[:200],
        "status": "failed",
    }


def record_tiktok_webhook_event(
    db: Session,
    tenant_id: int,
    *,
    store: Store,
    notification_id: str,
    event_type: str,
    payload: dict[str, Any],
    order_ids: Sequence[str],
) -> tuple[int, bool]:
    """在同一租户 MySQL 事务内持久化事件 + 订单刷新队列（严格回执依赖此事务）。

    * 订单类事件只落到 ``received``：由 Worker 刷新出业务结果后再标 ``processed``；
    * 非订单类事件（解绑、到期提醒等）标记 processed/ignored，避免历史对账反复入队；
    * 重复事件直接返回 duplicate，不重复递增 generation / 不重复入队。
    """
    from app.modules.tasks.service import mark_webhook_event
    from app.modules.tasks.service import record_webhook_event as tasks_record

    event_id, duplicate = tasks_record(
        db,
        tenant_id=tenant_id,
        channel=CHANNEL_TIKTOK,
        store_id=int(store.id),
        event_type=event_type,
        external_event_id=notification_id,
        signature_ok=True,
        payload=payload,
    )
    if duplicate:
        return event_id, True
    store.webhook_last_event_at = utc_now()
    store.webhook_enabled = True
    svc = _svc()
    if order_ids:
        for order_id in order_ids:
            svc.enqueue_tiktok_order_refresh(db, tenant_id, int(store.id), order_id, reason=event_type)
    else:
        mark_webhook_event(
            db,
            tenant_id=tenant_id,
            event_id=event_id,
            status="processed" if event_type == "SELLER_DEAUTHORIZATION" else "ignored",
        )
    db.flush()
    return event_id, False


def handle_tiktok_deauthorization(db: Session, tenant_id: int, store: Store) -> None:
    """授权被平台撤销：停止继续调用 seller-scoped API。"""
    svc = _svc()
    store.status = STORE_STATUS_DISCONNECTED
    store.disconnected_at = utc_now()
    store.webhook_enabled = False
    credential = svc.repo.get_credential(db, tenant_id, int(store.id))
    if credential is not None:
        credential.status = CREDENTIAL_STATUS_REVOKED
        credential.last_error = "TikTok seller deauthorization webhook"
    svc.repo.disable_tiktok_webhook_subscriptions(
        db, tenant_id, int(store.id), last_error="seller deauthorization"
    )
    db.flush()


def tiktok_webhook_callback_url() -> str:
    configured = str(getattr(settings, "gateway_webhook_callback_url", "") or "").strip()
    if configured:
        return configured
    base = str(getattr(settings, "gateway_base_url", "") or "").strip().rstrip("/")
    if base:
        return f"{base}/api/v1/gateway/webhooks/tiktok"
    return ""


def register_gateway_webhook_shop(store: Store) -> None:
    """Tell gateway that this platform shop belongs to the current instance."""
    gateway_base = str(getattr(settings, "gateway_base_url", "") or "").strip().rstrip("/")
    token = str(getattr(settings, "gateway_instance_token", "") or "").strip()
    if not gateway_base or not token:
        raise AppError(ErrorCode.SERVICE_UNAVAILABLE, "未配置 Gateway，无法注册 Webhook 店铺")
    import httpx

    response = httpx.post(
        f"{gateway_base}/api/v1/gateway/instance/webhook-shops",
        headers={"x-gateway-instance-token": token},
        json={"store_id": int(store.id), "platform_shop_id": store.external_store_id},
        timeout=float(getattr(settings, "gateway_timeout_seconds", 5.0)),
    )
    if response.status_code >= 400:
        raise AppError(ErrorCode.SERVICE_UNAVAILABLE, f"Gateway 店铺注册失败：HTTP {response.status_code}")


def unregister_gateway_webhook_shop(store: Store) -> None:
    gateway_base = str(getattr(settings, "gateway_base_url", "") or "").strip().rstrip("/")
    token = str(getattr(settings, "gateway_instance_token", "") or "").strip()
    if not gateway_base or not token:
        return
    import httpx

    httpx.delete(
        f"{gateway_base}/api/v1/gateway/instance/webhook-shops/{store.external_store_id}",
        headers={"x-gateway-instance-token": token},
        timeout=float(getattr(settings, "gateway_timeout_seconds", 5.0)),
    )


def enable_tiktok_webhook(center: Session, db: Session, tenant_id: int, store: Store) -> dict[str, Any]:
    if store.channel != CHANNEL_TIKTOK or store.status != STORE_STATUS_CONNECTED:
        raise AppError(ErrorCode.VALIDATION_ERROR, "店铺不是已连接的 TikTok 店铺")
    callback_url = tiktok_webhook_callback_url()
    if not callback_url:
        raise AppError(ErrorCode.SERVICE_UNAVAILABLE, "未配置 TikTok Webhook 回调地址")
    svc = _svc()
    register_gateway_webhook_shop(store)
    client = svc.build_tiktok_client(center, db, tenant_id, store)
    errors: dict[str, str] = {}
    for event_type in TIKTOK_WEBHOOK_EVENT_TYPES:
        try:
            client.update_shop_webhook(event_type=event_type, address=callback_url)
        except Exception as exc:  # noqa: BLE001 - per-topic failure is reported, not rolled back
            errors[event_type] = str(exc)[:500]
    observed = _tiktok_observed_webhooks(client)
    now = utc_now()
    for event_type in TIKTOK_WEBHOOK_EVENT_TYPES:
        status = "error" if event_type in errors or observed.get(event_type) != callback_url else "enabled"
        last_error = errors.get(event_type) or (
            "" if observed.get(event_type) == callback_url else "平台实际订阅地址不一致"
        )
        svc.repo.upsert_tiktok_webhook_subscription(
            db,
            tenant_id,
            int(store.id),
            event_type=event_type,
            callback_url=callback_url,
            status=status,
            last_checked_at=now,
            last_error=last_error,
        )
    store.webhook_enabled = not errors
    db.flush()
    return {
        "callback_url": callback_url,
        "enabled": not errors,
        "errors": errors,
        "observed": observed,
    }


def _tiktok_observed_webhooks(client: TikTokClient) -> dict[str, str]:
    try:
        payload = client.get_shop_webhooks()
    except Exception:  # noqa: BLE001
        return {}
    data = payload.get("data") if isinstance(payload, Mapping) else None
    rows = data.get("webhooks") if isinstance(data, Mapping) else None
    if not isinstance(rows, Sequence):
        return {}
    result: dict[str, str] = {}
    for row in rows:
        if isinstance(row, Mapping):
            event_type = str(row.get("event_type") or "").strip()
            address = str(row.get("address") or "").strip()
            if event_type and address:
                result[event_type] = address
    return result


def disable_tiktok_webhook(center: Session, db: Session, tenant_id: int, store: Store) -> dict[str, Any]:
    svc = _svc()
    client = svc.build_tiktok_client(center, db, tenant_id, store)
    errors: dict[str, str] = {}
    for event_type in TIKTOK_WEBHOOK_EVENT_TYPES:
        try:
            client.delete_shop_webhook(event_type=event_type)
        except Exception as exc:  # noqa: BLE001
            errors[event_type] = str(exc)[:500]
    svc.repo.disable_tiktok_webhook_subscriptions(db, tenant_id, int(store.id), last_error="")
    store.webhook_enabled = False
    try:
        unregister_gateway_webhook_shop(store)
    except Exception:  # noqa: BLE001 - platform unsubscribe is authoritative
        pass
    db.flush()
    return {"enabled": False, "errors": errors}


def list_tiktok_webhook_subscriptions(db: Session, tenant_id: int, store_id: int) -> list[TiktokWebhookSubscription]:
    return _svc().repo.list_tiktok_webhook_subscriptions(db, tenant_id, store_id)


def record_webhook_event(
    db: Session,
    tenant_id: int,
    *,
    store_id: int,
    event_type: str,
    external_event_id: str,
    payload: Mapping[str, Any],
    signature_ok: bool = True,
) -> tuple[int | None, bool]:
    """写入 ``webhook_events`` 并防重；返回 ``(event_id, 是否重复)``。

    优先调用 tasks 模块的 ``record_webhook_event``；未实现时回落到模型写入，
    两者都不可用时只记录日志（回调仍返回 200，由平台重试机制兜底）。
    """
    try:
        from app.modules.tasks.service import record_webhook_event as tasks_record

        event_id, duplicate = tasks_record(
            db,
            tenant_id=tenant_id,
            channel=CHANNEL_SHOPEE,
            store_id=store_id,
            event_type=event_type,
            external_event_id=external_event_id,
            signature_ok=signature_ok,
            payload=dict(payload),
        )
        return int(event_id), bool(duplicate)
    except (ImportError, NotImplementedError):
        pass
    except TypeError as exc:
        logger.warning("tasks.service.record_webhook_event 签名不匹配，回落到模型写入：%s", exc)
    except Exception:  # noqa: BLE001 - 回调不因任务模块异常而丢失
        logger.exception("写 webhook_events 失败（tasks.service）")
        db.rollback()
        return None, False
    svc = _svc()
    try:
        existing = svc.repo.find_webhook_event_by_external(
            db,
            tenant_id,
            channel=CHANNEL_SHOPEE,
            external_event_id=external_event_id,
        )
        if existing is not None:
            return int(existing.id), True
        event = svc.repo.create_webhook_event(
            db,
            tenant_id,
            channel=CHANNEL_SHOPEE,
            store_id=store_id,
            event_type=event_type,
            external_event_id=external_event_id,
            signature_ok=signature_ok,
            payload=dict(payload),
            received_at=utc_now(),
        )
        return int(event.id), False
    except Exception:  # noqa: BLE001 - 表未迁移 / 字段不一致时不阻塞回调
        logger.exception("写 webhook_events 失败（模型回落）")
        db.rollback()
        return None, False


def enqueue_order_sync(
    db: Session, tenant_id: int, store_id: int, *, triggered_by: str = "webhook"
) -> int | None:
    """验签 + 防重后触发订单同步（sales 未注册时记录日志，不崩溃）。"""
    from app.shared.contracts.sales_port import call_enqueue_order_sync

    try:
        result = call_enqueue_order_sync(
            db, tenant_id=tenant_id, store_id=store_id, triggered_by=triggered_by
        )
        return int(result) if result else None
    except (ImportError, NotImplementedError):
        logger.warning("sales.service.enqueue_order_sync 尚未就绪，跳过订单同步触发")
        return None
