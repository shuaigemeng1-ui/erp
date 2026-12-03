"""客服管理与售后模块的 Pydantic 请求/响应契约。"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer

IdStr = Annotated[int, PlainSerializer(lambda value: str(value), return_type=str, when_used="json")]


class AfterSalesItemInput(BaseModel):
    """售后明细行输入（补发或退货）。"""

    model_config = ConfigDict(extra="forbid")

    source_type: Literal["order_item", "catalog_sku"] = Field(default="order_item", description="来源：order_item/catalog_sku")
    order_item_id: int | None = Field(default=None, ge=1, description="原订单明细ID")
    sku_id: int | None = Field(default=None, ge=1, description="系统 SKU ID")
    quantity: int = Field(ge=1, le=99999, description="数量（至少 1）")


class AfterSalesTicketUpsertRequest(BaseModel):
    """新建或退回后重新提交售后处理单。"""

    model_config = ConfigDict(extra="forbid")

    include_refund: bool = Field(default=False, description="是否申请退款")
    include_reship: bool = Field(default=False, description="是否申请补发")
    include_return: bool = Field(default=False, description="是否申请退货")

    refund_amount: Decimal = Field(default=Decimal("0"), ge=Decimal("0"), description="申请退款金额")
    refund_reason: str = Field(default="", max_length=255, description="退款原因")

    reship_follow_order: bool = Field(default=True, description="是否沿用原订单邮寄方式与仓库")
    reship_stock_place_id: int | None = Field(default=None, ge=1, description="自定义补发发货仓库ID")
    reship_shipping_method: str = Field(default="", max_length=128, description="自定义补发邮寄方式")
    reship_recipient_name: str = Field(default="", max_length=128, description="补发收件人")
    reship_recipient_phone: str = Field(default="", max_length=64, description="补发联系电话")
    reship_address: str = Field(default="", max_length=512, description="补发收货地址")
    reship_items: list[AfterSalesItemInput] = Field(default_factory=list, description="补发商品列表")

    return_stock_place_id: int | None = Field(default=None, ge=1, description="退货入库仓库ID")
    return_tracking_number: str = Field(default="", max_length=128, description="退货物流单号")
    return_items: list[AfterSalesItemInput] = Field(default_factory=list, description="退货商品列表")

    remark: str = Field(default="", max_length=1000, description="备注说明")


class AfterSalesReviewRequest(BaseModel):
    """审批通过或退回修改请求。"""

    model_config = ConfigDict(extra="forbid")

    review_note: str = Field(default="", max_length=500, description="审批备注或退回意见")


class AfterSalesTicketItemOut(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: IdStr
    ticket_id: IdStr
    item_role: str
    source_type: str
    order_item_id: IdStr | None = None
    product_id: IdStr | None = None
    sku_id: IdStr | None = None
    sku_code: str = ""
    item_name: str = ""
    sku_name: str = ""
    image_url: str = ""
    quantity: int


class AfterSalesTicketOut(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: IdStr
    ticket_no: str
    order_id: IdStr
    store_id: IdStr
    store_name: str = ""
    external_order_no: str
    channel: str
    include_refund: bool
    include_reship: bool
    include_return: bool
    status: str
    currency: str
    order_paid_amount: Decimal
    refund_amount: Decimal
    refund_reason: str = ""
    reship_follow_order: bool
    reship_stock_place_id: IdStr | None = None
    reship_stock_place_name: str = ""
    reship_shipping_method: str = ""
    reship_recipient_name: str = ""
    reship_recipient_phone: str = ""
    reship_address: str = ""
    return_stock_place_id: IdStr | None = None
    return_stock_place_name: str = ""
    return_tracking_number: str = ""
    remark: str = ""
    submitted_by: IdStr
    submitted_by_name: str = ""
    submitted_at: datetime | None = None
    reviewed_by: IdStr | None = None
    reviewed_by_name: str = ""
    reviewed_at: datetime | None = None
    review_note: str = ""
    created_at: datetime | None = None
    updated_at: datetime | None = None
    reship_items: list[AfterSalesTicketItemOut] = Field(default_factory=list)
    return_items: list[AfterSalesTicketItemOut] = Field(default_factory=list)


class AfterSalesDeleteOut(BaseModel):
    deleted: bool = True
    id: IdStr


class AfterSalesStockPlaceOut(BaseModel):
    id: IdStr
    code: str
    name: str
    is_default: bool = False


class AfterSalesOrderContextOut(BaseModel):
    model_config = ConfigDict(extra="allow")

    order_id: IdStr
    store_id: IdStr
    store_name: str = ""
    external_order_no: str
    channel: str
    status: str
    currency: str
    order_paid_amount: Decimal
    allocated_refund_amount: Decimal
    remaining_refundable_amount: Decimal
    default_shipping_method: str = ""
    default_recipient_name: str = ""
    default_recipient_phone: str = ""
    default_address: str = ""
    order_items: list[dict[str, Any]] = Field(default_factory=list)
    stock_places: list[AfterSalesStockPlaceOut] = Field(default_factory=list)


class CatalogSkuOptionOut(BaseModel):
    sku_id: IdStr
    product_id: IdStr
    sku_code: str
    product_name: str
    sku_name: str
    image_url: str = ""


class TikTokReturnSyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    store_id: int | None = Field(default=None, ge=1, description="指定店铺 ID（可选）")


class TikTokReturnSyncResultOut(BaseModel):
    synced_returns: int = 0
    synced_cancellations: int = 0
    stores: int = 0
    errors: list[str] = Field(default_factory=list)


class TikTokReturnApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: str = Field(default="APPROVE_RETURN", max_length=64, description="TikTok 审核通过动作")
    buyer_keep_item: bool | None = Field(default=None, description="是否允许买家保留商品（可选）")


class TikTokReturnRejectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: str = Field(default="REJECT_RETURN", max_length=64, description="TikTok 拒绝动作")
    reject_reason: str = Field(min_length=1, max_length=128, description="拒绝原因编码")
    comment: str = Field(default="", max_length=500, description="拒绝补充说明")


class TikTokReturnOrderOut(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: IdStr
    store_id: IdStr
    store_name: str = ""
    record_kind: str
    external_return_id: str
    external_order_no: str
    order_id: IdStr | None = None
    return_type: str = ""
    return_status: str = ""
    role: str = ""
    return_reason: str = ""
    return_reason_text: str = ""
    currency: str = ""
    refund_subtotal: Decimal = Decimal("0")
    refund_shipping_fee: Decimal = Decimal("0")
    refund_tax: Decimal = Decimal("0")
    refund_total: Decimal = Decimal("0")
    return_tracking_number: str = ""
    return_provider_name: str = ""
    return_method: str = ""
    is_quick_refund: bool = False
    line_items_json: list[dict[str, Any]] = Field(default_factory=list)
    platform_created_at: datetime | None = None
    platform_updated_at: datetime | None = None
    synced_at: datetime | None = None


class TikTokRejectReasonOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: str = ""
    text: str = ""


class TikTokReturnRecordsOut(BaseModel):
    records: list[dict[str, Any]] = Field(default_factory=list)
