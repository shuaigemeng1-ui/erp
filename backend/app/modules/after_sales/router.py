"""客服管理与售后路由（租户库）：TikTok 退款退货 + 订单售后处理工单与审批。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Path, Query

from app.api.deps import AccessSnapshotDep, CenterDb, TenantCtx, TenantDb, require_permission
from app.core.http import ApiEnvelope, PagedEnvelope, PageParams, paged, success
from app.core.permissions import Permission
from app.modules.after_sales import service as after_sales_service
from app.modules.after_sales import tiktok_service
from app.modules.after_sales.schemas import (
    AfterSalesDeleteOut,
    AfterSalesOrderContextOut,
    AfterSalesReviewRequest,
    AfterSalesTicketOut,
    AfterSalesTicketUpsertRequest,
    CatalogSkuOptionOut,
    TikTokRejectReasonOut,
    TikTokReturnApproveRequest,
    TikTokReturnOrderOut,
    TikTokReturnRecordsOut,
    TikTokReturnRejectRequest,
    TikTokReturnSyncRequest,
    TikTokReturnSyncResultOut,
)

router = APIRouter(prefix="/tenants/{tenant_id}/customer-service", tags=["customer-service"])

_READ = Depends(require_permission(Permission.AFTER_SALES_READ))
_CREATE = Depends(require_permission(Permission.AFTER_SALES_CREATE))
_APPROVE = Depends(require_permission(Permission.AFTER_SALES_APPROVE))
_TIKTOK_MANAGE = Depends(require_permission(Permission.AFTER_SALES_TIKTOK_MANAGE))


# --------------------------------------------------------------------------- 1. TikTok 退款退货
@router.get("/tiktok-returns", summary="TikTok 退款退货与取消单列表", response_model=PagedEnvelope[TikTokReturnOrderOut])
def list_tiktok_returns(
    tenant_ctx: TenantCtx,
    db: TenantDb,
    snapshot: AccessSnapshotDep,
    pagination: PageParams = Depends(),
    store_id: int | None = Query(default=None, ge=1),
    record_kind: str | None = Query(default=None, max_length=24),
    return_type: str | None = Query(default=None, max_length=48),
    return_status: str | None = Query(default=None, max_length=64),
    q: str | None = Query(default=None, max_length=100),
    _perm: Any = _READ,
) -> dict[str, Any]:
    items, total = tiktok_service.list_tiktok_returns(
        db,
        tenant_id=tenant_ctx.tenant_id,
        effective=snapshot.effective,
        store_id=store_id,
        record_kind=record_kind,
        return_type=return_type,
        return_status=return_status,
        q=q,
        page=pagination.page,
        page_size=pagination.page_size,
    )
    return paged(items, total, pagination.page, pagination.page_size)


@router.post("/tiktok-returns/sync", summary="同步 TikTok 退款退货与取消单", response_model=ApiEnvelope[TikTokReturnSyncResultOut])
def sync_tiktok_returns(
    tenant_ctx: TenantCtx,
    center: CenterDb,
    db: TenantDb,
    snapshot: AccessSnapshotDep,
    payload: TikTokReturnSyncRequest | None = None,
    _perm: Any = _TIKTOK_MANAGE,
) -> dict[str, Any]:
    result = tiktok_service.sync_tiktok_returns(
        center,
        db,
        tenant_id=tenant_ctx.tenant_id,
        effective=snapshot.effective,
        store_id=payload.store_id if payload else None,
        actor_id=tenant_ctx.user_id,
    )
    db.commit()
    return success(result)


@router.get("/tiktok-returns/{record_id}/records", summary="获取 TikTok 售后单审核流水", response_model=ApiEnvelope[TikTokReturnRecordsOut])
def get_tiktok_return_records(
    tenant_ctx: TenantCtx,
    center: CenterDb,
    db: TenantDb,
    snapshot: AccessSnapshotDep,
    record_id: int = Path(ge=1),
    _perm: Any = _READ,
) -> dict[str, Any]:
    return success(
        tiktok_service.fetch_return_records(
            center,
            db,
            tenant_id=tenant_ctx.tenant_id,
            effective=snapshot.effective,
            record_id=record_id,
        )
    )


@router.get("/tiktok-returns/{record_id}/reject-reasons", summary="获取 TikTok 拒绝原因选项", response_model=ApiEnvelope[list[TikTokRejectReasonOut]])
def get_tiktok_reject_reasons(
    tenant_ctx: TenantCtx,
    center: CenterDb,
    db: TenantDb,
    snapshot: AccessSnapshotDep,
    record_id: int = Path(ge=1),
    decision: str = Query("REJECT_RETURN", max_length=64),
    _perm: Any = _TIKTOK_MANAGE,
) -> dict[str, Any]:
    return success(
        tiktok_service.fetch_reject_reasons(
            center,
            db,
            tenant_id=tenant_ctx.tenant_id,
            effective=snapshot.effective,
            record_id=record_id,
            decision=decision,
        )
    )


@router.post("/tiktok-returns/{record_id}/approve", summary="同意 TikTok 退款退货/取消申请", response_model=ApiEnvelope[TikTokReturnOrderOut])
def approve_tiktok_return(
    tenant_ctx: TenantCtx,
    center: CenterDb,
    db: TenantDb,
    snapshot: AccessSnapshotDep,
    payload: TikTokReturnApproveRequest,
    record_id: int = Path(ge=1),
    _perm: Any = _TIKTOK_MANAGE,
) -> dict[str, Any]:
    row = tiktok_service.approve_tiktok_return(
        center,
        db,
        tenant_id=tenant_ctx.tenant_id,
        effective=snapshot.effective,
        actor_id=tenant_ctx.user_id,
        record_id=record_id,
        decision=payload.decision,
        buyer_keep_item=payload.buyer_keep_item,
    )
    db.commit()
    return success(row)


@router.post("/tiktok-returns/{record_id}/reject", summary="拒绝 TikTok 退款退货/取消申请", response_model=ApiEnvelope[TikTokReturnOrderOut])
def reject_tiktok_return(
    tenant_ctx: TenantCtx,
    center: CenterDb,
    db: TenantDb,
    snapshot: AccessSnapshotDep,
    payload: TikTokReturnRejectRequest,
    record_id: int = Path(ge=1),
    _perm: Any = _TIKTOK_MANAGE,
) -> dict[str, Any]:
    row = tiktok_service.reject_tiktok_return(
        center,
        db,
        tenant_id=tenant_ctx.tenant_id,
        effective=snapshot.effective,
        actor_id=tenant_ctx.user_id,
        record_id=record_id,
        decision=payload.decision,
        reject_reason=payload.reject_reason,
        comment=payload.comment,
    )
    db.commit()
    return success(row)


# --------------------------------------------------------------------------- 2. 内部售后处理工单与审批
@router.get("/orders/{order_id}/context", summary="获取订单新建/编辑售后上下文", response_model=ApiEnvelope[AfterSalesOrderContextOut])
def get_order_context(
    tenant_ctx: TenantCtx,
    db: TenantDb,
    snapshot: AccessSnapshotDep,
    order_id: int = Path(ge=1),
    _perm: Any = _READ,
) -> dict[str, Any]:
    return success(
        after_sales_service.get_order_after_sales_context(
            db,
            tenant_id=tenant_ctx.tenant_id,
            effective=snapshot.effective,
            order_id=order_id,
        )
    )


@router.get("/catalog-skus", summary="搜索系统商品 SKU（补发选品用）", response_model=ApiEnvelope[list[CatalogSkuOptionOut]])
def search_catalog_skus(
    tenant_ctx: TenantCtx,
    db: TenantDb,
    q: str = Query(default="", max_length=100),
    limit: int = Query(default=30, ge=1, le=100),
    _perm: Any = _CREATE,
) -> dict[str, Any]:
    return success(
        after_sales_service.search_catalog_sku_options(
            db, tenant_id=tenant_ctx.tenant_id, q=q, limit=limit
        )
    )


@router.get("/after-sales", summary="售后处理工单列表", response_model=PagedEnvelope[AfterSalesTicketOut])
def list_after_sales_tickets(
    tenant_ctx: TenantCtx,
    db: TenantDb,
    snapshot: AccessSnapshotDep,
    pagination: PageParams = Depends(),
    order_id: int | None = Query(default=None, ge=1),
    status: str | None = Query(default=None, max_length=32),
    service_type: str | None = Query(default=None, max_length=16),
    q: str | None = Query(default=None, max_length=100),
    _perm: Any = _READ,
) -> dict[str, Any]:
    items, total = after_sales_service.list_tickets(
        db,
        tenant_id=tenant_ctx.tenant_id,
        effective=snapshot.effective,
        order_id=order_id,
        status=status,
        service_type=service_type,
        q=q,
        page=pagination.page,
        page_size=pagination.page_size,
    )
    return paged(items, total, pagination.page, pagination.page_size)


@router.post("/orders/{order_id}/after-sales", summary="在订单下新建售后处理并提交审批", response_model=ApiEnvelope[AfterSalesTicketOut])
def create_order_after_sales_ticket(
    tenant_ctx: TenantCtx,
    center: CenterDb,
    db: TenantDb,
    snapshot: AccessSnapshotDep,
    payload: AfterSalesTicketUpsertRequest,
    order_id: int = Path(ge=1),
    _perm: Any = _CREATE,
) -> dict[str, Any]:
    row = after_sales_service.create_ticket(
        db,
        center,
        tenant_id=tenant_ctx.tenant_id,
        effective=snapshot.effective,
        actor_id=tenant_ctx.user_id,
        order_id=order_id,
        payload=payload,
    )
    db.commit()
    return success(row)


@router.get("/after-sales/{ticket_id}", summary="售后处理工单详情", response_model=ApiEnvelope[AfterSalesTicketOut])
def get_after_sales_ticket(
    tenant_ctx: TenantCtx,
    db: TenantDb,
    snapshot: AccessSnapshotDep,
    ticket_id: int = Path(ge=1),
    _perm: Any = _READ,
) -> dict[str, Any]:
    return success(
        after_sales_service.get_ticket_detail(
            db,
            tenant_id=tenant_ctx.tenant_id,
            effective=snapshot.effective,
            ticket_id=ticket_id,
        )
    )


@router.put("/after-sales/{ticket_id}", summary="退回修改后编辑并重新提交审批", response_model=ApiEnvelope[AfterSalesTicketOut])
def resubmit_after_sales_ticket(
    tenant_ctx: TenantCtx,
    center: CenterDb,
    db: TenantDb,
    snapshot: AccessSnapshotDep,
    payload: AfterSalesTicketUpsertRequest,
    ticket_id: int = Path(ge=1),
    _perm: Any = _CREATE,
) -> dict[str, Any]:
    row = after_sales_service.update_and_resubmit_ticket(
        db,
        center,
        tenant_id=tenant_ctx.tenant_id,
        effective=snapshot.effective,
        actor_id=tenant_ctx.user_id,
        ticket_id=ticket_id,
        payload=payload,
    )
    db.commit()
    return success(row)


@router.post("/after-sales/{ticket_id}/approve", summary="审批通过售后处理单", response_model=ApiEnvelope[AfterSalesTicketOut])
def approve_after_sales_ticket(
    tenant_ctx: TenantCtx,
    center: CenterDb,
    db: TenantDb,
    snapshot: AccessSnapshotDep,
    payload: AfterSalesReviewRequest | None = None,
    ticket_id: int = Path(ge=1),
    _perm: Any = _APPROVE,
) -> dict[str, Any]:
    row = after_sales_service.approve_ticket(
        db,
        center,
        tenant_id=tenant_ctx.tenant_id,
        effective=snapshot.effective,
        actor_id=tenant_ctx.user_id,
        ticket_id=ticket_id,
        review_note=payload.review_note if payload else "",
    )
    db.commit()
    return success(row)


@router.post("/after-sales/{ticket_id}/return", summary="退回修改售后处理单", response_model=ApiEnvelope[AfterSalesTicketOut])
def return_after_sales_ticket(
    tenant_ctx: TenantCtx,
    center: CenterDb,
    db: TenantDb,
    snapshot: AccessSnapshotDep,
    payload: AfterSalesReviewRequest,
    ticket_id: int = Path(ge=1),
    _perm: Any = _APPROVE,
) -> dict[str, Any]:
    row = after_sales_service.return_ticket_for_revision(
        db,
        center,
        tenant_id=tenant_ctx.tenant_id,
        effective=snapshot.effective,
        actor_id=tenant_ctx.user_id,
        ticket_id=ticket_id,
        review_note=payload.review_note,
    )
    db.commit()
    return success(row)


@router.delete("/after-sales/{ticket_id}", summary="删除售后审批单", response_model=ApiEnvelope[AfterSalesDeleteOut])
def delete_after_sales_ticket(
    tenant_ctx: TenantCtx,
    db: TenantDb,
    snapshot: AccessSnapshotDep,
    ticket_id: int = Path(ge=1),
    _perm: Any = _APPROVE,
) -> dict[str, Any]:
    row = after_sales_service.delete_ticket(
        db,
        tenant_id=tenant_ctx.tenant_id,
        effective=snapshot.effective,
        actor_id=tenant_ctx.user_id,
        ticket_id=ticket_id,
    )
    db.commit()
    return success(row)
