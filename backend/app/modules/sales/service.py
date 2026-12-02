"""销售服务门面：订单查询、跨模块依赖桥接，并聚合订单闭环与库存推送子服务。

跨模块固定契约（docs/architecture.md，签名不得修改）：
* ``enqueue_order_sync``：供渠道回调调用，返回 ``sync_run_id``。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import bindparam, select, text
from sqlalchemy.orm import Session

from app.core.access import EffectivePermissions
from app.core.errors import AppError, ErrorCode, ScopeDeniedError
from app.db.base import utcnow
from app.modules.sales import repository
from app.modules.sales.models_tenant import (
    Order,
    OrderItem,
    OrderStatusHistory,
    OrderStockEffect,
    OrderSyncCheckpoint,
)
from app.modules.sales.order_mapping import (
    MAPPING_AMBIGUOUS,
    MAPPING_MAPPED,
    MAPPING_MISSING,
)
from app.modules.sales.order_sync import (
    SOURCE_MANUAL,
    SOURCE_SYNC,
    SOURCE_WEBHOOK,
    apply_order_stock_effects,
    ingest_platform_orders,
    normalize_order_from_raw,
    retry_pending_stock_effects,
    summarize_ingest,
)
from app.modules.sales.order_sync import (
    _abnormal_reasons as _abnormal_reasons,
)
from app.modules.sales.order_sync import (
    _enqueue_normalize_retry as _enqueue_normalize_retry,
)
from app.modules.sales.order_sync import (
    _mark_order_mapping_conflict as _mark_order_mapping_conflict,
)
from app.modules.sales.order_sync import (
    _older_platform_snapshot as _older_platform_snapshot,
)
from app.modules.sales.order_sync import (
    _persist_platform_raw as _persist_platform_raw,
)
from app.modules.sales.order_sync import (
    _record_status_change as _record_status_change,
)
from app.modules.sales.order_sync import (
    _stable_order_items as _stable_order_items,
)
from app.modules.sales.order_sync import (
    _status_source as _status_source,
)
from app.modules.sales.order_sync import (
    _upsert_order as _upsert_order,
)
from app.modules.sales.order_sync import (
    _upsert_order_items as _upsert_order_items,
)
from app.modules.sales.stock_push import (
    MAX_PUSH_SKU_IDS,
    StockPushItem,
    build_stock_push_items,
    enqueue_stock_push,
    stock_push_lock_name,
)
from app.modules.sales.stock_push import (
    _available_quantity_map as _available_quantity_map,
)
from app.modules.sales.stock_push import (
    _list_mapped_listings as _list_mapped_listings,
)
from app.modules.sales.stock_push import (
    _pending_push_event as _pending_push_event,
)
from app.modules.tasks import service as tasks_service

logger = logging.getLogger("ventasync.sales.service")

DEFAULT_SYNC_LOOKBACK_DAYS = 14


class DependencyUnavailable(RuntimeError):
    """跨模块依赖尚未就绪（并行开发期或部署顺序问题），任务可重试。"""


@dataclass(frozen=True, slots=True)
class OrderDetail:
    """订单详情聚合（明细 + 状态历史 + 库存影响）。"""

    order: Order
    items: tuple[OrderItem, ...]
    history: tuple[OrderStatusHistory, ...]
    effects: tuple[OrderStockEffect, ...]


# --------------------------------------------------------------------------- 固定契约与查询
def enqueue_order_sync(
    db: Session,
    *,
    tenant_id: int,
    store_id: int,
    triggered_by: str = "webhook",
) -> int:
    """供渠道回调调用：登记订单同步任务并投递 Outbox，返回 ``sync_run_id``。"""
    if not store_id or store_id <= 0:
        raise AppError(ErrorCode.VALIDATION_ERROR, "同步订单必须指定店铺")
    return tasks_service.request_sync_run(
        db,
        tenant_id=tenant_id,
        job_type=tasks_service.JOB_ORDER_SYNC,
        store_id=store_id,
        triggered_by=triggered_by,
        requested_by=None,
    )


def request_manual_order_sync(
    db: Session,
    *,
    tenant_id: int,
    store_id: int | None,
    effective: EffectivePermissions,
    actor_id: int,
) -> int:
    """手动同步（202 接口）：先按数据范围校验，再建任务与审计。"""
    if store_id is not None:
        if not effective.covers("order.sync", store_id=store_id):
            raise ScopeDeniedError("无权同步该店铺的订单")
        store = _load_store(db, tenant_id=tenant_id, store_id=store_id)
        if store is None:
            raise AppError(ErrorCode.NOT_FOUND, "店铺不存在或不可见")
        if getattr(store, "status", "connected") != "connected":
            raise AppError(ErrorCode.STORE_NOT_CONNECTED)
    run_id = tasks_service.request_sync_run(
        db,
        tenant_id=tenant_id,
        job_type=tasks_service.JOB_ORDER_SYNC,
        store_id=store_id,
        triggered_by="manual",
        requested_by=actor_id,
    )
    tasks_service.record_audit(
        db,
        tenant_id=tenant_id,
        action="order.sync",
        resource_type="sync_run",
        resource_id=run_id,
        actor_id=actor_id,
        summary="手动同步订单",
        payload={"store_id": store_id},
    )
    return run_id


def list_order_page(
    db: Session,
    *,
    tenant_id: int,
    effective: EffectivePermissions,
    page: int = 1,
    page_size: int = 20,
    status: str | None = None,
    store_id: int | None = None,
    q: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
) -> tuple[list[Order], int]:
    """订单分页列表：按 ``order.read`` 的店铺数据范围过滤（空范围 = 看不到任何订单）。"""
    allowed = effective.allowed_ids("order.read", "stores")
    if store_id is not None:
        if allowed is not None and store_id not in allowed:
            raise ScopeDeniedError("无权查看该店铺的订单")
        store_ids: list[int] | None = [store_id]
    elif allowed is None:
        store_ids = None
    else:
        store_ids = sorted(allowed)
        if not store_ids:
            return [], 0
    return repository.list_orders(
        db,
        tenant_id,
        store_ids=store_ids,
        status=status,
        q=q,
        date_from=date_from,
        date_to=date_to,
        page=page,
        page_size=page_size,
    )


def load_order_detail(
    db: Session,
    *,
    tenant_id: int,
    effective: EffectivePermissions,
    order_id: int,
) -> OrderDetail:
    """订单详情：对象不可见（不存在或不在数据范围内）统一返回 404。"""
    allowed = effective.allowed_ids("order.read", "stores")
    order = repository.get_order(db, tenant_id, order_id)
    if order is None or (allowed is not None and int(order.store_id) not in allowed):
        raise AppError(ErrorCode.ORDER_NOT_FOUND)
    return OrderDetail(
        order=order,
        items=tuple(repository.list_order_items(db, tenant_id, order_id)),
        history=tuple(repository.list_status_history(db, tenant_id, order_id)),
        effects=tuple(repository.list_stock_effects(db, tenant_id, order_id)),
    )


# --------------------------------------------------------------------------- 内部：跨模块依赖
def _resolve_sku_mapping(
    db: Session,
    *,
    tenant_id: int,
    store_id: int,
    keys: list[tuple[str, str]],
) -> dict[tuple[str, str], tuple[int | None, str]]:
    """解析平台商品 → 本地 SKU 映射（优先渠道服务，回落到文档化只读查询）。"""
    unique_keys = list(dict.fromkeys((str(a), str(b)) for a, b in keys))
    if not unique_keys:
        return {}
    try:
        from app.modules.channels.service import resolve_listings_sku as batch_resolver
    except (ImportError, AttributeError):
        batch_resolver = None
    if batch_resolver is not None:
        resolved = batch_resolver(db, tenant_id, store_id, unique_keys) or {}
        result: dict[tuple[str, str], tuple[int | None, str]] = {}
        for key, value in resolved.items():
            sku_id, _product_id = _unpack_mapping(value)
            result[(str(key[0]), str(key[1]))] = (sku_id, MAPPING_MISSING)
        for key in unique_keys:
            result.setdefault(key, (None, MAPPING_MISSING))
        return result
    return _resolve_sku_mapping_via_sql(
        db, tenant_id=tenant_id, store_id=store_id, keys=unique_keys
    )


def _unpack_mapping(value: Any) -> tuple[int | None, int | None]:
    if isinstance(value, dict):
        sku_id = value.get("sku_id")
        product_id = value.get("product_id")
    elif isinstance(value, (tuple, list)) and len(value) >= 2:
        sku_id, product_id = value[0], value[1]
    else:
        return None, None
    return (
        int(sku_id) if sku_id else None,
        int(product_id) if product_id else None,
    )


def _resolve_sku_mapping_via_sql(
    db: Session,
    *,
    tenant_id: int,
    store_id: int,
    keys: list[tuple[str, str]],
) -> dict[tuple[str, str], tuple[int | None, str]]:
    """只读查询渠道映射表（表与字段见 docs/data-model.md「店铺与平台商品」）。"""
    result: dict[tuple[str, str], tuple[int | None, str]] = {
        key: (None, MAPPING_MISSING) for key in keys
    }
    item_ids = sorted({key[0] for key in keys})
    if not item_ids:
        return result
    statement = text(
        """
        SELECT cl.external_item_id AS external_item_id,
               cl.external_sku_id AS external_sku_id,
               cll.sku_id AS sku_id,
               cll.link_status AS link_status
        FROM channel_listings AS cl
        JOIN channel_listing_links AS cll
          ON cll.listing_id = cl.id AND cll.tenant_id = cl.tenant_id
        WHERE cl.tenant_id = :tenant_id
          AND cl.store_id = :store_id
          AND cl.external_item_id IN :item_ids
        """
    ).bindparams(bindparam("item_ids", expanding=True))
    rows = db.execute(
        statement,
        {
            "tenant_id": int(tenant_id),
            "store_id": int(store_id),
            "item_ids": item_ids,
        },
    ).mappings()
    for row in rows:
        key = (str(row["external_item_id"] or ""), str(row["external_sku_id"] or ""))
        if key not in result:
            continue
        link_status = str(row["link_status"] or "")
        sku_id = int(row["sku_id"]) if row["sku_id"] else None
        if sku_id:
            result[key] = (sku_id, MAPPING_MAPPED)
        elif link_status == "ambiguous":
            result[key] = (None, MAPPING_AMBIGUOUS)
        else:
            result[key] = (None, MAPPING_MISSING)
    return result


def _apply_balance_delta(db: Session, **kwargs: Any) -> int:
    """调用库存契约 ``inventory.service.apply_balance_delta``（延迟 import）。"""
    try:
        from app.modules.inventory.service import apply_balance_delta
    except ImportError as exc:  # pragma: no cover - 并行开发期
        raise DependencyUnavailable(
            "库存服务尚未就绪：inventory.service.apply_balance_delta 不可导入"
        ) from exc
    try:
        return int(apply_balance_delta(db, **kwargs))
    except NotImplementedError as exc:  # pragma: no cover - 并行开发期
        raise DependencyUnavailable(
            "库存服务尚未实现：inventory.service.apply_balance_delta 仍为占位实现"
        ) from exc


def _load_store(db: Session, *, tenant_id: int, store_id: int) -> Any | None:
    """读取店铺信息（延迟 import 渠道契约）。"""
    try:
        from app.modules.channels.service import load_store
    except ImportError:  # pragma: no cover - 并行开发期
        return _load_store_via_sql(db, tenant_id=tenant_id, store_id=store_id)
    try:
        return load_store(db, tenant_id, store_id)
    except NotImplementedError:  # pragma: no cover
        return _load_store_via_sql(db, tenant_id=tenant_id, store_id=store_id)


def _load_store_via_sql(db: Session, *, tenant_id: int, store_id: int) -> Any | None:
    """只读查询店铺（字段见 docs/data-model.md），返回简单命名空间对象。"""
    row = (
        db.execute(
            text(
                """
                SELECT id, channel, name, status, region
                FROM stores
                WHERE tenant_id = :tenant_id AND id = :store_id
                """
            ),
            {"tenant_id": int(tenant_id), "store_id": int(store_id)},
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    return _StoreRow(
        id=int(row["id"]),
        channel=str(row["channel"] or ""),
        name=str(row["name"] or ""),
        status=str(row["status"] or ""),
        region=str(row.get("region") or ""),
    )


@dataclass(frozen=True, slots=True)
class _StoreRow:
    id: int
    channel: str
    name: str
    status: str
    region: str


def mark_store_synced(db: Session, *, tenant_id: int, store_id: int) -> None:
    """标记店铺同步时间（延迟 import 渠道契约，未实现时忽略）。"""
    try:
        from app.modules.channels.service import mark_store_synced as channel_mark
    except ImportError:  # pragma: no cover - 并行开发期
        return
    try:
        channel_mark(db, tenant_id, store_id)
    except NotImplementedError:  # pragma: no cover
        logger.debug("渠道模块尚未实现 mark_store_synced，跳过店铺同步时间更新")


def resolve_default_stock_place(db: Session, tenant_id: int) -> int | None:
    """默认库存地点：订单库存影响先统一作用在默认地点（无则退回第一个地点）。"""
    row = db.execute(
        text(
            """
            SELECT id FROM stock_places
            WHERE tenant_id = :tenant_id AND is_default = 1
            ORDER BY id ASC LIMIT 1
            """
        ),
        {"tenant_id": int(tenant_id)},
    ).first()
    if row is None:
        row = db.execute(
            text(
                "SELECT id FROM stock_places WHERE tenant_id = :tenant_id ORDER BY id ASC LIMIT 1"
            ),
            {"tenant_id": int(tenant_id)},
        ).first()
    return int(row[0]) if row is not None else None


def sync_since_default(
    db: Session,
    *,
    tenant_id: int,
    store_id: int | None = None,
    channel: str | None = None,
    environment: str | None = None,
    lookback_days: int = DEFAULT_SYNC_LOOKBACK_DAYS,
) -> datetime:
    """只使用指定店铺渠道环境的成功水位；缺少完整作用域时回看初始窗口。"""
    if store_id is not None and channel and environment:
        checkpoint = (
            db.execute(
                select(OrderSyncCheckpoint).where(
                    OrderSyncCheckpoint.tenant_id == tenant_id,
                    OrderSyncCheckpoint.store_id == store_id,
                    OrderSyncCheckpoint.channel == channel,
                    OrderSyncCheckpoint.environment == environment,
                )
            ).scalar_one_or_none()
        )
        if checkpoint is not None:
            if checkpoint.window_start is not None:
                return checkpoint.window_start
            if checkpoint.watermark is not None:
                return checkpoint.watermark - timedelta(hours=2)
    return utcnow() - timedelta(days=lookback_days)


def export_orders_rows(
    db: Session,
    tenant_id: int,
    *,
    filters: dict[str, Any] | None = None,
    allowed_store_ids: frozenset[int] | None = None,
    max_rows: int = 50000,
) -> list[dict[str, Any]]:
    """只读分页查询订单导出行（受店铺数据范围限制，供异步导出任务使用）。"""
    if allowed_store_ids is not None and len(allowed_store_ids) == 0:
        return []
    flt = filters or {}
    stmt = select(Order).where(Order.tenant_id == int(tenant_id))
    if allowed_store_ids is not None:
        stmt = stmt.where(Order.store_id.in_(sorted(int(sid) for sid in allowed_store_ids)))
    if flt.get("store_id") is not None:
        stmt = stmt.where(Order.store_id == int(flt["store_id"]))
    if flt.get("status"):
        stmt = stmt.where(Order.status == str(flt["status"]).strip())
    if flt.get("date_from"):
        stmt = stmt.where(Order.placed_at >= flt["date_from"])
    if flt.get("date_to"):
        stmt = stmt.where(Order.placed_at <= flt["date_to"])
    stmt = stmt.order_by(Order.id.desc()).limit(max(1, min(int(max_rows), 50000)))
    rows = db.execute(stmt).scalars().all()
    return [
        {
            "order_id": str(o.id),
            "store_id": str(o.store_id),
            "channel": o.channel,
            "external_order_no": o.external_order_no,
            "status": o.status,
            "platform_status": o.platform_status,
            "currency": o.currency,
            "total_amount": str(o.total_amount),
            "buyer_name": o.buyer_name,
            "placed_at": o.placed_at.isoformat() if o.placed_at else "",
            "abnormal_reason": o.abnormal_reason,
        }
        for o in rows
    ]


__all__ = [
    "DEFAULT_SYNC_LOOKBACK_DAYS",
    "DependencyUnavailable",
    "MAX_PUSH_SKU_IDS",
    "OrderDetail",
    "SOURCE_MANUAL",
    "SOURCE_SYNC",
    "SOURCE_WEBHOOK",
    "StockPushItem",
    "apply_order_stock_effects",
    "build_stock_push_items",
    "enqueue_order_sync",
    "enqueue_stock_push",
    "export_orders_rows",
    "ingest_platform_orders",
    "list_order_page",
    "load_order_detail",
    "mark_store_synced",
    "normalize_order_from_raw",
    "request_manual_order_sync",
    "resolve_default_stock_place",
    "retry_pending_stock_effects",
    "stock_push_lock_name",
    "summarize_ingest",
    "sync_since_default",
]
