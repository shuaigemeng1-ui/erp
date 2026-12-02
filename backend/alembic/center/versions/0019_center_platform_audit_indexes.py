"""center_0019 平台审计日志复合索引（无外键）。

Revision ID: center_0019
Revises: center_0018
"""

from __future__ import annotations

from alembic import op

revision = "center_0019"
down_revision = "center_0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_platform_audit_logs_tenant_id_id",
        "platform_audit_logs",
        ["tenant_id", "id"],
        unique=False,
    )
    op.create_index(
        "ix_platform_audit_logs_action_id",
        "platform_audit_logs",
        ["action", "id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_platform_audit_logs_action_id", table_name="platform_audit_logs")
    op.drop_index("ix_platform_audit_logs_tenant_id_id", table_name="platform_audit_logs")
