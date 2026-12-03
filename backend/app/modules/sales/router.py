"""订单路由（租户库）。

* ``GET  /tenants/{tenant_id}/orders``                 订单列表（按店铺数据范围过滤）
* ``GET  /tenants/{tenant_id}/orders/{order_id}``     订单详情（明细 / 状态历史 / 库存影响）
* ``POST /tenants/{tenant_id}/orders/sync``           手动触发拉单（202 + task_id）

权限：列表 / 详情需 ``order.read``，同步需 ``order.sync``；数据范围在 Service 层校验，
对象不可见统一返回 404（不泄漏其它店铺订单是否存在）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import BaseModel, ConfigDict

from app.api.deps import AccessSnapshotDep, TenantCtx, TenantDb, require_permission
from app.core.http import ApiEnvelope, IdStr, PagedEnvelope, PageParams, paged, success
from app.core.permissions import Permission
from app.modules.audit.idempotency import execute_idempotent, extract_idempotency_key
from app.modules.channels import repository as channels_repo
from app.modules.sales import order_sections
from app.modules.sales import service as sales_service
from app.modules.sales.models_tenant import PlatformOrderRaw
from app.modules.sales.schemas import (
    OrderDetailOut,
    OrderFulfillmentOut,
    OrderItemDetailOut,
    OrderItemOut,
    OrderOut,
    OrderPaymentOut,
    OrderRawOut,
    OrderStatusHistoryOut,
    OrderStockEffectDetailOut,
    OrderStockEffectOut,
    OrderSummaryOut,
    OrderSyncRequest,
)

router = APIRouter(prefix="/tenants/{tenant_id}/orders", tags=["orders"])


class OrderSyncAcceptedOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    task_id: IdStr


_ORDER_READ = Depends(require_permission(Permission.ORDER_READ))
_ORDER_SYNC = Depends(require_permission(Permission.ORDER_SYNC))


@router.get("", summary="订单列表", response_model=PagedEnvelope[OrderOut])
def list_orders(
    tenant_ctx: TenantCtx,
    db: TenantDb,
    snapshot: AccessSnapshotDep,
    pagination: PageParams = Depends(),
    status: str | None = Query(default=None, max_length=32, description="归一化订单状态"),
    store_id: int | None = Query(default=None, ge=1, description="店铺ID"),
    q: str | None = Query(default=None, max_length=100, description="订单号 / 买家模糊搜索"),
    date_from: datetime | None = Query(default=None, description="下单时间起（UTC）"),
    date_to: datetime | None = Query(default=None, description="下单时间止（UTC）"),
    _permission: Any = _ORDER_READ,
) -> dict[str, Any]:
    items, total = sales_service.list_order_page(
        db,
        tenant_id=tenant_ctx.tenant_id,
        effective=snapshot.effective,
        page=pagination.page,
        page_size=pagination.page_size,
        status=status,
        store_id=store_id,
        q=q,
        date_from=date_from,
        date_to=date_to,
    )
    store_ids = {int(order.store_id) for order in items}
    store_names = channels_repo.get_store_names_map(db, tenant_ctx.tenant_id, store_ids)
    return paged(
        [OrderOut.from_model(order, store_name=store_names.get(int(order.store_id), "")) for order in items],
        total,
        pagination.page,
        pagination.page_size,
    )


@router.get("/{order_id}", summary="订单详情", response_model=ApiEnvelope[OrderDetailOut])
def get_order(
    tenant_ctx: TenantCtx,
    db: TenantDb,
    snapshot: AccessSnapshotDep,
    order_id: int = Path(ge=1, description="订单ID"),
    _permission: Any = _ORDER_READ,
) -> dict[str, Any]:
    detail = sales_service.load_order_detail(
        db,
        tenant_id=tenant_ctx.tenant_id,
        effective=snapshot.effective,
        order_id=order_id,
    )
    store_names = channels_repo.get_store_names_map(
        db, tenant_ctx.tenant_id, [int(detail.order.store_id)]
    )
    store_name = store_names.get(int(detail.order.store_id), "")
    raw_row = db.get(PlatformOrderRaw, int(detail.order.raw_id)) if detail.order.raw_id else None
    payload = OrderDetailOut(
        **OrderOut.from_model(detail.order, store_name=store_name).model_dump(),
        items=[OrderItemOut.from_model(item) for item in detail.items],
        history=[OrderStatusHistoryOut.from_model(row) for row in detail.history],
        stock_effects=[OrderStockEffectOut.from_model(row) for row in detail.effects],
        raw=dict(raw_row.payload or {}) if raw_row is not None and isinstance(raw_row.payload, dict) else {},
    )
    return success(payload)


@router.get("/{order_id}/summary", summary="订单详情-概览信息", response_model=ApiEnvelope[OrderSummaryOut])
def get_order_summary(
    tenant_ctx: TenantCtx,
    db: TenantDb,
    snapshot: AccessSnapshotDep,
    order_id: int = Path(ge=1, description="订单ID"),
    _permission: Any = _ORDER_READ,
) -> dict[str, Any]:
    return success(
        order_sections.load_order_summary(
            db, tenant_id=tenant_ctx.tenant_id, effective=snapshot.effective, order_id=order_id
        )
    )


@router.get("/{order_id}/items", summary="订单详情-商品明细", response_model=ApiEnvelope[list[OrderItemDetailOut]])
def get_order_items(
    tenant_ctx: TenantCtx,
    db: TenantDb,
    snapshot: AccessSnapshotDep,
    order_id: int = Path(ge=1, description="订单ID"),
    _permission: Any = _ORDER_READ,
) -> dict[str, Any]:
    return success(
        order_sections.load_order_items_section(
            db, tenant_id=tenant_ctx.tenant_id, effective=snapshot.effective, order_id=order_id
        )
    )


@router.get("/{order_id}/fulfillment", summary="订单详情-物流与收货信息", response_model=ApiEnvelope[OrderFulfillmentOut])
def get_order_fulfillment(
    tenant_ctx: TenantCtx,
    db: TenantDb,
    snapshot: AccessSnapshotDep,
    order_id: int = Path(ge=1, description="订单ID"),
    _permission: Any = _ORDER_READ,
) -> dict[str, Any]:
    return success(
        order_sections.load_order_fulfillment_section(
            db, tenant_id=tenant_ctx.tenant_id, effective=snapshot.effective, order_id=order_id
        )
    )


@router.get("/{order_id}/payment", summary="订单详情-金额与支付明细", response_model=ApiEnvelope[OrderPaymentOut])
def get_order_payment(
    tenant_ctx: TenantCtx,
    db: TenantDb,
    snapshot: AccessSnapshotDep,
    order_id: int = Path(ge=1, description="订单ID"),
    _permission: Any = _ORDER_READ,
) -> dict[str, Any]:
    return success(
        order_sections.load_order_payment_section(
            db, tenant_id=tenant_ctx.tenant_id, effective=snapshot.effective, order_id=order_id
        )
    )


@router.get("/{order_id}/history", summary="订单详情-状态流转历史", response_model=ApiEnvelope[list[OrderStatusHistoryOut]])
def get_order_history(
    tenant_ctx: TenantCtx,
    db: TenantDb,
    snapshot: AccessSnapshotDep,
    order_id: int = Path(ge=1, description="订单ID"),
    _permission: Any = _ORDER_READ,
) -> dict[str, Any]:
    return success(
        order_sections.load_order_history_section(
            db, tenant_id=tenant_ctx.tenant_id, effective=snapshot.effective, order_id=order_id
        )
    )


@router.get("/{order_id}/stock-effects", summary="订单详情-库存影响明细", response_model=ApiEnvelope[list[OrderStockEffectDetailOut]])
def get_order_stock_effects(
    tenant_ctx: TenantCtx,
    db: TenantDb,
    snapshot: AccessSnapshotDep,
    order_id: int = Path(ge=1, description="订单ID"),
    _permission: Any = _ORDER_READ,
) -> dict[str, Any]:
    return success(
        order_sections.load_order_stock_effects_section(
            db, tenant_id=tenant_ctx.tenant_id, effective=snapshot.effective, order_id=order_id
        )
    )


@router.get("/{order_id}/raw", summary="订单详情-平台原始报文", response_model=ApiEnvelope[OrderRawOut])
def get_order_raw(
    tenant_ctx: TenantCtx,
    db: TenantDb,
    snapshot: AccessSnapshotDep,
    order_id: int = Path(ge=1, description="订单ID"),
    _permission: Any = _ORDER_READ,
) -> dict[str, Any]:
    return success(
        order_sections.load_order_raw_section(
            db, tenant_id=tenant_ctx.tenant_id, effective=snapshot.effective, order_id=order_id
        )
    )


@router.post("/sync", status_code=202, summary="手动同步订单（异步）", response_model=ApiEnvelope[OrderSyncAcceptedOut])
def sync_orders(
    tenant_ctx: TenantCtx,
    db: TenantDb,
    snapshot: AccessSnapshotDep,
    request: Request,
    payload: OrderSyncRequest | None = None,
    _permission: Any = _ORDER_SYNC,
) -> Any:
    idempotency_key = extract_idempotency_key(request)

    def _run() -> dict[str, Any]:
        run_id = sales_service.request_manual_order_sync(
            db,
            tenant_id=tenant_ctx.tenant_id,
            store_id=payload.store_id if payload else None,
            effective=snapshot.effective,
            actor_id=tenant_ctx.user_id,
        )
        db.commit()
        return success({"task_id": str(run_id)})

    return execute_idempotent(
        db,
        tenant_id=tenant_ctx.tenant_id,
        idempotency_key=idempotency_key,
        endpoint="POST:/orders/sync",
        payload=payload.model_dump(mode="json") if payload is not None else {},
        fn=_run,
        status_code=202,
    )
