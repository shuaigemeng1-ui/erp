"""TikTok Shop 退款退货 OpenAPI 同步与审批服务（return_refund v202309）。"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.access import EffectivePermissions
from app.core.errors import AppError, ErrorCode, ScopeDeniedError
from app.db.base import utcnow
from app.modules.after_sales.models_tenant import TikTokReturnOrder
from app.modules.audit.service import record as record_audit_log
from app.modules.channels import repository as channels_repo
from app.modules.channels import service as channels_service
from app.modules.channels.models_tenant import Store
from app.modules.channels.tiktok.client import TikTokApiError
from app.modules.sales.models_tenant import Order

logger = logging.getLogger("ventasync.after_sales.tiktok")


def _allowed_store_ids(effective: EffectivePermissions) -> list[int] | None:
    for perm in ("after_sales.read", "after_sales.tiktok.manage", "store.read"):
        if effective.has(perm):
            allowed = effective.allowed_ids(perm, "stores")
            return None if allowed is None else sorted(allowed)
    return []


def _parse_epoch(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    try:
        num = int(float(value))
        if num > 10_000_000_000:
            num //= 1000
        if num <= 0:
            return None
        return datetime.fromtimestamp(num, tz=UTC).replace(tzinfo=None)
    except (TypeError, ValueError, OSError):
        return None


def _dec(value: Any) -> Decimal:
    if value is None or value == "":
        return Decimal("0")
    try:
        return Decimal(str(value))
    except Exception:  # noqa: BLE001
        return Decimal("0")


def _link_local_orders(
    db: Session, tenant_id: int, store_id: int, order_nos: list[str]
) -> dict[str, int]:
    clean = sorted({str(x).strip() for x in order_nos if str(x).strip()})
    if not clean:
        return {}
    rows = db.execute(
        select(Order.id, Order.external_order_no).where(
            Order.tenant_id == tenant_id,
            Order.store_id == store_id,
            Order.external_order_no.in_(clean),
        )
    ).all()
    return {str(no): int(oid) for oid, no in rows}


def _upsert_return_record(
    db: Session,
    *,
    tenant_id: int,
    store_id: int,
    record_kind: str,
    raw: Mapping[str, Any],
    order_map: dict[str, int],
    now_utc: datetime,
) -> TikTokReturnOrder | None:
    is_cancel = record_kind == "cancellation"
    ext_id = str(
        raw.get("cancel_id") if is_cancel else raw.get("return_id") or ""
    ).strip()
    if not ext_id:
        return None
    ext_order_no = str(raw.get("order_id") or "").strip()
    refund = raw.get("refund_amount") if isinstance(raw.get("refund_amount"), Mapping) else {}
    line_items = (
        raw.get("cancel_line_items") if is_cancel else raw.get("return_line_items")
    )
    items_clean = [dict(x) for x in line_items if isinstance(x, Mapping)] if isinstance(line_items, list) else []

    existing = db.execute(
        select(TikTokReturnOrder).where(
            TikTokReturnOrder.tenant_id == tenant_id,
            TikTokReturnOrder.store_id == store_id,
            TikTokReturnOrder.record_kind == record_kind,
            TikTokReturnOrder.external_return_id == ext_id,
        )
    ).scalar_one_or_none()
    if existing is None:
        existing = TikTokReturnOrder(
            tenant_id=tenant_id,
            store_id=store_id,
            record_kind=record_kind,
            external_return_id=ext_id,
        )
        db.add(existing)

    existing.external_order_no = ext_order_no
    existing.order_id = order_map.get(ext_order_no)
    existing.return_type = str(
        raw.get("cancel_type") if is_cancel else raw.get("return_type") or ("CANCEL" if is_cancel else "")
    )
    existing.return_status = str(
        raw.get("cancel_status") if is_cancel else raw.get("return_status") or ""
    )
    existing.role = str(raw.get("role") or "")
    existing.return_reason = str(
        raw.get("cancel_reason") if is_cancel else raw.get("return_reason") or ""
    )
    existing.return_reason_text = str(
        raw.get("cancel_reason_text") if is_cancel else raw.get("return_reason_text") or ""
    )
    existing.currency = str(refund.get("currency") or "")
    existing.refund_subtotal = _dec(refund.get("refund_subtotal"))
    existing.refund_shipping_fee = _dec(refund.get("refund_shipping_fee"))
    existing.refund_tax = _dec(refund.get("refund_tax"))
    existing.refund_total = _dec(refund.get("refund_total"))
    existing.return_tracking_number = str(raw.get("return_tracking_number") or "")
    existing.return_provider_name = str(raw.get("return_provider_name") or "")
    existing.return_method = str(raw.get("return_method") or "")
    existing.is_quick_refund = bool(raw.get("is_quick_refund", False))
    existing.line_items_json = items_clean
    existing.raw_payload = dict(raw)
    existing.platform_created_at = _parse_epoch(raw.get("create_time"))
    existing.platform_updated_at = _parse_epoch(raw.get("update_time"))
    existing.synced_at = now_utc
    db.flush()
    return existing


def sync_tiktok_returns(
    center: Session,
    db: Session,
    *,
    tenant_id: int,
    effective: EffectivePermissions,
    store_id: int | None = None,
    actor_id: int | None = None,
) -> dict[str, Any]:
    """从 TikTok Shop OpenAPI 拉取退款退货单与取消单并同步入库。"""
    allowed = _allowed_store_ids(effective)
    stmt = select(Store).where(
        Store.tenant_id == tenant_id,
        Store.channel == "tiktok",
        Store.status == "connected",
    )
    if store_id is not None:
        if allowed is not None and int(store_id) not in allowed:
            raise ScopeDeniedError("无权操作该店铺的退款退货")
        stmt = stmt.where(Store.id == int(store_id))
    elif allowed is not None:
        if not allowed:
            return {"synced_returns": 0, "synced_cancellations": 0, "stores": 0, "errors": []}
        stmt = stmt.where(Store.id.in_(allowed))

    stores = list(db.execute(stmt.order_by(Store.id.asc())).scalars().all())
    synced_returns = 0
    synced_cancellations = 0
    errors: list[str] = []
    now_utc = utcnow()

    for store in stores:
        try:
            client = channels_service.build_tiktok_client(center, db, tenant_id, store)
            # 1. 退款/退货/换货单
            raw_returns: list[dict[str, Any]] = []
            page_token = ""
            for _ in range(10):
                res = client.search_returns(page_size=50, page_token=page_token)
                data = res.get("data") if isinstance(res, Mapping) else {}
                batch = data.get("return_orders") if isinstance(data, Mapping) else []
                if isinstance(batch, list):
                    raw_returns.extend(dict(x) for x in batch if isinstance(x, Mapping))
                page_token = str(data.get("next_page_token") or "").strip() if isinstance(data, Mapping) else ""
                if not page_token:
                    break

            # 2. 买家取消单
            raw_cancels: list[dict[str, Any]] = []
            page_token = ""
            for _ in range(10):
                res = client.search_cancellations(page_size=50, page_token=page_token)
                data = res.get("data") if isinstance(res, Mapping) else {}
                batch = data.get("cancellations") if isinstance(data, Mapping) else []
                if isinstance(batch, list):
                    raw_cancels.extend(dict(x) for x in batch if isinstance(x, Mapping))
                page_token = str(data.get("next_page_token") or "").strip() if isinstance(data, Mapping) else ""
                if not page_token:
                    break

            all_order_nos = [str(r.get("order_id") or "") for r in (*raw_returns, *raw_cancels)]
            order_map = _link_local_orders(db, tenant_id, int(store.id), all_order_nos)

            for r in raw_returns:
                if _upsert_return_record(
                    db, tenant_id=tenant_id, store_id=int(store.id), record_kind="return", raw=r, order_map=order_map, now_utc=now_utc
                ):
                    synced_returns += 1
            for c_item in raw_cancels:
                if _upsert_return_record(
                    db, tenant_id=tenant_id, store_id=int(store.id), record_kind="cancellation", raw=c_item, order_map=order_map, now_utc=now_utc
                ):
                    synced_cancellations += 1
        except TikTokApiError as exc:
            logger.warning("同步店铺 %s TikTok 退款退货失败：%s", store.id, exc)
            errors.append(f"{store.name}: {exc.message}")
        except Exception as exc:  # noqa: BLE001
            logger.exception("同步店铺 %s TikTok 退款退货异常", store.id)
            errors.append(f"{store.name}: {str(exc)[:180]}")

    record_audit_log(
        db,
        tenant_id=tenant_id,
        action="after_sales.tiktok.sync",
        resource_type="tiktok_return_order",
        resource_id=store_id,
        actor_id=actor_id,
        summary=f"同步 TikTok 退款退货（退货单 {synced_returns} 条，取消单 {synced_cancellations} 条）",
        payload={"stores": len(stores), "errors": errors[:5]},
    )
    return {
        "synced_returns": synced_returns,
        "synced_cancellations": synced_cancellations,
        "stores": len(stores),
        "errors": errors,
    }


def _serialize_returns(
    db: Session, tenant_id: int, rows: list[TikTokReturnOrder]
) -> list[dict[str, Any]]:
    if not rows:
        return []
    store_names = channels_repo.get_store_names_map(
        db, tenant_id, {int(r.store_id) for r in rows}
    )
    return [
        {
            "id": int(r.id),
            "store_id": int(r.store_id),
            "store_name": store_names.get(int(r.store_id), ""),
            "record_kind": r.record_kind,
            "external_return_id": r.external_return_id,
            "external_order_no": r.external_order_no,
            "order_id": int(r.order_id) if r.order_id else None,
            "return_type": r.return_type,
            "return_status": r.return_status,
            "role": r.role,
            "return_reason": r.return_reason,
            "return_reason_text": r.return_reason_text,
            "currency": r.currency,
            "refund_subtotal": r.refund_subtotal,
            "refund_shipping_fee": r.refund_shipping_fee,
            "refund_tax": r.refund_tax,
            "refund_total": r.refund_total,
            "return_tracking_number": r.return_tracking_number,
            "return_provider_name": r.return_provider_name,
            "return_method": r.return_method,
            "is_quick_refund": bool(r.is_quick_refund),
            "line_items_json": list(r.line_items_json or []),
            "platform_created_at": r.platform_created_at,
            "platform_updated_at": r.platform_updated_at,
            "synced_at": r.synced_at,
        }
        for r in rows
    ]


def _require_return_record(
    db: Session, *, tenant_id: int, effective: EffectivePermissions, record_id: int
) -> TikTokReturnOrder:
    row = db.execute(
        select(TikTokReturnOrder).where(
            TikTokReturnOrder.tenant_id == tenant_id, TikTokReturnOrder.id == record_id
        )
    ).scalar_one_or_none()
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, "TikTok 退款退货记录不存在")
    allowed = _allowed_store_ids(effective)
    if allowed is not None and int(row.store_id) not in allowed:
        raise ScopeDeniedError("无权操作该店铺的退款退货单")
    return row


def list_tiktok_returns(
    db: Session,
    *,
    tenant_id: int,
    effective: EffectivePermissions,
    store_id: int | None = None,
    record_kind: str | None = None,
    return_type: str | None = None,
    return_status: str | None = None,
    q: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[dict[str, Any]], int]:
    allowed = _allowed_store_ids(effective)
    if allowed is not None and not allowed:
        return [], 0
    stmt = select(TikTokReturnOrder).where(TikTokReturnOrder.tenant_id == tenant_id)
    if allowed is not None:
        stmt = stmt.where(TikTokReturnOrder.store_id.in_(allowed))
    if store_id is not None:
        stmt = stmt.where(TikTokReturnOrder.store_id == int(store_id))
    if record_kind:
        stmt = stmt.where(TikTokReturnOrder.record_kind == record_kind)
    if return_type:
        stmt = stmt.where(TikTokReturnOrder.return_type == return_type)
    if return_status:
        stmt = stmt.where(TikTokReturnOrder.return_status == return_status)
    if q and q.strip():
        pat = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                TikTokReturnOrder.external_return_id.like(pat),
                TikTokReturnOrder.external_order_no.like(pat),
                TikTokReturnOrder.return_reason_text.like(pat),
                TikTokReturnOrder.return_tracking_number.like(pat),
            )
        )
    total = int(
        db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one() or 0
    )
    rows = (
        db.execute(
            stmt.order_by(TikTokReturnOrder.platform_updated_at.desc(), TikTokReturnOrder.id.desc())
            .offset(max(0, (page - 1) * page_size))
            .limit(max(1, min(page_size, 100)))
        )
        .scalars()
        .all()
    )
    return _serialize_returns(db, tenant_id, list(rows)), total


def _client_for_record(center: Session, db: Session, tenant_id: int, record: TikTokReturnOrder):
    store = db.execute(
        select(Store).where(Store.tenant_id == tenant_id, Store.id == int(record.store_id))
    ).scalar_one_or_none()
    if store is None or store.status != "connected":
        raise AppError(ErrorCode.STORE_NOT_CONNECTED, "关联 TikTok 店铺未连接或已断开")
    return channels_service.build_tiktok_client(center, db, tenant_id, store)


def fetch_return_records(
    center: Session,
    db: Session,
    *,
    tenant_id: int,
    effective: EffectivePermissions,
    record_id: int,
) -> dict[str, Any]:
    record = _require_return_record(db, tenant_id=tenant_id, effective=effective, record_id=record_id)
    if record.record_kind == "cancellation":
        return {"records": []}
    client = _client_for_record(center, db, tenant_id, record)
    try:
        res = client.get_return_records(record.external_return_id)
    except TikTokApiError as exc:
        raise AppError(ErrorCode.SERVICE_UNAVAILABLE, f"读取 TikTok 审核记录失败：{exc.message}") from exc
    data = res.get("data") if isinstance(res, Mapping) else {}
    recs = data.get("records") if isinstance(data, Mapping) else []
    return {"records": list(recs) if isinstance(recs, list) else []}


def fetch_reject_reasons(
    center: Session,
    db: Session,
    *,
    tenant_id: int,
    effective: EffectivePermissions,
    record_id: int,
    decision: str,
) -> list[dict[str, Any]]:
    record = _require_return_record(db, tenant_id=tenant_id, effective=effective, record_id=record_id)
    client = _client_for_record(center, db, tenant_id, record)
    try:
        res = client.get_reject_reasons(
            return_or_cancel_id=record.external_return_id, decision=decision
        )
    except TikTokApiError as exc:
        raise AppError(ErrorCode.VALIDATION_ERROR, f"无法获取平台拒绝原因：{exc.message}") from exc
    data = res.get("data") if isinstance(res, Mapping) else {}
    reasons = data.get("reasons") if isinstance(data, Mapping) else []
    if not isinstance(reasons, list):
        return []
    return [
        {
            "name": str(item.get("name") or ""),
            "text": str(item.get("text") or item.get("name") or ""),
        }
        for item in reasons
        if isinstance(item, Mapping)
    ]


def _refresh_single_record(db: Session, client, tenant_id: int, record: TikTokReturnOrder) -> None:
    try:
        now_utc = utcnow()
        if record.record_kind == "cancellation":
            res = client.search_cancellations(cancel_ids=[record.external_return_id], page_size=5)
            items = ((res.get("data") or {}).get("cancellations") or []) if isinstance(res, Mapping) else []
        else:
            res = client.search_returns(return_ids=[record.external_return_id], page_size=5)
            items = ((res.get("data") or {}).get("return_orders") or []) if isinstance(res, Mapping) else []
        if items and isinstance(items[0], Mapping):
            order_map = _link_local_orders(
                db, tenant_id, int(record.store_id), [str(items[0].get("order_id") or "")]
            )
            _upsert_return_record(
                db,
                tenant_id=tenant_id,
                store_id=int(record.store_id),
                record_kind=record.record_kind,
                raw=items[0],
                order_map=order_map,
                now_utc=now_utc,
            )
    except Exception:  # noqa: BLE001 - 回刷失败不阻断已成功提交的同意/拒绝动作
        logger.warning("审批后回刷 TikTok 单据失败 id=%s", record.external_return_id)


def approve_tiktok_return(
    center: Session,
    db: Session,
    *,
    tenant_id: int,
    effective: EffectivePermissions,
    actor_id: int,
    record_id: int,
    decision: str,
    buyer_keep_item: bool | None = None,
) -> dict[str, Any]:
    record = _require_return_record(db, tenant_id=tenant_id, effective=effective, record_id=record_id)
    client = _client_for_record(center, db, tenant_id, record)
    idem = uuid.uuid4().hex
    try:
        if record.record_kind == "cancellation":
            client.approve_cancellation(record.external_return_id, idempotency_key=idem)
        else:
            client.approve_return(
                record.external_return_id,
                decision=decision,
                buyer_keep_item=buyer_keep_item,
                idempotency_key=idem,
            )
    except TikTokApiError as exc:
        raise AppError(ErrorCode.VALIDATION_ERROR, f"TikTok 同意操作失败：{exc.message}") from exc

    _refresh_single_record(db, client, tenant_id, record)
    record_audit_log(
        db,
        tenant_id=tenant_id,
        action="after_sales.tiktok.approve",
        resource_type="tiktok_return_order",
        resource_id=int(record.id),
        actor_id=actor_id,
        summary=f"同意 TikTok 售后 {record.external_return_id}（{decision}）",
        payload={"decision": decision, "record_kind": record.record_kind},
    )
    return _serialize_returns(db, tenant_id, [record])[0]


def reject_tiktok_return(
    center: Session,
    db: Session,
    *,
    tenant_id: int,
    effective: EffectivePermissions,
    actor_id: int,
    record_id: int,
    decision: str,
    reject_reason: str,
    comment: str = "",
) -> dict[str, Any]:
    record = _require_return_record(db, tenant_id=tenant_id, effective=effective, record_id=record_id)
    client = _client_for_record(center, db, tenant_id, record)
    idem = uuid.uuid4().hex
    try:
        if record.record_kind == "cancellation":
            client.reject_cancellation(
                record.external_return_id,
                reject_reason=reject_reason,
                comment=comment,
                idempotency_key=idem,
            )
        else:
            client.reject_return(
                record.external_return_id,
                decision=decision,
                reject_reason=reject_reason,
                comment=comment,
                idempotency_key=idem,
            )
    except TikTokApiError as exc:
        raise AppError(ErrorCode.VALIDATION_ERROR, f"TikTok 拒绝操作失败：{exc.message}") from exc

    _refresh_single_record(db, client, tenant_id, record)
    record_audit_log(
        db,
        tenant_id=tenant_id,
        action="after_sales.tiktok.reject",
        resource_type="tiktok_return_order",
        resource_id=int(record.id),
        actor_id=actor_id,
        summary=f"拒绝 TikTok 售后 {record.external_return_id}（{reject_reason}）",
        payload={"decision": decision, "reject_reason": reject_reason},
    )
    return _serialize_returns(db, tenant_id, [record])[0]
