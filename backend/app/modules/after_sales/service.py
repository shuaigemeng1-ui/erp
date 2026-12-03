"""订单售后处理服务：创建、退回修改重提、审批通过、软删除与校验逻辑。"""

from __future__ import annotations

import secrets
from decimal import Decimal
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.access import EffectivePermissions
from app.core.errors import AppError, ErrorCode, ScopeDeniedError
from app.db.base import utcnow
from app.modules.after_sales.models_tenant import AfterSalesTicket, AfterSalesTicketItem
from app.modules.after_sales.schemas import (
    AfterSalesItemInput,
    AfterSalesTicketUpsertRequest,
)
from app.modules.audit.service import record as record_audit_log
from app.modules.catalog.models_tenant import Product, ProductSku
from app.modules.channels import repository as channels_repo
from app.modules.identity.models_center import User
from app.modules.inventory.models_tenant import StockPlace
from app.modules.sales import order_sections
from app.modules.sales.models_tenant import Order

STATUS_PENDING = "pending_approval"
STATUS_APPROVED = "approved"
STATUS_RETURNED = "returned_for_revision"
STATUS_DELETED = "deleted"
ACTIVE_REFUND_STATUSES = (STATUS_PENDING, STATUS_APPROVED, STATUS_RETURNED)


def _allowed_store_ids(effective: EffectivePermissions) -> list[int] | None:
    """优先使用售后权限的数据范围，兼容全部/店铺范围。"""
    for perm in ("after_sales.read", "after_sales.create", "order.read"):
        if effective.has(perm):
            allowed = effective.allowed_ids(perm, "stores")
            return None if allowed is None else sorted(allowed)
    return []


def _user_display_name(center: Session | None, user_id: int) -> str:
    if center is None or not user_id:
        return f"#{user_id}"
    try:
        user = center.get(User, int(user_id))
        if user is None:
            return f"#{user_id}"
        return str(user.display_name or user.email or f"#{user_id}").strip()
    except Exception:  # noqa: BLE001
        return f"#{user_id}"


def _active_stock_places(db: Session, tenant_id: int) -> list[StockPlace]:
    return list(
        db.execute(
            select(StockPlace)
            .where(StockPlace.tenant_id == tenant_id, StockPlace.status == "active")
            .order_by(StockPlace.is_default.desc(), StockPlace.id.asc())
        )
        .scalars()
        .all()
    )


def _allocated_refund_sum(
    db: Session,
    tenant_id: int,
    order_id: int,
    *,
    exclude_ticket_id: int | None = None,
) -> Decimal:
    stmt = select(func.coalesce(func.sum(AfterSalesTicket.refund_amount), 0)).where(
        AfterSalesTicket.tenant_id == tenant_id,
        AfterSalesTicket.order_id == order_id,
        AfterSalesTicket.include_refund.is_(True),
        AfterSalesTicket.status != STATUS_DELETED,
    )
    if exclude_ticket_id is not None:
        stmt = stmt.where(AfterSalesTicket.id != int(exclude_ticket_id))
    val = db.execute(stmt).scalar_one()
    return Decimal(str(val or "0"))


def _new_ticket_no(now_utc) -> str:
    return f"AS{now_utc.strftime('%Y%m%d')}{secrets.token_hex(3).upper()}"


