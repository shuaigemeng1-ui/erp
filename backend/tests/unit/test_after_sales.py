"""客服管理与售后处理模块单元测试（工单状态机、退款额度上限、混合补发、退货仓库、TikTok API 签名）。"""

from __future__ import annotations

import json
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.access import EffectivePermissions, ScopeGrant
from app.core.errors import AppError, ErrorCode
from app.core.permissions import ALL_PERMISSIONS
from app.db.base import TenantBase, assert_comments
from app.modules.after_sales import service as after_sales_service
from app.modules.after_sales.models_tenant import (
    AfterSalesTicket,
    AfterSalesTicketItem,
    TikTokReturnOrder,
)
from app.modules.after_sales.schemas import AfterSalesItemInput, AfterSalesTicketUpsertRequest
from app.modules.catalog.models_tenant import Product, ProductSku
from app.modules.channels.models_tenant import Store
from app.modules.channels.tiktok.client import TikTokClient
from app.modules.inventory.models_tenant import StockPlace
from app.modules.sales.models_tenant import Order, OrderItem, PlatformOrderRaw


@pytest.fixture()
def session():
    from sqlalchemy import Integer, MetaData

    import app.db.registry  # noqa: F401 - 加载全部 TenantBase 模型

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    needed_tables = (
        "tiktok_return_orders",
        "after_sales_tickets",
        "after_sales_ticket_items",
        "stores",
        "stock_places",
        "products",
        "product_skus",
        "platform_order_raw",
        "orders",
        "order_items",
        "order_status_history",
        "order_stock_effects",
        "audit_logs",
    )
    copy = MetaData()
    for name in needed_tables:
        TenantBase.metadata.tables[name].to_metadata(copy)
    for table in copy.tables.values():
        table.c.id.type = Integer()

    copy.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)
    with factory() as db:
        yield db
    copy.drop_all(engine)
    engine.dispose()


def _seed_order_and_catalog(db):
    store = Store(
        tenant_id=1,
        name="TKJS250UK",
        store_code="TK01",
        external_store_id="749001",
        channel="tiktok",
        status="connected",
    )
    db.add(store)
    place_default = StockPlace(tenant_id=1, code="MAIN", name="英国主仓", is_default=True, status="active")
    place_return = StockPlace(tenant_id=1, code="RET", name="英国退货质检仓", is_default=False, status="active")
    db.add_all([place_default, place_return])
    prod = Product(tenant_id=1, code="SPU-1", name="圣诞花环", status="active")
    db.add(prod)
    db.flush()
    sku = ProductSku(
        tenant_id=1,
        product_id=prod.id,
        sku_code="WFSD032_5",
        name="红色 40cm",
        price=Decimal("20.00"),
        status="active",
        image_url="https://img.example.com/wreath.jpg",
    )
    gift_sku = ProductSku(
        tenant_id=1,
        product_id=prod.id,
        sku_code="GIFT_CARD_01",
        name="售后补偿礼盒装",
        price=Decimal("0.00"),
        status="active",
    )
    db.add_all([sku, gift_sku])
    db.flush()

    raw = PlatformOrderRaw(
        tenant_id=1,
        channel="tiktok",
        store_id=store.id,
        external_order_no="57700112233",
        payload={
            "shipping_provider": "Royal Mail",
            "buyer_email": "buyer@example.com",
            "recipient_address": {
                "name": "Alice",
                "phone_number": "+441234567",
                "full_address": "10 Downing St, London SW1A 2AA",
            },
        },
    )
    db.add(raw)
    db.flush()

    order = Order(
        tenant_id=1,
        store_id=store.id,
        channel="tiktok",
        external_order_no="57700112233",
        status="paid",
        platform_status="AWAITING_SHIPMENT",
        currency="GBP",
        total_amount=Decimal("25.0000"),
        buyer_name="Alice",
        raw_id=raw.id,
    )
    db.add(order)
    db.flush()

    oi = OrderItem(
        tenant_id=1,
        order_id=order.id,
        external_item_id="173001",
        external_sku_id="WFSD032_5",
        platform_sku_id="99001",
        sku_id=sku.id,
        item_name="圣诞花环",
        quantity=2,
        unit_price=Decimal("12.5000"),
        mapping_status="mapped",
    )
    db.add(oi)
    db.commit()
    return store, place_default, place_return, sku, gift_sku, order, oi


