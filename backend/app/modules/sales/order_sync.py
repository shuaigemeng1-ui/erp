"""销售订单拉单闭环、原始单暂存、归一化与库存影响计算。"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import AppError, ErrorCode
from app.db.base import utcnow
from app.modules.sales import repository
from app.modules.sales.models_tenant import (
    Order,
    OrderItem,
    OrderStatusHistory,
    OrderStockEffect,
)
from app.modules.sales.order_mapping import (
    MAPPING_MAPPED,
    MAPPING_MISSING,
    NormalizedOrderStatus,
    ParsedOrder,
    compute_stock_delta,
    mapping_status_for,
    merge_abnormal_reasons,
    parse_epoch,
    parse_order_payload,
    target_stock_quantity,
)
from app.modules.tasks import service as tasks_service

logger = logging.getLogger("ventasync.sales.service")

SOURCE_SYNC = "sync"
SOURCE_WEBHOOK = "webhook"
SOURCE_MANUAL = "manual"


def _svc():
    from app.modules.sales import service

    return service


def ingest_platform_orders(
    db: Session,
    *,
    tenant_id: int,
    store_id: int,
    channel: str,
    payloads: list[dict[str, Any]],
    sync_run_id: int | None = None,
    triggered_by: str = "manual",
) -> dict[str, Any]:
    """把平台原始订单批量写入并归一化。幂等：重复调用不会重复建单 / 重复扣库存。"""
    summary: dict[str, Any] = {
        "total": 0,
        "orders_created": 0,
        "orders_updated": 0,
        "stock_changed": 0,
        "errors": 0,
        "messages": [],
    }
    raw_ids: list[int] = []
    for payload in payloads or []:
        if not isinstance(payload, dict):
            summary["errors"] += 1
            summary["messages"].append("平台订单数据不是 JSON 对象")
            continue
        external_order_no = str(
            payload.get("order_sn") or payload.get("id") or payload.get("order_id") or ""
        ).strip()
        if not external_order_no:
            summary["errors"] += 1
            summary["messages"].append("平台订单数据缺少 order_sn")
            continue
        raw_id = _persist_platform_raw(
            db,
            tenant_id=tenant_id,
            store_id=store_id,
            channel=channel,
            external_order_no=external_order_no,
            payload=payload,
        )
        raw_ids.append(raw_id)
        summary["total"] += 1
    # 原始数据先落库：归一化即使失败，也可以只凭 platform_order_raw 重试
    db.commit()

    source = _status_source(triggered_by)
    for raw_id in raw_ids:
        try:
            result = normalize_order_from_raw(
                db,
                tenant_id=tenant_id,
                raw_id=raw_id,
                sync_run_id=sync_run_id,
                source=source,
            )
            db.commit()
        except Exception as exc:  # noqa: BLE001 - 单笔失败不影响其它订单
            db.rollback()
            summary["errors"] += 1
            summary["messages"].append(f"订单归一化失败(raw_id={raw_id}): {exc}"[:300])
            logger.warning("订单归一化失败 tenant=%s raw=%s: %s", tenant_id, raw_id, exc)
            if isinstance(exc, AppError) and exc.code == ErrorCode.SKU_MAPPING_NOT_UNIQUE:
                _mark_order_mapping_conflict(db, tenant_id=tenant_id, raw_id=raw_id)
            else:
                _enqueue_normalize_retry(db, tenant_id=tenant_id, raw_id=raw_id, sync_run_id=sync_run_id)
            continue
        if result["created"]:
            summary["orders_created"] += 1
        else:
            summary["orders_updated"] += 1
        if result["stock_changed"]:
            summary["stock_changed"] += 1
    return summary


def normalize_order_from_raw(
    db: Session,
    *,
    tenant_id: int,
    raw_id: int,
    sync_run_id: int | None = None,
    source: str = SOURCE_SYNC,
) -> dict[str, Any]:
    """把一条 ``platform_order_raw`` 归一化：订单 → 明细 → 状态历史 → 库存影响 → 推送事件。"""
    svc = _svc()
    raw = repository.get_platform_raw(db, tenant_id, raw_id)
    if raw is None:
        raise AppError(ErrorCode.NOT_FOUND, "平台原始订单不存在")
    parsed = parse_order_payload(raw.channel, dict(raw.payload or {}))
    if not parsed.external_order_no:
        raise ValueError("平台订单号为空")

    mapping = svc._resolve_sku_mapping(
        db,
        tenant_id=tenant_id,
        store_id=int(raw.store_id),
        keys=[(line.external_item_id, line.external_sku_id) for line in parsed.lines],
    )
    # 店铺映射优先；只有显式商家编码才允许查主编号/别名，不能把平台数字 ID 当商家编码。
    missing_codes = [
        line.seller_sku
        for line in parsed.lines
        if line.seller_sku
        and not mapping.get((line.external_item_id, line.external_sku_id), (None, ""))[0]
    ]
    if missing_codes and raw.channel == "tiktok":
        from app.modules.catalog.identifiers import normalize_identifier, resolve_identifiers

        identities = resolve_identifiers(db, tenant_id, missing_codes)
        for line in parsed.lines:
            key = (line.external_item_id, line.external_sku_id)
            if not mapping.get(key, (None, ""))[0] and line.seller_sku:
                resolved = identities.get(normalize_identifier(line.seller_sku))
                if resolved:
                    mapping[key] = (resolved[0], MAPPING_MAPPED)
    order, created, previous_status = _upsert_order(
        db,
        tenant_id=tenant_id,
        store_id=int(raw.store_id),
        channel=raw.channel,
        parsed=parsed,
        raw_id=int(raw.id),
    )
    items = _upsert_order_items(
        db,
        tenant_id=tenant_id,
        order=order,
        parsed=parsed,
        mapping=mapping,
    )
    _record_status_change(
        db,
        tenant_id=tenant_id,
        order=order,
        created=created,
        previous_status=previous_status,
        parsed=parsed,
        source=source,
    )

    # 无法识别的平台状态不猜库存：订单照常保存并标记异常，等状态明确后再结算
    if parsed.status == NormalizedOrderStatus.UNKNOWN:
        effect_result: dict[str, Any] = {
            "changed_skus": [],
            "negative_skus": [],
            "skipped_effect_ids": [int(item.id) for item in items],
        }
    else:
        effect_result = apply_order_stock_effects(
            db,
            tenant_id=tenant_id,
            order=order,
            items=items,
            status=parsed.status,
            sync_run_id=sync_run_id,
            source=source,
        )
    # 每次归一化都按当前状态重算异常标记：问题修复后异常应自动清除
    order.abnormal_reason = merge_abnormal_reasons(
        "",
        _abnormal_reasons(parsed=parsed, items=items, effect_result=effect_result),
    )
    db.flush()

    if effect_result["changed_skus"]:
        svc.enqueue_stock_push(
            db,
            tenant_id=tenant_id,
            store_id=int(order.store_id),
            sku_ids=effect_result["changed_skus"],
            reason="order_stock_effect",
        )
    return {
        "order_id": int(order.id),
        "created": created,
        "status": str(order.status),
        "stock_changed": bool(effect_result["changed_skus"]),
        "abnormal_reason": order.abnormal_reason,
    }


def apply_order_stock_effects(
    db: Session,
    *,
    tenant_id: int,
    order: Order,
    items: list[OrderItem],
    status: str,
    sync_run_id: int | None = None,
    source: str = SOURCE_SYNC,
) -> dict[str, Any]:
    """按明细应用库存影响：本次差额 = 目标数量 - 已应用数量。"""
    svc = _svc()
    result: dict[str, Any] = {
        "changed_skus": [],
        "negative_skus": [],
        "skipped_effect_ids": [],
    }
    target_items = sorted(
        (item for item in items if item.sku_id),
        key=lambda item: (int(item.sku_id or 0), int(item.id)),
    )
    if not target_items:
        return result

    stock_place_id = svc.resolve_default_stock_place(db, tenant_id)
    if stock_place_id is None:
        result["skipped_effect_ids"] = [int(item.id) for item in target_items]
        return result

    for item in target_items:
        target = target_stock_quantity(int(item.quantity or 0), status)
        effect = repository.get_stock_effect(db, tenant_id, int(item.id), stock_place_id)
        if effect is None:
            effect = OrderStockEffect(
                tenant_id=tenant_id,
                order_id=int(order.id),
                order_item_id=int(item.id),
                sku_id=int(item.sku_id),
                stock_place_id=stock_place_id,
                applied_quantity=0,
                target_quantity=target,
                status="pending",
                last_task_id=str(sync_run_id or ""),
            )
            db.add(effect)
            db.flush()
        delta = compute_stock_delta(target, int(effect.applied_quantity or 0))
        effect.target_quantity = target
        effect.last_task_id = str(sync_run_id or "")
        if delta == 0:
            effect.status = "applied" if target > 0 else "skipped"
            continue
        new_available = svc._apply_balance_delta(
            db,
            tenant_id=tenant_id,
            sku_id=int(item.sku_id),
            stock_place_id=stock_place_id,
            quantity_change=-delta,
            movement_type="order_deduct" if delta > 0 else "order_restore",
            reference_type="order",
            reference_id=int(order.id),
            operator_id=None,
            note=f"{source} 订单 {order.external_order_no} 库存{'扣减' if delta > 0 else '恢复'} {abs(delta)}",
            allow_negative=True,
        )
        effect.applied_quantity = target
        effect.status = "applied"
        if int(item.sku_id) not in result["changed_skus"]:
            result["changed_skus"].append(int(item.sku_id))
        if new_available is not None and new_available < 0 and int(item.sku_id) not in result["negative_skus"]:
            result["negative_skus"].append(int(item.sku_id))
    db.flush()
    return result


def retry_pending_stock_effects(
    db: Session, *, tenant_id: int, limit: int = 100
) -> dict[str, Any]:
    """重试未完成 / 失败的库存影响（Worker 中断后恢复未完成工作）。"""
    svc = _svc()
    rows = db.execute(
        select(OrderStockEffect.order_id)
        .where(
            OrderStockEffect.tenant_id == tenant_id,
            OrderStockEffect.status.in_(["pending", "failed"]),
        )
        .group_by(OrderStockEffect.order_id)
        .limit(limit)
    ).scalars()
    processed = 0
    changed = 0
    for order_id in [int(item) for item in rows]:
        order = repository.lock_order(db, tenant_id, order_id)
        if order is None:
            continue
        items = repository.list_order_items(db, tenant_id, order_id)
        result = apply_order_stock_effects(
            db,
            tenant_id=tenant_id,
            order=order,
            items=items,
            status=str(order.status),
            sync_run_id=None,
            source=SOURCE_SYNC,
        )
        processed += 1
        if result["changed_skus"]:
            changed += 1
            svc.enqueue_stock_push(
                db,
                tenant_id=tenant_id,
                store_id=int(order.store_id),
                sku_ids=result["changed_skus"],
                reason="stock_effect_retry",
            )
    db.flush()
    return {"orders": processed, "changed": changed}


def _persist_platform_raw(
    db: Session,
    *,
    tenant_id: int,
    store_id: int,
    channel: str,
    external_order_no: str,
    payload: dict[str, Any],
) -> int:
    """写 / 更新平台原始订单（同店铺同订单号只保留最新一份），返回原始数据 ID。"""
    from app.modules.sales.models_tenant import PlatformOrderRaw

    existing = repository.find_platform_raw(db, tenant_id, store_id, external_order_no)
    if existing is not None:
        if _older_platform_snapshot(payload, existing.payload):
            return int(existing.id)
        existing.channel = channel
        existing.payload = payload
        existing.fetched_at = utcnow()
        db.flush()
        return int(existing.id)
    raw = PlatformOrderRaw(
        tenant_id=tenant_id,
        channel=channel,
        store_id=int(store_id),
        external_order_no=external_order_no,
        payload=payload,
        fetched_at=utcnow(),
    )
    try:
        with db.begin_nested():
            db.add(raw)
            db.flush()
    except IntegrityError:
        existing = repository.find_platform_raw(db, tenant_id, store_id, external_order_no)
        if existing is None:  # pragma: no cover - 唯一约束冲突后必然能查到
            raise
        if _older_platform_snapshot(payload, existing.payload):
            return int(existing.id)
        existing.payload = payload
        existing.fetched_at = utcnow()
        db.flush()
        return int(existing.id)
    return int(raw.id)


def _older_platform_snapshot(incoming: dict[str, Any], current: dict[str, Any]) -> bool:
    """有平台更新时间时拒绝旧快照覆盖新状态；不推测未知时间的顺序。"""
    old = parse_epoch(current.get("update_time") or current.get("update_timestamp"))
    new = parse_epoch(incoming.get("update_time") or incoming.get("update_timestamp"))
    return old is not None and new is not None and new < old


def _enqueue_normalize_retry(
    db: Session, *, tenant_id: int, raw_id: int, sync_run_id: int | None
) -> None:
    """归一化失败后写延迟重试事件（原始数据已存在，重试不需要重新拉单）。"""
    try:
        tasks_service.enqueue_outbox(
            db,
            tenant_id=tenant_id,
            event_type=tasks_service.EVENT_ORDER_NORMALIZE,
            aggregate_type="platform_order_raw",
            aggregate_id=int(raw_id),
            payload={
                "tenant_id": int(tenant_id),
                "raw_id": int(raw_id),
                "sync_run_id": sync_run_id,
            },
            available_delay_seconds=60,
        )
        db.commit()
    except Exception:  # noqa: BLE001 - 重试事件写入失败不应掩盖原始错误
        db.rollback()
        logger.warning("写订单归一化重试事件失败 tenant=%s raw=%s", tenant_id, raw_id)


def _upsert_order(
    db: Session,
    *,
    tenant_id: int,
    store_id: int,
    channel: str,
    parsed: ParsedOrder,
    raw_id: int,
) -> tuple[Order, bool, str]:
    """创建或更新订单，返回 ``(订单, 是否新建, 变更前状态)``；行锁保证同一订单串行。"""
    order = repository.find_order(db, tenant_id, store_id, parsed.external_order_no)
    created = False
    previous_status = ""
    if order is None:
        order = Order(
            tenant_id=tenant_id,
            store_id=int(store_id),
            channel=channel,
            external_order_no=parsed.external_order_no,
            status=str(parsed.status),
            platform_status=parsed.platform_status,
            currency=parsed.currency,
            total_amount=parsed.total_amount,
            buyer_name=parsed.buyer_name,
            placed_at=parsed.placed_at,
            raw_id=int(raw_id),
            abnormal_reason=parsed.abnormal_reason,
        )
        try:
            with db.begin_nested():
                db.add(order)
                db.flush()
            created = True
        except IntegrityError:
            order = repository.find_order(db, tenant_id, store_id, parsed.external_order_no)
            if order is None:  # pragma: no cover
                raise
    locked = repository.lock_order(db, tenant_id, int(order.id))
    if locked is not None:
        if not created:
            previous_status = str(locked.status)
        order = locked
    order.channel = channel
    order.platform_status = parsed.platform_status
    order.status = str(parsed.status)
    order.currency = parsed.currency or order.currency
    order.total_amount = parsed.total_amount
    order.buyer_name = parsed.buyer_name or order.buyer_name
    if parsed.placed_at is not None:
        order.placed_at = parsed.placed_at
    order.raw_id = int(raw_id)
    db.flush()
    return order, created, previous_status


def _stable_order_items(db, *, tenant_id, order, lines):
    """先核对全部明细身份，歧义时整笔拒绝，绝不插入另一条明细再次扣库存。"""
    existing = list(
        db.execute(
            select(OrderItem)
            .where(OrderItem.tenant_id == tenant_id, OrderItem.order_id == order.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalars()
    )
    chosen = []
    used = set()
    for line in lines:
        product_rows = [row for row in existing if row.external_item_id == line.external_item_id]
        native = line.platform_sku_id
        candidates = [row for row in product_rows if native and row.platform_sku_id == native]
        if not candidates:
            keys = {line.external_sku_id}
            if native:
                keys.add(native)
            if line.seller_sku:
                keys.add(line.seller_sku)
            candidates = [row for row in product_rows if row.external_sku_id in keys]
            if any(row.platform_sku_id and native and row.platform_sku_id != native for row in candidates):
                raise AppError(ErrorCode.SKU_MAPPING_NOT_UNIQUE, "订单商家编码对应不同平台SKU，需人工核对")
        if len(candidates) > 1:
            raise AppError(ErrorCode.SKU_MAPPING_NOT_UNIQUE, "订单存在多个可能对应同一平台SKU的历史明细，需人工核对")
        item = candidates[0] if candidates else None
        if item is None and product_rows and (not native or any(not row.platform_sku_id for row in product_rows)):
            raise AppError(ErrorCode.SKU_MAPPING_NOT_UNIQUE, "历史订单明细缺少平台SKU ID且编码无法对应，需人工核对")
        if item is not None:
            if item.id in used:
                raise AppError(ErrorCode.SKU_MAPPING_NOT_UNIQUE, "多个订单明细命中同一历史SKU，需人工核对")
            used.add(item.id)
        chosen.append(item)
    return chosen


def _mark_order_mapping_conflict(db, *, tenant_id, raw_id):
    """归一化已回滚后，只标记已有订单异常；保留原数量、状态和库存影响。"""
    raw = repository.get_platform_raw(db, tenant_id, raw_id)
    if raw is None:
        return
    order = repository.find_order(db, tenant_id, raw.store_id, raw.external_order_no)
    if order is not None:
        order = repository.lock_order(db, tenant_id, order.id)
        if order is not None:
            order.abnormal_reason = "订单SKU标识存在歧义，已阻止本次写入和库存扣减，请人工核对"
            db.commit()


def _upsert_order_items(
    db: Session,
    *,
    tenant_id: int,
    order: Order,
    parsed: ParsedOrder,
    mapping: dict[tuple[str, str], tuple[int | None, str]],
) -> list[OrderItem]:
    """创建或更新订单明细；SKU 映射状态按渠道映射结果写入。"""
    items: list[OrderItem] = []
    stable_items = _stable_order_items(db, tenant_id=tenant_id, order=order, lines=parsed.lines)
    for line, item in zip(parsed.lines, stable_items, strict=True):
        key = (line.external_item_id, line.external_sku_id)
        sku_id, link_status = mapping.get(key, (None, MAPPING_MISSING))
        mapping_status = mapping_status_for(sku_id) if sku_id else link_status
        if item is None:
            item = OrderItem(
                tenant_id=tenant_id,
                order_id=int(order.id),
                external_item_id=line.external_item_id,
                external_sku_id=line.external_sku_id,
                platform_sku_id=line.platform_sku_id,
                sku_id=sku_id,
                item_name=line.item_name,
                quantity=max(0, int(line.quantity)),
                unit_price=line.unit_price,
                discount_amount=line.discount_amount,
                item_status=line.item_status,
                mapping_status=mapping_status,
            )
            try:
                with db.begin_nested():
                    db.add(item)
                    db.flush()
            except IntegrityError:
                item = repository.find_order_item(
                    db,
                    tenant_id,
                    int(order.id),
                    line.external_item_id,
                    line.external_sku_id,
                )
                if item is None:  # pragma: no cover
                    raise
        # 已确认的历史订单映射不因别名停用、改名或后来改变店铺映射而清空/改绑。
        if item.sku_id is not None:
            sku_id = int(item.sku_id)
            mapping_status = MAPPING_MAPPED
        item.sku_id = sku_id
        if line.platform_sku_id:
            item.platform_sku_id = line.platform_sku_id
        item.item_name = line.item_name or item.item_name
        item.quantity = max(0, int(line.quantity))
        item.unit_price = line.unit_price
        item.discount_amount = line.discount_amount
        item.item_status = line.item_status
        item.mapping_status = mapping_status
        items.append(item)
    db.flush()
    return items


def _record_status_change(
    db: Session,
    *,
    tenant_id: int,
    order: Order,
    created: bool,
    previous_status: str,
    parsed: ParsedOrder,
    source: str,
) -> None:
    """只在状态真正变化（或新建订单）时追加一条状态历史。"""
    current = str(order.status)
    if not created and previous_status == current:
        return
    db.add(
        OrderStatusHistory(
            tenant_id=tenant_id,
            order_id=int(order.id),
            from_status="" if created else previous_status,
            to_status=current,
            platform_status=parsed.platform_status,
            source=source,
            changed_at=utcnow(),
        )
    )
    db.flush()


def _abnormal_reasons(
    *,
    parsed: ParsedOrder,
    items: list[OrderItem],
    effect_result: dict[str, Any],
) -> list[str]:
    """汇总订单异常：未知状态、未映射 SKU、负库存。"""
    reasons: list[str] = []
    if parsed.abnormal_reason:
        reasons.append(parsed.abnormal_reason)
    unmapped = [item for item in items if not item.sku_id]
    if unmapped:
        names = "、".join(
            (item.external_sku_id or item.external_item_id or "未知商品")[:32]
            for item in unmapped[:5]
        )
        reasons.append(f"{len(unmapped)} 条明细未映射 SKU（{names}），未扣减库存")
    if effect_result.get("negative_skus"):
        ids = "、".join(str(item) for item in effect_result["negative_skus"][:5])
        reasons.append(f"库存不足出现负库存（SKU {ids}），请核对")
    return reasons


def _status_source(triggered_by: str) -> str:
    if triggered_by in {"webhook", "webhook_retry"}:
        return SOURCE_WEBHOOK
    if triggered_by == "manual":
        return SOURCE_MANUAL
    return SOURCE_SYNC


def summarize_ingest(summary: dict[str, Any]) -> tuple[str, int, str]:
    """把 ingest 结果映射为任务状态 / 处理数 / 错误摘要（纯函数，便于测试）。"""
    total = int(summary.get("total") or 0)
    errors = int(summary.get("errors") or 0)
    processed = int(summary.get("orders_created", 0)) + int(summary.get("orders_updated", 0))
    messages = [str(item) for item in (summary.get("messages") or [])]
    if errors and processed == 0:
        return "failed", processed, "；".join(messages)[:1000] or f"{errors} 笔订单处理失败"
    if errors:
        return "partial", processed, "；".join(messages)[:1000]
    return "succeeded", max(processed, total), ""