def get_order_after_sales_context(
    db: Session,
    *,
    tenant_id: int,
    effective: EffectivePermissions,
    order_id: int,
) -> dict[str, Any]:
    """获取某笔订单新建/编辑售后所需的全部上下文（可退余额、订单商品、仓库、默认收货物流）。"""
    order = order_sections.require_visible_order(
        db, tenant_id=tenant_id, effective=effective, order_id=order_id
    )
    summary = order_sections.load_order_summary(
        db, tenant_id=tenant_id, effective=effective, order_id=order_id
    )
    items = order_sections.load_order_items_section(
        db, tenant_id=tenant_id, effective=effective, order_id=order_id
    )
    fulfillment = order_sections.load_order_fulfillment_section(
        db, tenant_id=tenant_id, effective=effective, order_id=order_id
    )
    places = _active_stock_places(db, tenant_id)
    paid = Decimal(str(order.total_amount or "0"))
    allocated = _allocated_refund_sum(db, tenant_id, order_id)
    remaining = max(Decimal("0"), paid - allocated)

    rec = fulfillment.get("recipient") or {}
    ship = fulfillment.get("shipping") or {}
    default_address = rec.get("full_address") or ", ".join(rec.get("address_lines") or [])

    return {
        "order_id": int(order.id),
        "store_id": int(order.store_id),
        "store_name": summary.get("store_name") or "",
        "external_order_no": order.external_order_no,
        "channel": order.channel,
        "status": order.status,
        "currency": order.currency,
        "order_paid_amount": paid,
        "allocated_refund_amount": allocated,
        "remaining_refundable_amount": remaining,
        "default_shipping_method": ship.get("shipping_provider") or ship.get("delivery_option_name") or "",
        "default_recipient_name": rec.get("name") or order.buyer_name or "",
        "default_recipient_phone": rec.get("phone_number") or "",
        "default_address": default_address,
        "order_items": items,
        "stock_places": [
            {
                "id": int(p.id),
                "code": p.code,
                "name": p.name,
                "is_default": bool(p.is_default),
            }
            for p in places
        ],
    }


def search_catalog_sku_options(
    db: Session,
    *,
    tenant_id: int,
    q: str = "",
    limit: int = 30,
) -> list[dict[str, Any]]:
    """搜索系统商品库启用中的 SKU（用于补发选品）。"""
    stmt = (
        select(ProductSku, Product)
        .join(
            Product,
            (Product.id == ProductSku.product_id) & (Product.tenant_id == ProductSku.tenant_id),
        )
        .where(
            ProductSku.tenant_id == tenant_id,
            ProductSku.status == "active",
            Product.status == "active",
        )
    )
    kw = q.strip()
    if kw:
        like_pat = f"%{kw}%"
        stmt = stmt.where(
            or_(
                ProductSku.sku_code.like(like_pat),
                ProductSku.name.like(like_pat),
                Product.name.like(like_pat),
                Product.code.like(like_pat),
            )
        )
    rows = db.execute(stmt.order_by(ProductSku.id.desc()).limit(max(1, min(limit, 100)))).all()
    return [
        {
            "sku_id": int(sku.id),
            "product_id": int(prod.id),
            "sku_code": sku.sku_code,
            "product_name": prod.name,
            "sku_name": sku.name,
            "image_url": sku.image_url or "",
        }
        for sku, prod in rows
    ]