def _full_effective() -> EffectivePermissions:
    return EffectivePermissions(
        grants=(ScopeGrant(role_binding_id=1, role_id=1, permissions=ALL_PERMISSIONS, scope_type="all"),)
    )


def test_after_sales_tables_have_chinese_comments_and_no_fks() -> None:
    from sqlalchemy import MetaData

    sub = MetaData()
    for tbl_name in ("tiktok_return_orders", "after_sales_tickets", "after_sales_ticket_items"):
        TenantBase.metadata.tables[tbl_name].to_metadata(sub)
        assert not TenantBase.metadata.tables[tbl_name].foreign_keys
    assert assert_comments(sub) == []


def test_refund_cap_and_approval_lifecycle(session) -> None:
    store, place_default, place_return, sku, gift_sku, order, oi = _seed_order_and_catalog(session)
    eff = _full_effective()

    # 1. 超过订单实付金额 25.00 应被拒绝
    with pytest.raises(AppError) as exc_over:
        after_sales_service.create_ticket(
            session,
            None,
            tenant_id=1,
            effective=eff,
            actor_id=10,
            order_id=order.id,
            payload=AfterSalesTicketUpsertRequest(
                include_refund=True,
                refund_amount=Decimal("26.00"),
                refund_reason="部分质量问题",
            ),
        )
    assert exc_over.value.code == ErrorCode.VALIDATION_ERROR

    # 2. 退货必须选退货仓库
    with pytest.raises(AppError) as exc_ret:
        after_sales_service.create_ticket(
            session,
            None,
            tenant_id=1,
            effective=eff,
            actor_id=10,
            order_id=order.id,
            payload=AfterSalesTicketUpsertRequest(include_return=True),
        )
    assert exc_ret.value.code == ErrorCode.VALIDATION_ERROR

    # 3. 混合建单：退款 10.00 + 补发(订单产品1个 + 系统SKU 3个，沿用订单处理) + 退货(选择退货仓)
    ticket = after_sales_service.create_ticket(
        session,
        None,
        tenant_id=1,
        effective=eff,
        actor_id=10,
        order_id=order.id,
        payload=AfterSalesTicketUpsertRequest(
            include_refund=True,
            refund_amount=Decimal("10.00"),
            refund_reason="破损补偿",
            include_reship=True,
            reship_follow_order=True,
            reship_items=[
                AfterSalesItemInput(source_type="order_item", order_item_id=oi.id, quantity=1),
                AfterSalesItemInput(source_type="catalog_sku", sku_id=gift_sku.id, quantity=3),
            ],
            include_return=True,
            return_stock_place_id=place_return.id,
            return_tracking_number="RM-RET-001",
            return_items=[AfterSalesItemInput(source_type="order_item", order_item_id=oi.id, quantity=1)],
            remark="VIP 买家加急处理",
        ),
    )
    assert ticket["status"] == "pending_approval"
    assert Decimal(str(ticket["refund_amount"])) == Decimal("10.00")
    assert ticket["reship_shipping_method"] == "Royal Mail"
    assert ticket["reship_stock_place_name"] == "英国主仓"
    assert ticket["return_stock_place_name"] == "英国退货质检仓"
    assert len(ticket["reship_items"]) == 2
    assert len(ticket["return_items"]) == 1

    # 剩余可退额度应为 15.00
    ctx = after_sales_service.get_order_after_sales_context(
        session, tenant_id=1, effective=eff, order_id=order.id
    )
    assert Decimal(str(ctx["remaining_refundable_amount"])) == Decimal("15.00")

    # 再开第二单退款 16.00 应超剩余额度被拒
    with pytest.raises(AppError):
        after_sales_service.create_ticket(
            session,
            None,
            tenant_id=1,
            effective=eff,
            actor_id=10,
            order_id=order.id,
            payload=AfterSalesTicketUpsertRequest(
                include_refund=True,
                refund_amount=Decimal("16.00"),
            ),
        )

    # 4. 退回修改 -> 重新提交 -> 审批通过 -> 删除释放额度
    returned = after_sales_service.return_ticket_for_revision(
        session,
        None,
        tenant_id=1,
        effective=eff,
        actor_id=20,
        ticket_id=int(ticket["id"]),
        review_note="请补充退款原因并改成自定义补发仓库",
    )
    assert returned["status"] == "returned_for_revision"
    assert "自定义补发" in returned["review_note"]

    resubmitted = after_sales_service.update_and_resubmit_ticket(
        session,
        None,
        tenant_id=1,
        effective=eff,
        actor_id=10,
        ticket_id=int(ticket["id"]),
        payload=AfterSalesTicketUpsertRequest(
            include_refund=True,
            refund_amount=Decimal("12.00"),
            refund_reason="外包装破损",
            include_reship=True,
            reship_follow_order=False,
            reship_stock_place_id=place_return.id,
            reship_shipping_method="DPD Next Day",
            reship_items=[AfterSalesItemInput(source_type="catalog_sku", sku_id=gift_sku.id, quantity=2)],
            remark="已按财务要求调整仓库",
        ),
    )
    assert resubmitted["status"] == "pending_approval"
    assert resubmitted["reship_shipping_method"] == "DPD Next Day"

    approved = after_sales_service.approve_ticket(
        session,
        None,
        tenant_id=1,
        effective=eff,
        actor_id=20,
        ticket_id=int(ticket["id"]),
        review_note="同意打款与补发",
    )
    assert approved["status"] == "approved"

    after_sales_service.delete_ticket(
        session,
        tenant_id=1,
        effective=eff,
        actor_id=20,
        ticket_id=int(ticket["id"]),
    )
    ctx_after = after_sales_service.get_order_after_sales_context(
        session, tenant_id=1, effective=eff, order_id=order.id
    )
    assert Decimal(str(ctx_after["remaining_refundable_amount"])) == Decimal("25.00")


