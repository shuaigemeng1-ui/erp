"""订单详情分模块加载服务（按模块独立查询与组装，供独立接口及后续页面复用）。

所有入口均通过 ``require_visible_order`` 校验店铺数据范围，对象不可见统一返回 404。
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import bindparam, func, select, text
from sqlalchemy.orm import Session

from app.core.access import EffectivePermissions
from app.core.errors import AppError, ErrorCode
from app.modules.channels import repository as channels_repo
from app.modules.sales import repository
from app.modules.sales.models_tenant import (
    Order,
    OrderItem,
    OrderStatusHistory,
    OrderStockEffect,
    PlatformOrderRaw,
)
from app.modules.sales.order_mapping import parse_epoch
from app.modules.sales.schemas import OrderOut, OrderStatusHistoryOut

_PAYMENT_BREAKDOWN_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("original_total_product_price", "商品原价", "product"),
    ("sub_total", "商品实付小计", "product"),
    ("original_shipping_fee", "原始运费", "shipping"),
    ("shipping_fee", "买家实付运费", "shipping"),
    ("tax", "订单总税费", "tax"),
    ("product_tax", "商品税费", "tax"),
    ("shipping_fee_tax", "运费税费", "tax"),
    ("seller_discount", "商家折扣", "discount"),
    ("platform_discount", "平台优惠补贴", "discount"),
    ("shipping_fee_seller_discount", "商家运费优惠", "discount"),
    ("shipping_fee_platform_discount", "平台运费优惠", "discount"),
    ("shipping_fee_cofunded_discount", "共同承担运费优惠", "discount"),
    ("total_amount", "订单实付总额", "total"),
)


def require_visible_order(
    db: Session,
    *,
    tenant_id: int,
    effective: EffectivePermissions,
    order_id: int,
) -> Order:
    """加载订单并校验店铺数据范围；不存在或无权访问统一抛出 ORDER_NOT_FOUND。"""
    allowed = effective.allowed_ids("order.read", "stores")
    order = repository.get_order(db, tenant_id, order_id)
    if order is None or (allowed is not None and int(order.store_id) not in allowed):
        raise AppError(ErrorCode.ORDER_NOT_FOUND)
    return order


def _load_raw(db: Session, order: Order) -> tuple[PlatformOrderRaw | None, dict[str, Any]]:
    if not order.raw_id:
        return None, {}
    raw_row = db.get(PlatformOrderRaw, int(order.raw_id))
    if raw_row is None or not isinstance(raw_row.payload, Mapping):
        return raw_row, {}
    return raw_row, dict(raw_row.payload)


def _str(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _parse_ts(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value
    parsed = parse_epoch(value)
    if parsed is not None:
        return parsed.astimezone(UTC).replace(tzinfo=None) if parsed.tzinfo else parsed
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            return dt.astimezone(UTC).replace(tzinfo=None) if dt.tzinfo else dt
        except ValueError:
            return None
    return None


def _parse_decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except Exception:  # noqa: BLE001
        return None


def _batch_sku_info(db: Session, tenant_id: int, sku_ids: set[int]) -> dict[int, tuple[str, str]]:
    clean_ids = sorted({int(i) for i in sku_ids if i and int(i) > 0})
    if not clean_ids:
        return {}
    try:
        stmt = text(
            """
            SELECT s.id AS sku_id, s.sku_code AS sku_code, p.name AS product_name
            FROM product_skus AS s
            LEFT JOIN products AS p
              ON p.id = s.product_id AND p.tenant_id = s.tenant_id
            WHERE s.tenant_id = :tenant_id AND s.id IN :sku_ids
            """
        ).bindparams(bindparam("sku_ids", expanding=True))
        rows = db.execute(stmt, {"tenant_id": int(tenant_id), "sku_ids": clean_ids}).mappings()
        return {
            int(row["sku_id"]): (_str(row["sku_code"]), _str(row["product_name"]))
            for row in rows
        }
    except Exception:  # noqa: BLE001 - 单测/裁剪环境可能未挂载 catalog 表
        return {}


def _batch_stock_place_names(
    db: Session, tenant_id: int, place_ids: set[int]
) -> dict[int, str]:
    clean_ids = sorted({int(i) for i in place_ids if i and int(i) > 0})
    if not clean_ids:
        return {}
    try:
        stmt = text(
            """
            SELECT id, name
            FROM stock_places
            WHERE tenant_id = :tenant_id AND id IN :place_ids
            """
        ).bindparams(bindparam("place_ids", expanding=True))
        rows = db.execute(stmt, {"tenant_id": int(tenant_id), "place_ids": clean_ids}).mappings()
        return {int(row["id"]): _str(row["name"]) for row in rows}
    except Exception:  # noqa: BLE001
        return {}


def _match_raw_line_item(
    item: OrderItem, raw_items: list[dict[str, Any]]
) -> dict[str, Any]:
    ext_item = _str(item.external_item_id)
    ext_sku = _str(item.external_sku_id)
    plat_sku = _str(getattr(item, "platform_sku_id", ""))
    for cand in raw_items:
        if _str(cand.get("product_id")) != ext_item and _str(cand.get("item_id")) != ext_item:
            continue
        c_sku = _str(cand.get("sku_id"))
        c_seller = _str(cand.get("seller_sku")) or _str(cand.get("model_sku"))
        if plat_sku and c_sku == plat_sku:
            return cand
        if ext_sku and (c_sku == ext_sku or c_seller == ext_sku):
            return cand
    for cand in raw_items:
        if _str(cand.get("product_id")) == ext_item:
            return cand
    return {}


# --------------------------------------------------------------------------- 7 个独立模块加载器
def load_order_summary(
    db: Session,
    *,
    tenant_id: int,
    effective: EffectivePermissions,
    order_id: int,
) -> dict[str, Any]:
    """模块1：订单概览与核心状态指标。"""
    order = require_visible_order(
        db, tenant_id=tenant_id, effective=effective, order_id=order_id
    )
    store_names = channels_repo.get_store_names_map(db, tenant_id, [int(order.store_id)])
    store_name = store_names.get(int(order.store_id), "")
    _, payload = _load_raw(db, order)

    item_count = int(
        db.execute(
            select(func.count(OrderItem.id)).where(
                OrderItem.tenant_id == tenant_id, OrderItem.order_id == order_id
            )
        ).scalar_one()
        or 0
    )
    history_count = int(
        db.execute(
            select(func.count(OrderStatusHistory.id)).where(
                OrderStatusHistory.tenant_id == tenant_id,
                OrderStatusHistory.order_id == order_id,
            )
        ).scalar_one()
        or 0
    )
    stock_effect_count = int(
        db.execute(
            select(func.count(OrderStockEffect.id)).where(
                OrderStockEffect.tenant_id == tenant_id,
                OrderStockEffect.order_id == order_id,
            )
        ).scalar_one()
        or 0
    )

    base = OrderOut.from_model(order, store_name=store_name).model_dump()
    return {
        **base,
        "commerce_platform": _str(payload.get("commerce_platform")),
        "order_type": _str(payload.get("order_type")),
        "fulfillment_type": _str(payload.get("fulfillment_type")),
        "delivery_type": _str(payload.get("delivery_type")),
        "payment_method_name": _str(payload.get("payment_method_name")),
        "is_cod": bool(payload.get("is_cod")) if "is_cod" in payload else None,
        "is_sample_order": bool(payload.get("is_sample_order")) if "is_sample_order" in payload else None,
        "is_on_hold_order": bool(payload.get("is_on_hold_order")) if "is_on_hold_order" in payload else None,
        "buyer_message": _str(payload.get("buyer_message")),
        "paid_at": _parse_ts(payload.get("paid_time")),
        "rts_at": _parse_ts(payload.get("rts_time")),
        "rts_sla_at": _parse_ts(payload.get("rts_sla_time")),
        "tts_sla_at": _parse_ts(payload.get("tts_sla_time")),
        "collection_due_at": _parse_ts(payload.get("collection_due_time")),
        "delivery_sla_at": _parse_ts(payload.get("delivery_sla_time")),
        "cancel_sla_at": _parse_ts(payload.get("cancel_order_sla_time")),
        "item_count": item_count,
        "history_count": history_count,
        "stock_effect_count": stock_effect_count,
    }


def load_order_items_section(
    db: Session,
    *,
    tenant_id: int,
    effective: EffectivePermissions,
    order_id: int,
) -> list[dict[str, Any]]:
    """模块2：订单商品明细与本地 SKU 映射详情。"""
    order = require_visible_order(
        db, tenant_id=tenant_id, effective=effective, order_id=order_id
    )
    items = repository.list_order_items(db, tenant_id, order_id)
    _, payload = _load_raw(db, order)
    raw_items = [
        dict(entry)
        for entry in (payload.get("line_items") or [])
        if isinstance(entry, Mapping)
    ]
    sku_info = _batch_sku_info(
        db, tenant_id, {int(it.sku_id) for it in items if it.sku_id}
    )

    result: list[dict[str, Any]] = []
    for item in items:
        matched = _match_raw_line_item(item, raw_items)
        local_sku_code, local_product_name = (
            sku_info.get(int(item.sku_id), ("", "")) if item.sku_id else ("", "")
        )
        result.append(
            {
                "id": int(item.id),
                "external_item_id": item.external_item_id or "",
                "external_sku_id": item.external_sku_id or "",
                "platform_sku_id": _str(getattr(item, "platform_sku_id", ""))
                or _str(matched.get("sku_id")),
                "sku_id": int(item.sku_id) if item.sku_id else None,
                "sku_code": local_sku_code,
                "product_name": local_product_name,
                "item_name": _str(item.item_name) or _str(matched.get("product_name")),
                "sku_name": _str(matched.get("sku_name")),
                "seller_sku": _str(matched.get("seller_sku")) or item.external_sku_id or "",
                "sku_image": _str(matched.get("sku_image")),
                "quantity": int(item.quantity or 0),
                "unit_price": item.unit_price or Decimal("0"),
                "original_price": _parse_decimal(matched.get("original_price")),
                "discount_amount": item.discount_amount or Decimal("0"),
                "item_status": item.item_status or _str(matched.get("display_status")),
                "mapping_status": item.mapping_status or "missing",
                "package_id": _str(matched.get("package_id")),
                "package_status": _str(matched.get("package_status")),
                "tracking_number": _str(matched.get("tracking_number")),
                "shipping_provider_name": _str(matched.get("shipping_provider_name")),
                "is_gift": bool(matched.get("is_gift")) if "is_gift" in matched else False,
            }
        )
    return result


def load_order_fulfillment_section(
    db: Session,
    *,
    tenant_id: int,
    effective: EffectivePermissions,
    order_id: int,
) -> dict[str, Any]:
    """模块3：买家收货信息、物流渠道与履约 SLA。"""
    order = require_visible_order(
        db, tenant_id=tenant_id, effective=effective, order_id=order_id
    )
    _, payload = _load_raw(db, order)
    addr = (
        dict(payload["recipient_address"])
        if isinstance(payload.get("recipient_address"), Mapping)
        else {}
    )
    line_items = [
        dict(entry)
        for entry in (payload.get("line_items") or [])
        if isinstance(entry, Mapping)
    ]

    address_lines = [
        _str(addr.get(k))
        for k in ("address_line1", "address_line2", "address_line3", "address_line4", "address_detail")
        if _str(addr.get(k))
    ]
    district_parts: list[str] = []
    if isinstance(addr.get("district_info"), list):
        for seg in addr["district_info"]:
            if isinstance(seg, Mapping) and _str(seg.get("address_name")):
                district_parts.append(_str(seg.get("address_name")))

    recipient_name = (
        _str(addr.get("name"))
        or " ".join(p for p in (_str(addr.get("first_name")), _str(addr.get("last_name"))) if p)
        or _str(order.buyer_name)
    )

    package_ids: list[str] = []
    if isinstance(payload.get("packages"), list):
        for pkg in payload["packages"]:
            if isinstance(pkg, Mapping) and _str(pkg.get("id")):
                package_ids.append(_str(pkg.get("id")))
    for li in line_items:
        pid = _str(li.get("package_id"))
        if pid and pid not in package_ids:
            package_ids.append(pid)

    tracking_number = _str(payload.get("tracking_number")) or next(
        (_str(li.get("tracking_number")) for li in line_items if _str(li.get("tracking_number"))),
        "",
    )
    shipping_provider = _str(payload.get("shipping_provider")) or next(
        (
            _str(li.get("shipping_provider_name"))
            for li in line_items
            if _str(li.get("shipping_provider_name"))
        ),
        "",
    )

    return {
        "buyer": {
            "name": _str(order.buyer_name) or recipient_name,
            "email": _str(payload.get("buyer_email")),
            "message": _str(payload.get("buyer_message")),
        },
        "recipient": {
            "name": recipient_name,
            "phone_number": _str(addr.get("phone_number")),
            "full_address": _str(addr.get("full_address")),
            "address_lines": address_lines,
            "post_town": _str(addr.get("post_town")),
            "region_code": _str(addr.get("region_code")),
            "postal_code": _str(addr.get("postal_code")),
            "district_summary": " / ".join(district_parts),
        },
        "shipping": {
            "fulfillment_type": _str(payload.get("fulfillment_type")),
            "delivery_type": _str(payload.get("delivery_type")),
            "delivery_option_name": _str(payload.get("delivery_option_name")),
            "shipping_type": _str(payload.get("shipping_type")),
            "shipping_provider": shipping_provider,
            "tracking_number": tracking_number,
            "warehouse_id": _str(payload.get("warehouse_id")),
            "package_ids": package_ids,
            "paid_at": _parse_ts(payload.get("paid_time")),
            "rts_at": _parse_ts(payload.get("rts_time")),
            "rts_sla_at": _parse_ts(payload.get("rts_sla_time")),
            "tts_sla_at": _parse_ts(payload.get("tts_sla_time")),
            "collection_due_at": _parse_ts(payload.get("collection_due_time")),
            "delivery_sla_at": _parse_ts(payload.get("delivery_sla_time")),
            "cancel_sla_at": _parse_ts(payload.get("cancel_order_sla_time")),
        },
    }


def load_order_payment_section(
    db: Session,
    *,
    tenant_id: int,
    effective: EffectivePermissions,
    order_id: int,
) -> dict[str, Any]:
    """模块4：支付方式与金额拆解明细。"""
    order = require_visible_order(
        db, tenant_id=tenant_id, effective=effective, order_id=order_id
    )
    _, payload = _load_raw(db, order)
    pay = (
        dict(payload["payment"])
        if isinstance(payload.get("payment"), Mapping)
        else {}
    )
    currency = _str(pay.get("currency")) or _str(order.currency)

    breakdown: list[dict[str, Any]] = []
    for key, label, category in _PAYMENT_BREAKDOWN_FIELDS:
        val = pay.get(key)
        if val is None or val == "":
            continue
        dec = _parse_decimal(val)
        breakdown.append(
            {
                "key": key,
                "label": label,
                "category": category,
                "amount": dec if dec is not None else str(val),
            }
        )

    return {
        "currency": currency,
        "total_amount": order.total_amount or Decimal("0"),
        "payment_method_name": _str(payload.get("payment_method_name")),
        "payment_card_type": _str(payload.get("payment_card_type")),
        "is_cod": bool(payload.get("is_cod")) if "is_cod" in payload else None,
        "paid_at": _parse_ts(payload.get("paid_time")),
        "breakdown": breakdown,
    }


def load_order_history_section(
    db: Session,
    *,
    tenant_id: int,
    effective: EffectivePermissions,
    order_id: int,
) -> list[dict[str, Any]]:
    """模块5：订单状态流转历史。"""
    require_visible_order(
        db, tenant_id=tenant_id, effective=effective, order_id=order_id
    )
    rows = repository.list_status_history(db, tenant_id, order_id)
    return [OrderStatusHistoryOut.from_model(row).model_dump() for row in rows]


def load_order_stock_effects_section(
    db: Session,
    *,
    tenant_id: int,
    effective: EffectivePermissions,
    order_id: int,
) -> list[dict[str, Any]]:
    """模块6：库存扣减与预占影响明细（关联 SKU 与库存地点名称）。"""
    require_visible_order(
        db, tenant_id=tenant_id, effective=effective, order_id=order_id
    )
    effects = repository.list_stock_effects(db, tenant_id, order_id)
    sku_info = _batch_sku_info(db, tenant_id, {int(ef.sku_id) for ef in effects if ef.sku_id})
    place_names = _batch_stock_place_names(
        db, tenant_id, {int(ef.stock_place_id) for ef in effects if ef.stock_place_id}
    )

    result: list[dict[str, Any]] = []
    for ef in effects:
        sku_code, product_name = sku_info.get(int(ef.sku_id), ("", "")) if ef.sku_id else ("", "")
        result.append(
            {
                "id": int(ef.id),
                "order_item_id": int(ef.order_item_id),
                "sku_id": int(ef.sku_id),
                "sku_code": sku_code,
                "product_name": product_name,
                "stock_place_id": int(ef.stock_place_id),
                "stock_place_name": place_names.get(int(ef.stock_place_id), ""),
                "applied_quantity": int(ef.applied_quantity or 0),
                "target_quantity": int(ef.target_quantity or 0),
                "status": ef.status or "pending",
                "last_task_id": _str(getattr(ef, "last_task_id", "")),
            }
        )
    return result


def load_order_raw_section(
    db: Session,
    *,
    tenant_id: int,
    effective: EffectivePermissions,
    order_id: int,
) -> dict[str, Any]:
    """模块7：平台原始抓单报文（按需懒加载）。"""
    order = require_visible_order(
        db, tenant_id=tenant_id, effective=effective, order_id=order_id
    )
    raw_row, payload = _load_raw(db, order)
    return {
        "raw_id": int(raw_row.id) if raw_row is not None else None,
        "channel": _str(raw_row.channel) if raw_row is not None else (order.channel or ""),
        "fetched_at": raw_row.fetched_at if raw_row is not None else None,
        "payload": payload,
    }


__all__ = [
    "load_order_fulfillment_section",
    "load_order_history_section",
    "load_order_items_section",
    "load_order_payment_section",
    "load_order_raw_section",
    "load_order_stock_effects_section",
    "load_order_summary",
    "require_visible_order",
]