def _resolve_ticket_items(
    db: Session,
    *,
    tenant_id: int,
    effective: EffectivePermissions,
    order_id: int,
    inputs: list[AfterSalesItemInput],
    role: str,
) -> list[dict[str, Any]]:
    if not inputs:
        return []
    order_items_map = {
        int(it["id"]): it
        for it in order_sections.load_order_items_section(
            db, tenant_id=tenant_id, effective=effective, order_id=order_id
        )
    }
    sku_ids = sorted({int(x.sku_id) for x in inputs if x.source_type == "catalog_sku" and x.sku_id})
    sku_map: dict[int, tuple[ProductSku, Product]] = {}
    if sku_ids:
        rows = db.execute(
            select(ProductSku, Product)
            .join(
                Product,
                (Product.id == ProductSku.product_id) & (Product.tenant_id == ProductSku.tenant_id),
            )
            .where(ProductSku.tenant_id == tenant_id, ProductSku.id.in_(sku_ids))
        ).all()
        sku_map = {int(sku.id): (sku, prod) for sku, prod in rows}

    resolved: list[dict[str, Any]] = []
    for entry in inputs:
        if entry.quantity <= 0:
            raise AppError(ErrorCode.VALIDATION_ERROR, "售后商品数量必须大于 0")
        if entry.source_type == "order_item":
            if not entry.order_item_id or int(entry.order_item_id) not in order_items_map:
                raise AppError(ErrorCode.VALIDATION_ERROR, "所选订单明细不存在或不属于该订单")
            oi = order_items_map[int(entry.order_item_id)]
            resolved.append(
                {
                    "item_role": role,
                    "source_type": "order_item",
                    "order_item_id": int(oi["id"]),
                    "product_id": None,
                    "sku_id": int(oi["sku_id"]) if oi.get("sku_id") else None,
                    "sku_code": str(oi.get("sku_code") or oi.get("seller_sku") or oi.get("external_sku_id") or ""),
                    "item_name": str(oi.get("item_name") or oi.get("product_name") or ""),
                    "sku_name": str(oi.get("sku_name") or ""),
                    "image_url": str(oi.get("sku_image") or ""),
                    "quantity": int(entry.quantity),
                }
            )
        else:
            if not entry.sku_id or int(entry.sku_id) not in sku_map:
                raise AppError(ErrorCode.VALIDATION_ERROR, "所选系统商品 SKU 不存在")
            sku, prod = sku_map[int(entry.sku_id)]
            resolved.append(
                {
                    "item_role": role,
                    "source_type": "catalog_sku",
                    "order_item_id": None,
                    "product_id": int(prod.id),
                    "sku_id": int(sku.id),
                    "sku_code": sku.sku_code,
                    "item_name": prod.name,
                    "sku_name": sku.name,
                    "image_url": sku.image_url or "",
                    "quantity": int(entry.quantity),
                }
            )
    return resolved


