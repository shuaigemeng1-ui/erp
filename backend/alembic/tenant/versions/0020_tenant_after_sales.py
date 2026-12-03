"""tenant_0020 客服管理（TikTok 退款退货 + 订单售后处理工单与审批）。

Revision ID: tenant_0020
Revises: tenant_0019
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy import inspect

revision = "tenant_0020"
down_revision = "tenant_0019"
branch_labels = None
depends_on = None


def _has_table(table_name: str) -> bool:
    if context.is_offline_mode():
        return False
    return inspect(op.get_bind()).has_table(table_name)


def upgrade() -> None:
    if not _has_table("tiktok_return_orders"):
        op.create_table(
            "tiktok_return_orders",
            sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False, comment="主键ID"),
            sa.Column("tenant_id", sa.BigInteger(), nullable=False, comment="租户ID"),
            sa.Column("store_id", sa.BigInteger(), nullable=False, comment="店铺ID"),
            sa.Column(
                "record_kind",
                sa.String(length=24),
                nullable=False,
                server_default=sa.text("'return'"),
                comment="记录类别：return=退款退货单，cancellation=买家取消单",
            ),
            sa.Column("external_return_id", sa.String(length=64), nullable=False, comment="TikTok 退款退货/取消单号"),
            sa.Column("external_order_no", sa.String(length=64), nullable=False, server_default=sa.text("''"), comment="关联平台订单号"),
            sa.Column("order_id", sa.BigInteger(), nullable=True, comment="本地订单ID（已同步订单时关联）"),
            sa.Column("return_type", sa.String(length=48), nullable=False, server_default=sa.text("''"), comment="售后类型：REFUND/RETURN_AND_REFUND/REPLACEMENT/CANCEL"),
            sa.Column("return_status", sa.String(length=64), nullable=False, server_default=sa.text("''"), comment="TikTok 平台售后状态"),
            sa.Column("role", sa.String(length=32), nullable=False, server_default=sa.text("''"), comment="发起方角色（BUYER/SELLER/SYSTEM）"),
            sa.Column("return_reason", sa.String(length=128), nullable=False, server_default=sa.text("''"), comment="售后原因编码"),
            sa.Column("return_reason_text", sa.String(length=512), nullable=False, server_default=sa.text("''"), comment="售后原因描述"),
            sa.Column("currency", sa.String(length=8), nullable=False, server_default=sa.text("''"), comment="币种（ISO 4217）"),
            sa.Column("refund_subtotal", sa.Numeric(18, 4), nullable=False, server_default=sa.text("0.0000"), comment="商品退款金额"),
            sa.Column("refund_shipping_fee", sa.Numeric(18, 4), nullable=False, server_default=sa.text("0.0000"), comment="退运费金额"),
            sa.Column("refund_tax", sa.Numeric(18, 4), nullable=False, server_default=sa.text("0.0000"), comment="退税费金额"),
            sa.Column("refund_total", sa.Numeric(18, 4), nullable=False, server_default=sa.text("0.0000"), comment="退款总额"),
            sa.Column("return_tracking_number", sa.String(length=128), nullable=False, server_default=sa.text("''"), comment="退货物流单号"),
            sa.Column("return_provider_name", sa.String(length=128), nullable=False, server_default=sa.text("''"), comment="退货物流承运商"),
            sa.Column("return_method", sa.String(length=64), nullable=False, server_default=sa.text("''"), comment="退货寄回方式"),
            sa.Column("is_quick_refund", sa.Boolean(), nullable=False, server_default=sa.text("0"), comment="是否极速退款"),
            sa.Column("line_items_json", sa.JSON(), nullable=True, comment="售后明细商品列表 JSON"),
            sa.Column("raw_payload", sa.JSON(), nullable=True, comment="TikTok 原始返回数据 JSON"),
            sa.Column("platform_created_at", sa.DateTime(), nullable=True, comment="平台创建时间（UTC）"),
            sa.Column("platform_updated_at", sa.DateTime(), nullable=True, comment="平台更新时间（UTC）"),
            sa.Column("synced_at", sa.DateTime(), nullable=True, comment="最近同步时间（UTC）"),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP"), comment="创建时间（UTC）"),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"), comment="更新时间（UTC）"),
            sa.PrimaryKeyConstraint("id", name="pk_tiktok_return_orders"),
            sa.UniqueConstraint(
                "tenant_id",
                "store_id",
                "record_kind",
                "external_return_id",
                name="uq_tiktok_returns_tenant_store_kind_ext",
            ),
            comment="TikTok 退款退货记录表",
        )
        op.create_index("ix_tiktok_returns_tenant_order_no", "tiktok_return_orders", ["tenant_id", "external_order_no"], unique=False)
        op.create_index("ix_tiktok_returns_tenant_status", "tiktok_return_orders", ["tenant_id", "return_status"], unique=False)

    if not _has_table("after_sales_tickets"):
        op.create_table(
            "after_sales_tickets",
            sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False, comment="主键ID"),
            sa.Column("tenant_id", sa.BigInteger(), nullable=False, comment="租户ID"),
            sa.Column("ticket_no", sa.String(length=40), nullable=False, comment="售后工单号"),
            sa.Column("order_id", sa.BigInteger(), nullable=False, comment="关联订单ID"),
            sa.Column("store_id", sa.BigInteger(), nullable=False, comment="店铺ID"),
            sa.Column("external_order_no", sa.String(length=64), nullable=False, server_default=sa.text("''"), comment="平台订单号"),
            sa.Column("channel", sa.String(length=32), nullable=False, server_default=sa.text("''"), comment="销售渠道"),
            sa.Column("include_refund", sa.Boolean(), nullable=False, server_default=sa.text("0"), comment="是否包含退款"),
            sa.Column("include_reship", sa.Boolean(), nullable=False, server_default=sa.text("0"), comment="是否包含补发"),
            sa.Column("include_return", sa.Boolean(), nullable=False, server_default=sa.text("0"), comment="是否包含退货"),
            sa.Column("status", sa.String(length=32), nullable=False, server_default=sa.text("'pending_approval'"), comment="审批状态：pending_approval=等待审批，approved=审批通过，returned_for_revision=退回修改，deleted=已删除"),
            sa.Column("currency", sa.String(length=8), nullable=False, server_default=sa.text("''"), comment="订单币种"),
            sa.Column("order_paid_amount", sa.Numeric(18, 4), nullable=False, server_default=sa.text("0.0000"), comment="原订单实付金额快照"),
            sa.Column("refund_amount", sa.Numeric(18, 4), nullable=False, server_default=sa.text("0.0000"), comment="申请退款金额"),
            sa.Column("refund_reason", sa.String(length=255), nullable=False, server_default=sa.text("''"), comment="退款原因"),
            sa.Column("reship_follow_order", sa.Boolean(), nullable=False, server_default=sa.text("1"), comment="补发是否沿用原订单邮寄方式与仓库"),
            sa.Column("reship_stock_place_id", sa.BigInteger(), nullable=True, comment="补发发货仓库ID"),
            sa.Column("reship_stock_place_name", sa.String(length=100), nullable=False, server_default=sa.text("''"), comment="补发发货仓库名称快照"),
            sa.Column("reship_shipping_method", sa.String(length=128), nullable=False, server_default=sa.text("''"), comment="补发邮寄方式"),
            sa.Column("reship_recipient_name", sa.String(length=128), nullable=False, server_default=sa.text("''"), comment="补发收件人"),
            sa.Column("reship_recipient_phone", sa.String(length=64), nullable=False, server_default=sa.text("''"), comment="补发联系电话"),
            sa.Column("reship_address", sa.String(length=512), nullable=False, server_default=sa.text("''"), comment="补发收货地址"),
            sa.Column("return_stock_place_id", sa.BigInteger(), nullable=True, comment="退货入库仓库ID"),
            sa.Column("return_stock_place_name", sa.String(length=100), nullable=False, server_default=sa.text("''"), comment="退货入库仓库名称快照"),
            sa.Column("return_tracking_number", sa.String(length=128), nullable=False, server_default=sa.text("''"), comment="退货物流单号"),
            sa.Column("remark", sa.String(length=1000), nullable=False, server_default=sa.text("''"), comment="售后备注说明"),
            sa.Column("submitted_by", sa.BigInteger(), nullable=False, comment="提交人用户ID"),
            sa.Column("submitted_by_name", sa.String(length=100), nullable=False, server_default=sa.text("''"), comment="提交人显示名称"),
            sa.Column("submitted_at", sa.DateTime(), nullable=False, comment="提交审批时间（UTC）"),
            sa.Column("reviewed_by", sa.BigInteger(), nullable=True, comment="审批人用户ID"),
            sa.Column("reviewed_by_name", sa.String(length=100), nullable=False, server_default=sa.text("''"), comment="审批人显示名称"),
            sa.Column("reviewed_at", sa.DateTime(), nullable=True, comment="审批时间（UTC）"),
            sa.Column("review_note", sa.String(length=500), nullable=False, server_default=sa.text("''"), comment="审批通过或退回意见"),
            sa.Column("deleted_by", sa.BigInteger(), nullable=True, comment="删除人用户ID"),
            sa.Column("deleted_at", sa.DateTime(), nullable=True, comment="删除时间（UTC）"),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP"), comment="创建时间（UTC）"),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"), comment="更新时间（UTC）"),
            sa.PrimaryKeyConstraint("id", name="pk_after_sales_tickets"),
            sa.UniqueConstraint("tenant_id", "ticket_no", name="uq_after_sales_tickets_tenant_no"),
            comment="订单售后处理工单表",
        )
        op.create_index("ix_after_sales_tickets_tenant_order", "after_sales_tickets", ["tenant_id", "order_id", "status"], unique=False)
        op.create_index("ix_after_sales_tickets_tenant_status_created", "after_sales_tickets", ["tenant_id", "status", "created_at"], unique=False)

    if not _has_table("after_sales_ticket_items"):
        op.create_table(
            "after_sales_ticket_items",
            sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False, comment="主键ID"),
            sa.Column("tenant_id", sa.BigInteger(), nullable=False, comment="租户ID"),
            sa.Column("ticket_id", sa.BigInteger(), nullable=False, comment="售后工单ID"),
            sa.Column("item_role", sa.String(length=16), nullable=False, comment="明细用途：reship=补发商品，return=退货商品"),
            sa.Column("source_type", sa.String(length=24), nullable=False, server_default=sa.text("'order_item'"), comment="来源类型：order_item=原订单明细，catalog_sku=系统商品库SKU"),
            sa.Column("order_item_id", sa.BigInteger(), nullable=True, comment="原订单明细ID（来源于本订单时）"),
            sa.Column("product_id", sa.BigInteger(), nullable=True, comment="系统商品 SPU ID"),
            sa.Column("sku_id", sa.BigInteger(), nullable=True, comment="系统商品 SKU ID"),
            sa.Column("sku_code", sa.String(length=128), nullable=False, server_default=sa.text("''"), comment="SKU 编码"),
            sa.Column("item_name", sa.String(length=255), nullable=False, server_default=sa.text("''"), comment="商品名称快照"),
            sa.Column("sku_name", sa.String(length=255), nullable=False, server_default=sa.text("''"), comment="商品规格名称"),
            sa.Column("image_url", sa.String(length=512), nullable=False, server_default=sa.text("''"), comment="商品图片链接"),
            sa.Column("quantity", sa.Integer(), nullable=False, comment="售后数量"),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP"), comment="创建时间（UTC）"),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"), comment="更新时间（UTC）"),
            sa.PrimaryKeyConstraint("id", name="pk_after_sales_ticket_items"),
            comment="售后处理商品明细表",
        )
        op.create_index("ix_after_sales_items_tenant_ticket", "after_sales_ticket_items", ["tenant_id", "ticket_id", "item_role"], unique=False)

    if not context.is_offline_mode():
        bind = op.get_bind()
        if inspect(bind).has_table("roles") and inspect(bind).has_table("role_permissions"):
            role_grants = (
                ("after_sales.read", ("owner", "admin", "order_operator", "readonly")),
                ("after_sales.create", ("owner", "admin", "order_operator")),
                ("after_sales.approve", ("owner", "admin")),
                ("after_sales.tiktok.manage", ("owner", "admin", "order_operator")),
            )
            for perm, role_codes in role_grants:
                for role_code in role_codes:
                    bind.execute(
                        sa.text(
                            """
                            INSERT INTO role_permissions (tenant_id, role_id, permission_code)
                            SELECT r.tenant_id, r.id, :perm
                            FROM roles AS r
                            LEFT JOIN role_permissions AS rp
                              ON rp.tenant_id = r.tenant_id
                             AND rp.role_id = r.id
                             AND rp.permission_code = :perm
                            WHERE r.code = :role_code AND rp.id IS NULL
                            """
                        ),
                        {"perm": perm, "role_code": role_code},
                    )
            if inspect(bind).has_table("tenant_settings"):
                bind.execute(
                    sa.text("UPDATE tenant_settings SET permission_version = permission_version + 1")
                )


def downgrade() -> None:
    if _has_table("after_sales_ticket_items"):
        op.drop_table("after_sales_ticket_items")
    if _has_table("after_sales_tickets"):
        op.drop_table("after_sales_tickets")
    if _has_table("tiktok_return_orders"):
        op.drop_table("tiktok_return_orders")