def test_tiktok_client_return_refund_endpoints_and_signing() -> None:
    captured: list[tuple[str, str, dict, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append((request.method, request.url.path, dict(request.url.params), request.content.decode("utf-8")))
        return httpx.Response(200, json={"code": 0, "message": "Success", "data": {"ok": True}})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = TikTokClient(
        app_key="k1",
        app_secret="s1",
        access_token="tok",
        shop_cipher="cipher1",
        http_client=http_client,
    )
    client.search_returns(page_size=20)
    client.approve_return("4035285391590792027", decision="APPROVE_RETURN", idempotency_key="idem1")
    client.reject_return(
        "4035285391590792027",
        decision="REJECT_RETURN",
        reject_reason="seller_reject",
        comment="not eligible",
    )
    client.search_cancellations(page_size=10)

    assert captured[0][0] == "POST" and captured[0][1] == "/return_refund/202309/returns/search"
    assert captured[0][2]["shop_cipher"] == "cipher1"
    assert "sign" in captured[0][2]
    assert captured[1][1] == "/return_refund/202309/returns/4035285391590792027/approve"
    assert json.loads(captured[1][3]) == {"decision": "APPROVE_RETURN"}
    assert captured[2][1] == "/return_refund/202309/returns/4035285391590792027/reject"
    assert json.loads(captured[2][3])["reject_reason"] == "seller_reject"
    assert captured[3][1] == "/return_refund/202309/cancellations/search"
