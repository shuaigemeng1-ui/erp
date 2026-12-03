"""客服管理与售后模块（租户库）：TikTok 退款退货记录、订单售后工单及关联明细。

约定：所有表无外键、带 ``tenant_id`` 与中文注释、金额一律 ``Money (DECIMAL(18,4))``。
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import IdMixin, Money, TenantBase, TenantIdMixin, TimestampMixin, table_options


class TikTokReturnOrder(IdMixin, TimestampMixin, TenantIdMixin, TenantBase):
    """TikTok 退款/退货/取消申请记录（由 TikTok OpenAPI 同步并操作）。"""

    __tablename__ = "tiktok_return_orders"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "store_id",
            "record_kind",
            "external_return_id",
            name="uq_tiktok_returns_tenant_store_kind_ext",
        ),
        Index("ix_tiktok_returns_tenant_order_no", "tenant_id", "external_order_no"),
        Index("ix_tiktok_returns_tenant_status", "tenant_id", "return_status"),
        table_options("TikTok 退款退货记录表"),
    )

    store_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="店铺ID")
    record_kind: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="return",
        server_default="return",
        comment="记录类别：return=退款退货单，cancellation=买家取消单",
    )
    external_return_id: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="TikTok 退款退货/取消单号"
    )
    external_order_no: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="关联平台订单号"
    )
    order_id: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True, comment="本地订单ID（已同步订单时关联）"
    )
    return_type: Mapped[str] = mapped_column(
        String(48),
        nullable=False,
        default="",
        server_default="",
        comment="售后类型：REFUND/RETURN_AND_REFUND/REPLACEMENT/CANCEL",
    )
    return_status: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="TikTok 平台售后状态"
    )
    role: Mapped[str] = mapped_column(
        String(32), nullable=False, default="", server_default="", comment="发起方角色（BUYER/SELLER/SYSTEM）"
    )
    return_reason: Mapped[str] = mapped_column(
        String(128), nullable=False, default="", server_default="", comment="售后原因编码"
    )
    return_reason_text: Mapped[str] = mapped_column(
        String(512), nullable=False, default="", server_default="", comment="售后原因描述"
    )
    currency: Mapped[str] = mapped_column(
        String(8), nullable=False, default="", server_default="", comment="币种（ISO 4217）"
    )
    refund_subtotal: Mapped[Decimal] = mapped_column(
        Money, nullable=False, default=0, server_default=text("0.0000"), comment="商品退款金额"
    )
    refund_shipping_fee: Mapped[Decimal] = mapped_column(
        Money, nullable=False, default=0, server_default=text("0.0000"), comment="退运费金额"
    )
    refund_tax: Mapped[Decimal] = mapped_column(
        Money, nullable=False, default=0, server_default=text("0.0000"), comment="退税费金额"
    )
    refund_total: Mapped[Decimal] = mapped_column(
        Money, nullable=False, default=0, server_default=text("0.0000"), comment="退款总额"
    )
    return_tracking_number: Mapped[str] = mapped_column(
        String(128), nullable=False, default="", server_default="", comment="退货物流单号"
    )
    return_provider_name: Mapped[str] = mapped_column(
        String(128), nullable=False, default="", server_default="", comment="退货物流承运商"
    )
    return_method: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="退货寄回方式"
    )
    is_quick_refund: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0"), comment="是否极速退款"
    )
    line_items_json: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON, nullable=True, comment="售后明细商品列表 JSON"
    )
    raw_payload: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="TikTok 原始返回数据 JSON"
    )
    platform_created_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="平台创建时间（UTC）"
    )
    platform_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="平台更新时间（UTC）"
    )
    synced_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="最近同步时间（UTC）"
    )


class AfterSalesTicket(IdMixin, TimestampMixin, TenantIdMixin, TenantBase):
    """ERP 内部订单售后处理单（退款 / 补发 / 退货，含提交与三级审批状态流转）。"""

    __tablename__ = "after_sales_tickets"
    __table_args__ = (
        UniqueConstraint("tenant_id", "ticket_no", name="uq_after_sales_tickets_tenant_no"),
        Index("ix_after_sales_tickets_tenant_order", "tenant_id", "order_id", "status"),
        Index("ix_after_sales_tickets_tenant_status_created", "tenant_id", "status", "created_at"),
        table_options("订单售后处理工单表"),
    )

    ticket_no: Mapped[str] = mapped_column(
        String(40), nullable=False, comment="售后工单号"
    )
    order_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="关联订单ID")
    store_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="店铺ID")
    external_order_no: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="平台订单号"
    )
    channel: Mapped[str] = mapped_column(
        String(32), nullable=False, default="", server_default="", comment="销售渠道"
    )

    include_refund: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0"), comment="是否包含退款"
    )
    include_reship: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0"), comment="是否包含补发"
    )
    include_return: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0"), comment="是否包含退货"
    )

    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="pending_approval",
        server_default="pending_approval",
        comment="审批状态：pending_approval=等待审批，approved=审批通过，returned_for_revision=退回修改，deleted=已删除",
    )

    currency: Mapped[str] = mapped_column(
        String(8), nullable=False, default="", server_default="", comment="订单币种"
    )
    order_paid_amount: Mapped[Decimal] = mapped_column(
        Money, nullable=False, default=0, server_default=text("0.0000"), comment="原订单实付金额快照"
    )
    refund_amount: Mapped[Decimal] = mapped_column(
        Money, nullable=False, default=0, server_default=text("0.0000"), comment="申请退款金额"
    )
    refund_reason: Mapped[str] = mapped_column(
        String(255), nullable=False, default="", server_default="", comment="退款原因"
    )

    reship_follow_order: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("1"),
        comment="补发是否沿用原订单邮寄方式与仓库",
    )
    reship_stock_place_id: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True, comment="补发发货仓库ID"
    )
    reship_stock_place_name: Mapped[str] = mapped_column(
        String(100), nullable=False, default="", server_default="", comment="补发发货仓库名称快照"
    )
    reship_shipping_method: Mapped[str] = mapped_column(
        String(128), nullable=False, default="", server_default="", comment="补发邮寄方式"
    )
    reship_recipient_name: Mapped[str] = mapped_column(
        String(128), nullable=False, default="", server_default="", comment="补发收件人"
    )
    reship_recipient_phone: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="补发联系电话"
    )
    reship_address: Mapped[str] = mapped_column(
        String(512), nullable=False, default="", server_default="", comment="补发收货地址"
    )

    return_stock_place_id: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True, comment="退货入库仓库ID"
    )
    return_stock_place_name: Mapped[str] = mapped_column(
        String(100), nullable=False, default="", server_default="", comment="退货入库仓库名称快照"
    )
    return_tracking_number: Mapped[str] = mapped_column(
        String(128), nullable=False, default="", server_default="", comment="退货物流单号"
    )

    remark: Mapped[str] = mapped_column(
        String(1000), nullable=False, default="", server_default="", comment="售后备注说明"
    )

    submitted_by: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="提交人用户ID")
    submitted_by_name: Mapped[str] = mapped_column(
        String(100), nullable=False, default="", server_default="", comment="提交人显示名称"
    )
    submitted_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, comment="提交审批时间（UTC）")

    reviewed_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="审批人用户ID")
    reviewed_by_name: Mapped[str] = mapped_column(
        String(100), nullable=False, default="", server_default="", comment="审批人显示名称"
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="审批时间（UTC）")
    review_note: Mapped[str] = mapped_column(
        String(500), nullable=False, default="", server_default="", comment="审批通过或退回意见"
    )

    deleted_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="删除人用户ID")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="删除时间（UTC）")


class AfterSalesTicketItem(IdMixin, TimestampMixin, TenantIdMixin, TenantBase):
    """订单售后工单关联商品明细（补发产品 / 退货产品）。"""

    __tablename__ = "after_sales_ticket_items"
    __table_args__ = (
        Index("ix_after_sales_items_tenant_ticket", "tenant_id", "ticket_id", "item_role"),
        table_options("售后处理商品明细表"),
    )

    ticket_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="售后工单ID")
    item_role: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="明细用途：reship=补发商品，return=退货商品"
    )
    source_type: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="order_item",
        server_default="order_item",
        comment="来源类型：order_item=原订单明细，catalog_sku=系统商品库SKU",
    )
    order_item_id: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True, comment="原订单明细ID（来源于本订单时）"
    )
    product_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="系统商品 SPU ID")
    sku_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="系统商品 SKU ID")
    sku_code: Mapped[str] = mapped_column(
        String(128), nullable=False, default="", server_default="", comment="SKU 编码"
    )
    item_name: Mapped[str] = mapped_column(
        String(255), nullable=False, default="", server_default="", comment="商品名称快照"
    )
    sku_name: Mapped[str] = mapped_column(
        String(255), nullable=False, default="", server_default="", comment="商品规格名称"
    )
    image_url: Mapped[str] = mapped_column(
        String(512), nullable=False, default="", server_default="", comment="商品图片链接"
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=1, comment="售后数量")
