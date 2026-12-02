"""搜索 LIKE 安全转义、前缀模式切换与商品/订单检索回归。"""

from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.base import TenantBase
from app.modules.catalog import repository as catalog_repo
from app.modules.catalog.models_tenant import Product, ProductSku
from app.modules.sales import repository as sales_repo
from app.modules.sales.models_tenant import Order
from app.shared.search import build_like_pattern, escape_like
from tests.unit.test_identity import _sqlite_metadata


def test_escape_like_and_pattern_builders() -> None:
    assert escape_like(r"A_100%\ok") == r"A\_100\%\\ok"
    assert build_like_pattern("  SKU_01% ", prefix_only=False) == r"%SKU\_01\%%"
    assert build_like_pattern("  SKU_01% ", prefix_only=True) == r"SKU\_01\%%"


def test_catalog_and_sales_search_escape_wildcards_and_support_prefix_mode(monkeypatch) -> None:
    engine = create_engine("sqlite:///:memory:")
    _sqlite_metadata(
        TenantBase.metadata,
        ("products", "product_skus", "product_images", "sku_identifiers", "orders"),
    ).create_all(engine)

    with Session(engine, expire_on_commit=False) as db:
        p1 = Product(tenant_id=1, code="SPU_100%A", name="真实百分比商品", status="active")
        p2 = Product(tenant_id=1, code="SPU-OTHER", name="普通商品", status="active")
        p3 = Product(tenant_id=1, code="PRE-MATCH-01", name="前后缀对比", status="active")
        p4 = Product(tenant_id=1, code="X-PRE-MATCH-01", name="中缀商品", status="active")
        db.add_all([p1, p2, p3, p4])
        db.flush()
        db.add(ProductSku(tenant_id=1, product_id=p2.id, sku_code="SKU-X1", name="SKU1"))
        db.add_all(
            [
                Order(
                    tenant_id=1,
                    store_id=1,
                    channel="tiktok",
                    external_order_no="TT_50%_01",
                    buyer_name="Alice",
                    status="paid",
                ),
                Order(
                    tenant_id=1,
                    store_id=1,
                    channel="tiktok",
                    external_order_no="X-TT-999",
                    buyer_name="Bob",
                    status="paid",
                ),
            ]
        )
        db.commit()

        # 未开启前缀模式：通配符 100% 被转义，不误匹配 SPU-OTHER
        monkeypatch.setattr(settings, "search_code_prefix_only", False)
        items, total = catalog_repo.list_products(db, tenant_id=1, page=1, page_size=20, q="100%")
        assert total == 1 and [item.code for item in items] == ["SPU_100%A"]

        orders, o_total = sales_repo.list_orders(db, 1, q="50%")
        assert o_total == 1 and [o.external_order_no for o in orders] == ["TT_50%_01"]

        # 开启编码前缀模式：PRE-MATCH 仅命中前缀 PRE-MATCH-01，不命中 X-PRE-MATCH-01
        monkeypatch.setattr(settings, "search_code_prefix_only", True)
        pref_items, pref_total = catalog_repo.list_products(
            db, tenant_id=1, page=1, page_size=20, q="PRE-MATCH"
        )
        assert pref_total == 1 and [item.code for item in pref_items] == ["PRE-MATCH-01"]

        pref_orders, pref_o_total = sales_repo.list_orders(db, 1, q="TT_")
        assert pref_o_total == 1 and [o.external_order_no for o in pref_orders] == ["TT_50%_01"]

    engine.dispose()