def _validate_and_prepare_fields(
    db: Session,
    *,
    tenant_id: int,
    effective: EffectivePermissions,
    order: Order,
    payload: AfterSalesTicketUpsertRequest,
    exclude_ticket_id: int | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if not (payload.include_refund or payload.include_reship or payload.include_return):
        raise AppError(ErrorCode.VALIDATION_ERROR, "请至少选择退款、补发或退货中的一项")

    order_id = int(order.id)
    paid = Decimal(str(order.total_amount or "0"))
    allocated = _allocated_refund_sum(db, tenant_id, order_id, exclude_ticket_id=exclude_ticket_id)
    remaining = max(Decimal("0"), paid - allocated)

    refund_amount = Decimal("0")
    if payload.include_refund:
        refund_amount = Decimal(str(payload.refund_amount or "0"))
        if refund_amount <= Decimal("0"):
            raise AppError(ErrorCode.VALIDATION_ERROR, "选择退款时，退款金额必须大于 0")
        if refund_amount > paid:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"退款金额 ({refund_amount}) 不能超过用户实付金额 ({paid})",
            )
        if refund_amount > remaining:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"退款金额 ({refund_amount}) 超过当前剩余可退额度 ({remaining})",
            )

    place_map = {int(p.id): p for p in _active_stock_places(db, tenant_id)}
    fulfillment = order_sections.load_order_fulfillment_section(
        db, tenant_id=tenant_id, effective=effective, order_id=order_id
    )
    rec = fulfillment.get("recipient") or {}
    ship = fulfillment.get("shipping") or {}
    default_addr = rec.get("full_address") or ", ".join(rec.get("address_lines") or [])
    default_ship = str(ship.get("shipping_provider") or ship.get("delivery_option_name") or "").strip()

    reship_items: list[dict[str, Any]] = []
    reship_place_id: int | None = None
    reship_place_name = ""
    reship_shipping = ""
    reship_name = ""
    reship_phone = ""
    reship_address = ""

    if payload.include_reship:
        if not payload.reship_items:
            raise AppError(ErrorCode.VALIDATION_ERROR, "选择补发时，请至少选择一件补发商品")
        reship_items = _resolve_ticket_items(
            db,
            tenant_id=tenant_id,
            effective=effective,
            order_id=order_id,
            inputs=payload.reship_items,
            role="reship",
        )
        if payload.reship_follow_order:
            default_place = next((p for p in place_map.values() if p.is_default), None)
            if default_place is not None:
                reship_place_id = int(default_place.id)
                reship_place_name = default_place.name
            reship_shipping = payload.reship_shipping_method.strip() or default_ship or "沿用原订单"
        else:
            if not payload.reship_stock_place_id or int(payload.reship_stock_place_id) not in place_map:
                raise AppError(ErrorCode.VALIDATION_ERROR, "自定义补发方式时必须选择有效的发货仓库")
            if not payload.reship_shipping_method.strip():
                raise AppError(ErrorCode.VALIDATION_ERROR, "自定义补发方式时必须填写邮寄方式")
            pl = place_map[int(payload.reship_stock_place_id)]
            reship_place_id = int(pl.id)
            reship_place_name = pl.name
            reship_shipping = payload.reship_shipping_method.strip()
        reship_name = payload.reship_recipient_name.strip() or str(rec.get("name") or order.buyer_name or "")
        reship_phone = payload.reship_recipient_phone.strip() or str(rec.get("phone_number") or "")
        reship_address = payload.reship_address.strip() or default_addr

    return_items: list[dict[str, Any]] = []
    return_place_id: int | None = None
    return_place_name = ""
    return_tracking = ""
    if payload.include_return:
        if not payload.return_stock_place_id or int(payload.return_stock_place_id) not in place_map:
            raise AppError(ErrorCode.VALIDATION_ERROR, "选择退货时必须选择退货仓库")
        rpl = place_map[int(payload.return_stock_place_id)]
        return_place_id = int(rpl.id)
        return_place_name = rpl.name
        return_tracking = payload.return_tracking_number.strip()
        return_items = _resolve_ticket_items(
            db,
            tenant_id=tenant_id,
            effective=effective,
            order_id=order_id,
            inputs=payload.return_items,
            role="return",
        )

    fields = {
        "include_refund": bool(payload.include_refund),
        "include_reship": bool(payload.include_reship),
        "include_return": bool(payload.include_return),
        "currency": order.currency or "",
        "order_paid_amount": paid,
        "refund_amount": refund_amount,
        "refund_reason": payload.refund_reason.strip() if payload.include_refund else "",
        "reship_follow_order": bool(payload.reship_follow_order) if payload.include_reship else True,
        "reship_stock_place_id": reship_place_id,
        "reship_stock_place_name": reship_place_name,
        "reship_shipping_method": reship_shipping,
        "reship_recipient_name": reship_name,
        "reship_recipient_phone": reship_phone,
        "reship_address": reship_address,
        "return_stock_place_id": return_place_id,
        "return_stock_place_name": return_place_name,
        "return_tracking_number": return_tracking,
        "remark": payload.remark.strip(),
    }
    return fields, [*reship_items, *return_items]


