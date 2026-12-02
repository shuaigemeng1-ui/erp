"""center_0020 跨库一致性补偿操作表（无外键）。

Revision ID: center_0020
Revises: center_0019
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "center_0020"
down_revision = "center_0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cross_db_operations",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True, nullable=False, comment="主键ID"),
        sa.Column("op_type", sa.String(64), nullable=False, comment="操作类型（如 accept_invitation/transfer_owner）"),
        sa.Column("tenant_id", sa.BigInteger(), nullable=False, comment="租户ID（逻辑关联）"),
        sa.Column("resource_key", sa.String(128), nullable=False, server_default="", comment="幂等资源标识"),
        sa.Column("status", sa.String(24), nullable=False, server_default="pending", comment="补偿状态：pending/processing/completed/failed"),
        sa.Column("payload_json", sa.JSON(), nullable=False, comment="补偿所需的非敏感业务载荷"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0"), comment="已重试次数"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default=sa.text("20"), comment="最大重试次数"),
        sa.Column("next_retry_at", sa.DateTime(), nullable=True, comment="下次可重试时间UTC"),
        sa.Column("completed_at", sa.DateTime(), nullable=True, comment="完成时间UTC"),
        sa.Column("last_error", sa.String(500), nullable=False, server_default="", comment="最近一次失败原因"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP"), comment="创建时间UTC"),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP"), comment="更新时间UTC"),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        comment="跨库一致性补偿操作表",
    )
    op.create_index("ix_cross_db_ops_status_retry", "cross_db_operations", ["status", "next_retry_at"])
    op.create_index("ix_cross_db_ops_tenant_status", "cross_db_operations", ["tenant_id", "status"])
    op.create_index("ix_cross_db_ops_type_key", "cross_db_operations", ["op_type", "resource_key"])


def downgrade() -> None:
    op.drop_table("cross_db_operations")
