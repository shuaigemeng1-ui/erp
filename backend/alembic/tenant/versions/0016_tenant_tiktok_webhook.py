"""tenant_0016 TikTok Webhook 订阅与订单刷新队列。

Revision ID: tenant_0016
Revises: tenant_0015
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "tenant_0016"
down_revision = "tenant_0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "stores",
        sa.Column(
            "webhook_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("0"),
            comment="是否启用平台 Webhook",
        ),
    )
    op.add_column(
        "stores",
        sa.Column(
            "webhook_last_event_at",
            sa.DateTime(),
            nullable=True,
            comment="最近一次 Webhook 事件时间（UTC）",
        ),
    )
    op.create_table(
        "tiktok_webhook_subscriptions",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False, comment="主键ID"),
        sa.Column("tenant_id", sa.BigInteger(), nullable=False, comment="租户ID"),
        sa.Column("store_id", sa.BigInteger(), nullable=False, comment="店铺ID"),
        sa.Column("event_type", sa.String(length=64), nullable=False, comment="TikTok 事件类型"),
        sa.Column("callback_url", sa.String(length=500), nullable=False, server_default=sa.text("''"), comment="回调地址"),
        sa.Column("status", sa.String(length=16), nullable=False, server_default=sa.text("'enabled'"), comment="订阅状态：enabled/disabled/error"),
        sa.Column("last_checked_at", sa.DateTime(), nullable=True, comment="最近校验时间"),
        sa.Column("last_error", sa.String(length=500), nullable=True, comment="最近错误"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP"), comment="创建时间（UTC）"),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"),
            comment="更新时间（UTC）",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_tiktok_webhook_subscriptions"),
        sa.UniqueConstraint(
            "tenant_id", "store_id", "event_type",
            name="uq_tiktok_webhook_subscriptions_scope",
        ),
        comment="TikTok Webhook 订阅表",
    )
    op.create_index(
        "ix_tiktok_webhook_subscriptions_tenant_store",
        "tiktok_webhook_subscriptions",
        ["tenant_id", "store_id"],
        unique=False,
    )
    op.create_table(
        "tiktok_order_refresh_queue",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False, comment="主键ID"),
        sa.Column("tenant_id", sa.BigInteger(), nullable=False, comment="租户ID"),
        sa.Column("store_id", sa.BigInteger(), nullable=False, comment="店铺ID"),
        sa.Column("external_order_no", sa.String(length=64), nullable=False, comment="TikTok 订单ID"),
        sa.Column("generation", sa.Integer(), nullable=False, server_default=sa.text("1"), comment="事件合并代数"),
        sa.Column("processed_generation", sa.Integer(), nullable=False, server_default=sa.text("0"), comment="已处理代数"),
        sa.Column("status", sa.String(length=16), nullable=False, server_default=sa.text("'pending'"), comment="刷新状态：pending/processing/retry_wait/dead/idle"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0"), comment="尝试次数"),
        sa.Column("next_attempt_at", sa.DateTime(), nullable=True, comment="下次尝试时间"),
        sa.Column("lease_owner", sa.String(length=64), nullable=True, comment="处理者"),
        sa.Column("lease_expires_at", sa.DateTime(), nullable=True, comment="租约过期时间"),
        sa.Column("last_error", sa.String(length=1000), nullable=True, comment="最近错误"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP"), comment="创建时间（UTC）"),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"),
            comment="更新时间（UTC）",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_tiktok_order_refresh_queue"),
        sa.UniqueConstraint(
            "tenant_id", "store_id", "external_order_no",
            name="uq_tiktok_order_refresh_queue_scope",
        ),
        comment="TikTok 订单刷新队列表",
    )
    op.create_index(
        "ix_tiktok_order_refresh_queue_due",
        "tiktok_order_refresh_queue",
        ["tenant_id", "status", "next_attempt_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_tiktok_order_refresh_queue_due", table_name="tiktok_order_refresh_queue")
    op.drop_table("tiktok_order_refresh_queue")
    op.drop_index(
        "ix_tiktok_webhook_subscriptions_tenant_store",
        table_name="tiktok_webhook_subscriptions",
    )
    op.drop_table("tiktok_webhook_subscriptions")
    op.drop_column("stores", "webhook_last_event_at")
    op.drop_column("stores", "webhook_enabled")