def _serialize_tickets(
    db: Session, tenant_id: int, tickets: list[AfterSalesTicket]
) -> list[dict[str, Any]]:
    if not tickets:
        return []
    ticket_ids = [int(t.id) for t in tickets]
    store_names = channels_repo.get_store_names_map(
        db, tenant_id, {int(t.store_id) for t in tickets}
    )
    items = list(
        db.execute(
            select(AfterSalesTicketItem)
            .where(
                AfterSalesTicketItem.tenant_id == tenant_id,
                AfterSalesTicketItem.ticket_id.in_(ticket_ids),
            )
            .order_by(AfterSalesTicketItem.id.asc())
        )
        .scalars()
        .all()
    )
    items_by_ticket: dict[int, list[dict[str, Any]]] = {}
    for it in items:
        items_by_ticket.setdefault(int(it.ticket_id), []).append(
            {
                "id": int(it.id),
                "ticket_id": int(it.ticket_id),
                "item_role": it.item_role,
                "source_type": it.source_type,
                "order_item_id": int(it.order_item_id) if it.order_item_id else None,
                "product_id": int(it.product_id) if it.product_id else None,
                "sku_id": int(it.sku_id) if it.sku_id else None,
                "sku_code": it.sku_code,
                "item_name": it.item_name,
                "sku_name": it.sku_name,
                "image_url": it.image_url,
                "quantity": int(it.quantity),
            }
        )

    out: list[dict[str, Any]] = []
    for t in tickets:
        t_items = items_by_ticket.get(int(t.id), [])
        out.append(
            {
                "id": int(t.id),
                "ticket_no": t.ticket_no,
                "order_id": int(t.order_id),
                "store_id": int(t.store_id),
                "store_name": store_names.get(int(t.store_id), ""),
                "external_order_no": t.external_order_no,
                "channel": t.channel,
                "include_refund": bool(t.include_refund),
                "include_reship": bool(t.include_reship),
                "include_return": bool(t.include_return),
                "status": t.status,
                "currency": t.currency,
                "order_paid_amount": t.order_paid_amount,
                "refund_amount": t.refund_amount,
                "refund_reason": t.refund_reason,
                "reship_follow_order": bool(t.reship_follow_order),
                "reship_stock_place_id": int(t.reship_stock_place_id) if t.reship_stock_place_id else None,
                "reship_stock_place_name": t.reship_stock_place_name,
                "reship_shipping_method": t.reship_shipping_method,
                "reship_recipient_name": t.reship_recipient_name,
                "reship_recipient_phone": t.reship_recipient_phone,
                "reship_address": t.reship_address,
                "return_stock_place_id": int(t.return_stock_place_id) if t.return_stock_place_id else None,
                "return_stock_place_name": t.return_stock_place_name,
                "return_tracking_number": t.return_tracking_number,
                "remark": t.remark,
                "submitted_by": int(t.submitted_by),
                "submitted_by_name": t.submitted_by_name,
                "submitted_at": t.submitted_at,
                "reviewed_by": int(t.reviewed_by) if t.reviewed_by else None,
                "reviewed_by_name": t.reviewed_by_name,
                "reviewed_at": t.reviewed_at,
                "review_note": t.review_note,
                "created_at": t.created_at,
                "updated_at": t.updated_at,
                "reship_items": [x for x in t_items if x["item_role"] == "reship"],
                "return_items": [x for x in t_items if x["item_role"] == "return"],
            }
        )
    return out


def _require_ticket(
    db: Session, *, tenant_id: int, effective: EffectivePermissions, ticket_id: int
) -> AfterSalesTicket:
    ticket = db.execute(
        select(AfterSalesTicket).where(
            AfterSalesTicket.tenant_id == tenant_id, AfterSalesTicket.id == ticket_id
        )
    ).scalar_one_or_none()
    if ticket is None or ticket.status == STATUS_DELETED:
        raise AppError(ErrorCode.NOT_FOUND, "售后处理单不存在或已删除")
    allowed = _allowed_store_ids(effective)
    if allowed is not None and int(ticket.store_id) not in allowed:
        raise ScopeDeniedError("无权访问该店铺的售后单")
    return ticket


def create_ticket(
    db: Session,
    center: Session | None,
    *,
    tenant_id: int,
    effective: EffectivePermissions,
    actor_id: int,
    order_id: int,
    payload: AfterSalesTicketUpsertRequest,
) -> dict[str, Any]:
    order = order_sections.require_visible_order(
        db, tenant_id=tenant_id, effective=effective, order_id=order_id
    )
    fields, item_rows = _validate_and_prepare_fields(
        db, tenant_id=tenant_id, effective=effective, order=order, payload=payload
    )
    now_utc = utcnow()
    actor_name = _user_display_name(center, actor_id)
    ticket = AfterSalesTicket(
        tenant_id=tenant_id,
        ticket_no=_new_ticket_no(now_utc),
        order_id=int(order.id),
        store_id=int(order.store_id),
        external_order_no=order.external_order_no,
        channel=order.channel,
        status=STATUS_PENDING,
        submitted_by=int(actor_id),
        submitted_by_name=actor_name,
        submitted_at=now_utc,
        **fields,
    )
    db.add(ticket)
    db.flush()
    for row in item_rows:
        db.add(AfterSalesTicketItem(tenant_id=tenant_id, ticket_id=int(ticket.id), **row))
    db.flush()
    record_audit_log(
        db,
        tenant_id=tenant_id,
        action="after_sales.create",
        resource_type="after_sales_ticket",
        resource_id=int(ticket.id),
        actor_id=actor_id,
        summary=f"新建订单售后单 {ticket.ticket_no}（订单 {order.external_order_no}）",
        payload={"ticket_no": ticket.ticket_no, "order_id": int(order.id)},
    )
    return _serialize_tickets(db, tenant_id, [ticket])[0]


