"""tenant_0019 下线已废弃的 tenant_local_users 死表（无外键）。

Revision ID: tenant_0019
Revises: tenant_0018
"""

from __future__ import annotations

from alembic import context, op
from sqlalchemy import inspect

revision = "tenant_0019"
down_revision = "tenant_0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if context.is_offline_mode():
        op.drop_table("tenant_local_users")
        return
    bind = op.get_bind()
    if inspect(bind).has_table("tenant_local_users"):
        op.drop_table("tenant_local_users")


def downgrade() -> None:
    # 废弃表不自动重建；如需回滚请参考 tenant_0014。
    pass
