"""tenant_0018 商品与租户审计日志复合索引（无外键）。

Revision ID: tenant_0018
Revises: tenant_0017
"""

from __future__ import annotations

from alembic import op

revision = "tenant_0018"
down_revision = "tenant_0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_products_tenant_status_id",
        "products",
        ["tenant_id", "status", "id"],
        unique=False,
    )
    op.create_index(
        "ix_products_tenant_category_status",
        "products",
        ["tenant_id", "category", "status"],
        unique=False,
    )
    op.create_index(
        "ix_products_tenant_brand_status",
        "products",
        ["tenant_id", "brand", "status"],
        unique=False,
    )
    op.create_index(
        "ix_products_tenant_preferred_supplier",
        "products",
        ["tenant_id", "preferred_supplier_id"],
        unique=False,
    )
    op.create_index(
        "ix_audit_logs_tenant_resource_id",
        "audit_logs",
        ["tenant_id", "resource_type", "resource_id", "id"],
        unique=False,
    )
    op.create_index(
        "ix_audit_logs_tenant_id_id",
        "audit_logs",
        ["tenant_id", "id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_audit_logs_tenant_id_id", table_name="audit_logs")
    op.drop_index("ix_audit_logs_tenant_resource_id", table_name="audit_logs")
    op.drop_index("ix_products_tenant_preferred_supplier", table_name="products")
    op.drop_index("ix_products_tenant_brand_status", table_name="products")
    op.drop_index("ix_products_tenant_category_status", table_name="products")
    op.drop_index("ix_products_tenant_status_id", table_name="products")