def update_and_resubmit_ticket(
    db: Session,
    center: Session | None,
    *,
    tenant_id: int,
    effective: EffectivePermissions,
    actor_id: int,
    ticket_id: int,
    payload: AfterSalesTicketUpsertRequest,
) -> dict[str, Any]:
    ticket = _require_ticket(db, tenant_id=tenant_id, effective=effective, ticket_id=ticket_id)
    if ticket.status != STATUS_RETURNED:
        raise AppError(ErrorCode.VALIDATION_ERROR, "只有「退回修改」状态的售后单才能修改重新提交")
    order = order_sections.require_visible_order(
        db, tenant_id=tenant_id, effective=effective, order_id=int(ticket.order_id)
    )
    fields, item_rows = _validate_and_prepare_fields(
        db,
        tenant_id=tenant_id,
        effective=effective,
        order=order,
        payload=payload,
        exclude_ticket_id=int(ticket.id),
    )
    for k, v in fields.items():
        setattr(ticket, k, v)
    now_utc = utcnow()
    ticket.status = STATUS_PENDING
    ticket.submitted_by = int(actor_id)
    ticket.submitted_by_name = _user_display_name(center, actor_id)
    ticket.submitted_at = now_utc

    db.query(AfterSalesTicketItem).filter(
        AfterSalesTicketItem.tenant_id == tenant_id,
        AfterSalesTicketItem.ticket_id == int(ticket.id),
    ).delete()
    db.flush()
    for row in item_rows:
        db.add(AfterSalesTicketItem(tenant_id=tenant_id, ticket_id=int(ticket.id), **row))
    db.flush()
    record_audit_log(
        db,
        tenant_id=tenant_id,
        action="after_sales.resubmit",
        resource_type="after_sales_ticket",
        resource_id=int(ticket.id),
        actor_id=actor_id,
        summary=f"修改并重新提交售后单 {ticket.ticket_no}",
        payload={"ticket_no": ticket.ticket_no},
    )
    return _serialize_tickets(db, tenant_id, [ticket])[0]


def approve_ticket(
    db: Session,
    center: Session | None,
    *,
    tenant_id: int,
    effective: EffectivePermissions,
    actor_id: int,
    ticket_id: int,
    review_note: str = "",
) -> dict[str, Any]:
    ticket = _require_ticket(db, tenant_id=tenant_id, effective=effective, ticket_id=ticket_id)
    if ticket.status != STATUS_PENDING:
        raise AppError(ErrorCode.VALIDATION_ERROR, "只有「等待审批」状态的售后单才能审批通过")
    ticket.status = STATUS_APPROVED
    ticket.reviewed_by = int(actor_id)
    ticket.reviewed_by_name = _user_display_name(center, actor_id)
    ticket.reviewed_at = utcnow()
    ticket.review_note = review_note.strip()
    db.flush()
    record_audit_log(
        db,
        tenant_id=tenant_id,
        action="after_sales.approve",
        resource_type="after_sales_ticket",
        resource_id=int(ticket.id),
        actor_id=actor_id,
        summary=f"审批通过售后单 {ticket.ticket_no}",
        payload={"review_note": ticket.review_note},
    )
    return _serialize_tickets(db, tenant_id, [ticket])[0]


