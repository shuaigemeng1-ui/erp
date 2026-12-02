"""大批量异步导入导出（202 task_id + 进度轮询 + 下载 + CSV 安全 + 成本列隔离）回归测试。"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.access import EffectivePermissions, ScopeGrant
from app.core.config import settings
from app.core.permissions import Permission
from app.core.rate_limit import reset_local_rate_limits
from app.db.base import CenterBase, TenantBase
from app.main import create_app
from app.modules.catalog.models_tenant import Product, ProductSku
from app.modules.identity.models_center import Tenant, TenantMembership, User
from app.modules.inventory.models_tenant import InventoryBalance, StockPlace
from app.modules.tasks import bulk_service
from app.modules.tasks.models_tenant import OutboxEvent, SyncRun
from tests.unit.test_identity import _build_sqlite_sessions, _sqlite_metadata


def _seed_tenant_member(cf, tf, *, permissions: frozenset[str]):
    import app.modules.catalog.models_tenant  # noqa: F401
    import app.modules.inventory.models_tenant  # noqa: F401
    import app.modules.storage.models_center  # noqa: F401
    import app.modules.storage.models_tenant  # noqa: F401
    import app.modules.tasks.models_tenant  # noqa: F401

    ce = cf.kw["bind"]
    te = tf.kw["bind"]
    _sqlite_metadata(
        CenterBase.metadata,
        ("storage_profiles", "platform_system_settings"),
    ).create_all(ce)
    _sqlite_metadata(
        TenantBase.metadata,
        (
            "products",
            "product_skus",
            "sku_identifiers",
            "stock_places",
            "inventory_balances",
            "stock_movements",
            "files",
            "sync_runs",
            "outbox_events",
        ),
    ).create_all(te)
    with cf() as center:
        user = User(email="bulk@example.com", password_hash="x", display_name="BulkUser", status="active")
        tenant = Tenant(code="bulk", name="Bulk", status="active", plan_id=1)
        center.add_all([user, tenant])
        center.flush()
        member = TenantMembership(tenant_id=tenant.id, user_id=user.id, status="active", member_no=1)
        center.add(member)
        center.commit()
        user_id, tenant_id, member_id = int(user.id), int(tenant.id), int(member.id)

    with tf() as db:
        place = StockPlace(tenant_id=tenant_id, code="DEFAULT", name="默认仓", is_default=True, status="active")
        prod = Product(
            tenant_id=tenant_id,
            code="=DANGER-01",
            name="测试商品",
            base_price=Decimal("19.90"),
            cost_amount=Decimal("8.50"),
            status="active",
        )
        db.add_all([place, prod])
        db.flush()
        sku = ProductSku(
            tenant_id=tenant_id,
            product_id=int(prod.id),
            sku_code="SKU-BULK-1",
            name="规格1",
            price=Decimal("19.90"),
            cost_amount=Decimal("8.50"),
            status="active",
        )
        db.add(sku)
        db.flush()
        db.add(
            InventoryBalance(
                tenant_id=tenant_id,
                sku_id=int(sku.id),
                stock_place_id=int(place.id),
                available_quantity=10,
                reserved_quantity=0,
                version=1,
            )
        )
        db.commit()

    effective = EffectivePermissions(
        grants=(ScopeGrant(role_binding_id=1, role_id=1, scope_type="all", permissions=permissions),),
        role_ids=frozenset({1}),
    )
    return user_id, tenant_id, member_id, effective


def test_bulk_export_and_download_respects_cost_permission_and_csv_escape(tmp_path: Path, monkeypatch) -> None:
    reset_local_rate_limits()
    cf, tf, ce, te = _build_sqlite_sessions()
    # 无 catalog.cost.read 权限，但有 catalog.product.read + task.read
    perms = frozenset({Permission.CATALOG_PRODUCT_READ.value, Permission.TASK_READ.value})
    user_id, tenant_id, member_id, effective = _seed_tenant_member(cf, tf, permissions=perms)

    monkeypatch.setattr(settings, "catalog_media_dir", str(tmp_path))
    monkeypatch.setattr(bulk_service, "_load_effective", lambda *_a, **_kw: effective)

    with tf() as db, cf() as center:
        run_id = bulk_service.request_bulk_export(
            db, tenant_id=tenant_id, resource="products", fmt="csv", actor_id=user_id
        )
        db.commit()
        outbox = db.query(OutboxEvent).filter(OutboxEvent.aggregate_id == run_id).one()
        assert outbox.event_type == bulk_service.EVENT_BULK_EXPORT_REQUESTED

        res = bulk_service.execute_bulk_export(
            db, center, tenant_id=tenant_id, sync_run_id=run_id, resource="products", actor_id=user_id
        )
        db.commit()
        assert res["status"] == "succeeded"
        assert int(res["total_processed"]) == 1

        run = db.get(SyncRun, run_id)
        status_result = bulk_service.build_export_task_result(db, run)
        assert status_result is not None
        assert status_result["file_id"] == res["file_id"]
        assert status_result["download_path"].endswith(f"/tasks/{run_id}/download")

        dl = bulk_service.resolve_export_download(db, center, tenant_id=tenant_id, run=run)
        assert dl["mode"] == "file"
        content = Path(dl["path"]).read_text(encoding="utf-8-sig")
        assert "cost_amount" not in content
        assert "'=DANGER-01" in content

    ce.dispose()
    te.dispose()


def test_bulk_import_routes_202_and_partial_status(tmp_path: Path, monkeypatch) -> None:
    reset_local_rate_limits()
    cf, tf, ce, te = _build_sqlite_sessions()
    perms = frozenset(
        {
            Permission.CATALOG_PRODUCT_CREATE.value,
            Permission.CATALOG_PRODUCT_UPDATE.value,
            Permission.INVENTORY_ADJUST.value,
            Permission.TASK_READ.value,
        }
    )
    user_id, tenant_id, member_id, effective = _seed_tenant_member(cf, tf, permissions=perms)
    monkeypatch.setattr(settings, "catalog_media_dir", str(tmp_path))
    monkeypatch.setattr(bulk_service, "_load_effective", lambda *_a, **_kw: effective)

    # 通过 FastAPI TestClient 验证 202 /exports 与 /imports 契约及轮询下载路由注册
    import app.main as main_mod

    monkeypatch.setattr(main_mod, "verify_csrf", lambda *_a, **_kw: None)
    monkeypatch.setattr(main_mod, "verify_request_origin", lambda *_a, **_kw: None)
    app = create_app()
    from app.api import deps
    from app.core.context import TenantContext, TenantDbRoute

    fake_ctx = TenantContext(
        tenant_id=tenant_id,
        tenant_code="bulk",
        tenant_name="Bulk",
        tenant_status="active",
        timezone="UTC",
        member_id=member_id,
        member_status="active",
        user_id=user_id,
        db_route=TenantDbRoute(tenant_id=tenant_id, host="127.0.0.1", port=3306, database="t", username="u", password="p", credentials_version=1),
        permission_version=1,
        permissions=perms,
        scope_grants=effective.grants,
    )

    def _override_ctx():
        return fake_ctx

    def _override_tenant_db():
        with tf() as db:
            yield db

    def _override_center_db():
        with cf() as c:
            yield c

    app.dependency_overrides[deps.tenant_context] = _override_ctx
    app.dependency_overrides[deps.get_tenant_db] = _override_tenant_db
    app.dependency_overrides[deps.get_center_db] = _override_center_db

    with TestClient(app) as client:
        resp = client.post(
            f"/api/v1/tenants/{tenant_id}/imports",
            json={
                "resource": "inventory",
                "rows": [
                    {"sku_code": "SKU-BULK-1", "quantity_change": 5, "note": "入库"},
                    {"sku_code": "UNKNOWN-SKU", "quantity_change": 3},
                ],
            },
        )
        assert resp.status_code == 202, resp.text
        task_id = int(resp.json()["data"]["task_id"])

        with tf() as db, cf() as center:
            run_outbox = db.query(OutboxEvent).filter(OutboxEvent.aggregate_id == task_id).one()
            exec_res = bulk_service.execute_bulk_import(
                db,
                center,
                tenant_id=tenant_id,
                sync_run_id=task_id,
                resource="inventory",
                rows=run_outbox.payload["rows"],
                actor_id=user_id,
            )
            db.commit()
            assert exec_res["status"] == "partial"
            assert exec_res["total_processed"] == 1
            assert exec_res["failed"] == 1

            bal = db.query(InventoryBalance).first()
            assert int(bal.available_quantity) == 15

        status_resp = client.get(f"/api/v1/tenants/{tenant_id}/tasks/{task_id}")
        assert status_resp.status_code == 200
        assert status_resp.json()["data"]["status"] == "partial"

    ce.dispose()
    te.dispose()
