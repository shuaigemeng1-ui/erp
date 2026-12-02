"""销售库存推送入队、SKU 映射合并与可售数量批次构造。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from app.modules.sales.order_mapping import push_quantity
from app.modules.tasks import service as tasks_service
from app.modules.tasks.models_tenant import OutboxEvent

MAX_PUSH_SKU_IDS = 200


@dataclass(frozen=True, slots=True)
class StockPushItem:
    """库存推送批次中的一行：店铺平台商品 → 本地 SKU → 最新可售数量。"""

    listing_id: int
    store_id: int
    sku_id: int
    item_id: str
    model_id: str
    external_sku_id: str
    quantity: int


def stock_push_lock_name(
    tenant_id: int, store_id: int, sku_id: int | None = None
) -> str:
    """库存推送串行锁名（配合 ``app.core.redis.acquire_lock`` 使用）。"""
    if sku_id is not None:
        return f"stock_push:{tenant_id}:{store_id}:{sku_id}"
    return f"stock_push:{tenant_id}:{store_id}"


def enqueue_stock_push(
    db: Session,
    *,
    tenant_id: int,
    store_id: int,
    sku_ids: list[int] | None = None,
    reason: str = "",
) -> int:
    """登记库存推送事件，返回 Outbox 事件 ID。

    同一店铺已有待投递的推送事件时**合并**而不是新增（数据库记录级去重）。
    """
    normalized: list[int] | None = None
    if sku_ids is not None:
        normalized = sorted({int(item) for item in sku_ids if int(item) > 0})
        if not normalized:
            normalized = None
    if normalized is not None and len(normalized) > MAX_PUSH_SKU_IDS:
        normalized = None

    existing = _pending_push_event(db, tenant_id, store_id)
    if existing is not None:
        payload = dict(existing.payload or {})
        existing_skus = payload.get("sku_ids")
        if existing_skus is None or normalized is None:
            payload["sku_ids"] = None
        else:
            merged = sorted({int(item) for item in existing_skus} | set(normalized))
            payload["sku_ids"] = None if len(merged) > MAX_PUSH_SKU_IDS else merged
        payload.update(
            {
                "tenant_id": int(tenant_id),
                "store_id": int(store_id),
                "reason": reason or str(payload.get("reason") or ""),
            }
        )
        existing.payload = payload
        db.flush()
        return int(existing.id)

    return tasks_service.enqueue_outbox(
        db,
        tenant_id=tenant_id,
        event_type=tasks_service.EVENT_STOCK_PUSH_REQUESTED,
        aggregate_type="store",
        aggregate_id=int(store_id),
        payload={
            "tenant_id": int(tenant_id),
            "store_id": int(store_id),
            "sku_ids": normalized,
            "reason": reason,
        },
    )


def _pending_push_event(
    db: Session, tenant_id: int, store_id: int
) -> OutboxEvent | None:
    """查询同一店铺待投递的库存推送事件（合并用）。"""
    from app.modules.tasks import repository as tasks_repository

    return tasks_repository.find_pending_outbox(
        db,
        tenant_id,
        tasks_service.EVENT_STOCK_PUSH_REQUESTED,
        "store",
        int(store_id),
    )


def build_stock_push_items(
    db: Session,
    *,
    tenant_id: int,
    store_id: int,
    sku_ids: list[int] | None = None,
) -> list[StockPushItem]:
    """构造库存推送批次：执行时读取**最新**库存，数量最低为 0。"""
    listings = _list_mapped_listings(
        db, tenant_id=tenant_id, store_id=store_id, sku_ids=sku_ids
    )
    if not listings:
        return []
    quantities = _available_quantity_map(
        db, tenant_id=tenant_id, sku_ids=[int(row["sku_id"]) for row in listings]
    )
    items: list[StockPushItem] = []
    for row in listings:
        sku_id = int(row["sku_id"])
        items.append(
            StockPushItem(
                listing_id=int(row["listing_id"]),
                store_id=int(store_id),
                sku_id=sku_id,
                item_id=str(row["external_item_id"] or ""),
                model_id=str(row["external_sku_id"] or ""),
                external_sku_id=str(row["external_sku_id"] or ""),
                quantity=push_quantity(quantities.get(sku_id, 0)),
            )
        )
    return items


def _list_mapped_listings(
    db: Session,
    *,
    tenant_id: int,
    store_id: int,
    sku_ids: list[int] | None = None,
) -> list[dict[str, Any]]:
    """已映射的平台商品（只读渠道表，字段见 docs/data-model.md）。"""
    sql = """
        SELECT cl.id AS listing_id,
               cl.external_item_id AS external_item_id,
               cl.external_sku_id AS external_sku_id,
               cll.sku_id AS sku_id
        FROM channel_listings AS cl
        JOIN channel_listing_links AS cll
          ON cll.listing_id = cl.id AND cll.tenant_id = cl.tenant_id
        WHERE cl.tenant_id = :tenant_id
          AND cl.store_id = :store_id
          AND cll.link_status = 'mapped'
          AND cll.sku_id IS NOT NULL
    """
    params: dict[str, Any] = {"tenant_id": int(tenant_id), "store_id": int(store_id)}
    if sku_ids:
        sql += " AND cll.sku_id IN :sku_ids"
        params["sku_ids"] = [int(item) for item in sku_ids]
    statement = text(sql)
    if "sku_ids" in params:
        statement = statement.bindparams(bindparam("sku_ids", expanding=True))
    rows = db.execute(statement, params).mappings().all()
    return [dict(row) for row in rows]


def _available_quantity_map(
    db: Session, *, tenant_id: int, sku_ids: list[int]
) -> dict[int, int]:
    """各 SKU 的可用库存合计（只读库存余额表，字段见 docs/data-model.md）。"""
    unique_ids = sorted({int(item) for item in sku_ids})
    if not unique_ids:
        return {}
    statement = text(
        """
        SELECT sku_id, COALESCE(SUM(available_quantity), 0) AS available
        FROM inventory_balances
        WHERE tenant_id = :tenant_id AND sku_id IN :sku_ids
        GROUP BY sku_id
        """
    ).bindparams(bindparam("sku_ids", expanding=True))
    rows = db.execute(
        statement, {"tenant_id": int(tenant_id), "sku_ids": unique_ids}
    ).mappings()
    return {int(row["sku_id"]): int(row["available"] or 0) for row in rows}