def return_ticket_for_revision(
    db: Session,
    center: Session | None,
    *,
    tenant_id: int,
    effective: EffectivePermissions,
    actor_id: int,
    ticket_id: int,
    review_note: str,
) -> dict[str, Any]:
    note = review_note.strip()
    if not note:
        raise AppError(ErrorCode.VALIDATION_ERROR, "退回修改时必须填写退回原因说明")
    ticket = _require_ticket(db, tenant_id=tenant_id, effective=effective, ticket_id=ticket_id)
    if ticket.status != STATUS_PENDING:
        raise AppError(ErrorCode.VALIDATION_ERROR, "只有「等待审批」状态的售后单才能退回修改")
    ticket.status = STATUS_RETURNED
    ticket.reviewed_by = int(actor_id)
    ticket.reviewed_by_name = _user_display_name(center, actor_id)
    ticket.reviewed_at = utcnow()
    ticket.review_note = note
    db.flush()
    record_audit_log(
        db,
        tenant_id=tenant_id,
        action="after_sales.return_for_revision",
        resource_type="after_sales_ticket",
        resource_id=int(ticket.id),
        actor_id=actor_id,
        summary=f"退回修改售后单 {ticket.ticket_no}",
        payload={"review_note": note},
    )
    return _serialize_tickets(db, tenant_id, [ticket])[0]


def delete_ticket(
    db: Session,
    *,
    tenant_id: int,
    effective: EffectivePermissions,
    actor_id: int,
    ticket_id: int,
) -> dict[str, Any]:
    ticket = _require_ticket(db, tenant_id=tenant_id, effective=effective, ticket_id=ticket_id)
    ticket.status = STATUS_DELETED
    ticket.deleted_by = int(actor_id)
    ticket.deleted_at = utcnow()
    db.flush()
    record_audit_log(
        db,
        tenant_id=tenant_id,
        action="after_sales.delete",
        resource_type="after_sales_ticket",
        resource_id=int(ticket.id),
        actor_id=actor_id,
        summary=f"删除售后审批单 {ticket.ticket_no}",
        payload={"ticket_no": ticket.ticket_no, "order_id": int(ticket.order_id)},
    )
    return {"deleted": True, "id": str(ticket.id)}


def list_tickets(
    db: Session,
    *,
    tenant_id: int,
    effective: EffectivePermissions,
    order_id: int | None = None,
    status: str | None = None,
    service_type: str | None = None,
    q: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[dict[str, Any]], int]:
    allowed = _allowed_store_ids(effective)
    if allowed is not None and not allowed:
        return [], 0
    stmt = select(AfterSalesTicket).where(
        AfterSalesTicket.tenant_id == tenant_id,
        AfterSalesTicket.status != STATUS_DELETED,
    )
    if allowed is not None:
        stmt = stmt.where(AfterSalesTicket.store_id.in_(allowed))
    if order_id is not None:
        stmt = stmt.where(AfterSalesTicket.order_id == int(order_id))
    if status:
        stmt = stmt.where(AfterSalesTicket.status == status)
    if service_type == "refund":
        stmt = stmt.where(AfterSalesTicket.include_refund.is_(True))
    elif service_type == "reship":
        stmt = stmt.where(AfterSalesTicket.include_reship.is_(True))
    elif service_type == "return":
        stmt = stmt.where(AfterSalesTicket.include_return.is_(True))
    if q and q.strip():
        pat = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                AfterSalesTicket.ticket_no.like(pat),
                AfterSalesTicket.external_order_no.like(pat),
                AfterSalesTicket.submitted_by_name.like(pat),
                AfterSalesTicket.remark.like(pat),
            )
        )
    total = int(
        db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one() or 0
    )
    rows = (
        db.execute(
            stmt.order_by(AfterSalesTicket.id.desc())
            .offset(max(0, (page - 1) * page_size))
            .limit(max(1, min(page_size, 100)))
        )
        .scalars()
        .all()
    )
    return _serialize_tickets(db, tenant_id, list(rows)), total


def get_ticket_detail(
    db: Session,
    *,
    tenant_id: int,
    effective: EffectivePermissions,
    ticket_id: int,
) -> dict[str, Any]:
    ticket = _require_ticket(db, tenant_id=tenant_id, effective=effective, ticket_id=ticket_id)
    return _serialize_tickets(db, tenant_id, [ticket])[0]
