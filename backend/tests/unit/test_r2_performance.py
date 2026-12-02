"""R2 性能重构、批量清理、方言下推、分页计数与无外键索引单元测试（SQLite 内存库）。"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import event
from sqlalchemy.dialects import mysql

from app.core.access import EffectivePermissions, ScopeGrant
from app.core.permissions import ALL_PERMISSIONS
from app.db.registry import center_metadata, tenant_metadata
from app.modules.access.models_tenant import RoleBindingScope
from app.modules.audit.models_tenant import AuditLog
from app.modules.catalog import repository as catalog_repo
from app.modules.catalog import resources as catalog_resources
from app.modules.catalog.models_tenant import CatalogOption, Product, ProductImage
from app.modules.identity import repository as identity_repo
from app.modules.identity import service as identity_service
from app.modules.identity.models_center import (
    ProvisioningJob,
    Tenant,
    TenantDatabase,
    TenantInvitation,
    TenantMembership,
    User,
)
from app.modules.identity.models_tenant import MemberRole, Role, RolePermission
from app.modules.ops.models_center import TenantInstance
from app.modules.platform.models_center import PlatformAuditLog
from tests.unit.test_identity import _build_sqlite_sessions, _sqlite_metadata


def _count_queries(engine, fn):
    statements: list[str] = []

    def _before_execute(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", _before_execute)
    try:
        result = fn()
    finally:
        event.remove(engine, "before_cursor_execute", _before_execute)
    return result, statements


def test_list_members_batches_queries_without_n_plus_one() -> None:
    center_factory, tenant_factory, center_engine, tenant_engine = _build_sqlite_sessions()
    center = center_factory()
    db = tenant_factory()
    try:
        center.add(
            Tenant(
                id=1,
                code="t1",
                name="租户1",
                status="active",
                timezone="Asia/Shanghai",
                next_member_no=10,
            )
        )
        roles = identity_service.seed_predefined_roles(db, 1)
        role_codes = ["owner", "admin", "catalog_operator", "order_operator", "readonly"]
        for idx in range(1, 6):
            center.add(
                User(
                    id=100 + idx,
                    email=f"user{idx}@example.com",
                    password_hash="h",
                    display_name=f"User {idx}",
                    status="active",
                    locale="zh-CN",
                )
            )
            center.add(
                TenantMembership(
                    id=200 + idx,
                    tenant_id=1,
                    user_id=100 + idx,
                    member_no=idx,
                    status="active",
                    is_owner=(idx == 1),
                )
            )
            role = roles[role_codes[idx - 1]]
            mr = MemberRole(id=300 + idx, tenant_id=1, member_id=200 + idx, role_id=int(role.id))
            db.add(mr)
            db.flush()
            db.add(
                RoleBindingScope(
                    tenant_id=1,
                    member_role_id=int(mr.id),
                    scope_type="stores",
                    scope_id=idx,
                )
            )
        center.commit()
        db.commit()

        result, tenant_sql = _count_queries(
            tenant_engine,
            lambda: identity_service.list_members(center, db, tenant_id=1, page=1, page_size=20),
        )
        assert result["total"] == 5
        assert len(result["items"]) == 5
        # 5 个成员只需固定 4 次租户库查询（member_roles / scopes / roles / role_permissions），不是 4*5=20 次
        assert len(tenant_sql) == 4
        for item in result["items"]:
            expected = identity_service.member_bindings_payload(db, 1, int(item["id"]))
            assert item["roles"] == expected["roles"]
            assert item["bindings"] == expected["bindings"]

        empty_result, empty_tenant_sql = _count_queries(
            tenant_engine,
            lambda: identity_service.list_members(center, db, tenant_id=1, page=2, page_size=20),
        )
        assert empty_result["items"] == []
        assert empty_result["total"] == 5
        assert empty_tenant_sql == []
    finally:
        center.close()
        db.close()
        center_engine.dispose()
        tenant_engine.dispose()


def test_tenant_list_payloads_batches_databases_and_jobs() -> None:
    center_factory, tenant_factory, center_engine, tenant_engine = _build_sqlite_sessions()
    center = center_factory()
    db = tenant_factory()
    try:
        tenants: list[Tenant] = []
        for idx in range(1, 6):
            tenant = Tenant(
                id=idx,
                code=f"t{idx}",
                name=f"租户{idx}",
                status="active",
                timezone="Asia/Shanghai",
                next_member_no=1,
            )
            center.add(tenant)
            tenants.append(tenant)
            center.add(
                TenantDatabase(
                    id=idx,
                    tenant_id=idx,
                    host="127.0.0.1",
                    port=3306,
                    database_name=f"vs_t{idx}",
                    username="u",
                    password_cipher="enc",
                    credentials_version=1,
                    schema_version="tenant_0018",
                    status="ready",
                )
            )
            center.add(
                ProvisioningJob(
                    tenant_id=idx,
                    step="register",
                    status="succeeded" if idx % 2 else "failed",
                    attempts=1,
                    error_message="" if idx % 2 else f"err-{idx}",
                )
            )
        center.commit()

        assert identity_service.tenant_list_payloads(center, []) == []

        batched, queries = _count_queries(
            center_engine,
            lambda: identity_service.tenant_list_payloads(center, tenants),
        )
        # 仅 2 次批量 IN 查询，而非 2*5=10 次
        assert len(queries) == 2
        single = [identity_service.tenant_list_payload(center, t) for t in tenants]
        assert batched == single
    finally:
        center.close()
        db.close()
        center_engine.dispose()
        tenant_engine.dispose()


def test_list_user_tenants_does_not_open_tenant_db_pools(monkeypatch: pytest.MonkeyPatch) -> None:
    center_factory, tenant_factory, center_engine, tenant_engine = _build_sqlite_sessions()
    center = center_factory()
    db = tenant_factory()
    try:
        center.add(
            User(
                id=10,
                email="u@example.com",
                password_hash="h",
                display_name="User",
                status="active",
                locale="zh-CN",
            )
        )
        center.add(
            Tenant(
                id=1,
                code="t1",
                name="租户1",
                status="active",
                timezone="Asia/Shanghai",
                next_member_no=2,
            )
        )
        center.add(
            TenantMembership(
                id=100,
                tenant_id=1,
                user_id=10,
                member_no=1,
                status="active",
                is_owner=True,
            )
        )
        center.commit()

        monkeypatch.setattr(
            identity_service,
            "load_tenant_db_route",
            lambda *args, **kwargs: pytest.fail("list_user_tenants 不应打开租户库路由"),
        )
        monkeypatch.setattr(
            identity_service,
            "tenant_session",
            lambda *args, **kwargs: pytest.fail("list_user_tenants 不应打开租户库会话"),
        )
        items = identity_service.list_user_tenants(center, 10)
        assert items == [
            {
                "id": "1",
                "code": "t1",
                "name": "租户1",
                "status": "active",
                "timezone": "Asia/Shanghai",
                "member_status": "active",
                "member_no": "1",
                "is_owner": True,
                "roles": [],
            }
        ]
    finally:
        center.close()
        db.close()
        center_engine.dispose()
        tenant_engine.dispose()


def test_option_is_referenced_sqlite_exact_match_and_mysql_json_contains(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from app.db.base import TenantBase

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    _sqlite_metadata(TenantBase.metadata, ("products", "catalog_options")).create_all(engine)
    db = Session(engine, expire_on_commit=False)
    try:
        db.add_all(
            [
                Product(tenant_id=1, code="P1", name="P1", brand="B1", category="C1", packaging_name="Box", feature_tags=None),
                Product(tenant_id=1, code="P2", name="P2", feature_tags=["热卖", "新品"]),
                Product(tenant_id=2, code="P3", name="P3", feature_tags=["他租户标签"]),
            ]
        )
        db.commit()

        assert catalog_resources._option_is_referenced(db, 1, SimpleNamespace(kind="tag", name="新品")) is True
        assert catalog_resources._option_is_referenced(db, 1, SimpleNamespace(kind="tag", name="新")) is False
        assert catalog_resources._option_is_referenced(db, 1, SimpleNamespace(kind="tag", name="他租户标签")) is False
        assert catalog_resources._option_is_referenced(db, 1, SimpleNamespace(kind="brand", name="B1")) is True
        assert catalog_resources._option_is_referenced(db, 1, SimpleNamespace(kind="category", name="C1")) is True
        assert catalog_resources._option_is_referenced(db, 1, SimpleNamespace(kind="packaging", name="Box")) is True

        # 验证非 SQLite（MySQL）分支构造出 json_contains(..., ...) = 1 + LIMIT 1，而非全表拉取
        captured: list[str] = []
        fake_bind = SimpleNamespace(dialect=SimpleNamespace(name="mysql"))
        monkeypatch.setattr(db, "get_bind", lambda: fake_bind)

        def fake_scalar(stmt):
            captured.append(str(stmt.compile(dialect=mysql.dialect())))
            return 1

        monkeypatch.setattr(db, "scalar", fake_scalar)
        assert catalog_resources._option_is_referenced(db, 1, CatalogOption(tenant_id=1, kind="tag", name="新品")) is True
        assert len(captured) == 1
        compiled = captured[0].lower()
        assert "json_contains" in compiled
        assert "limit" in compiled
    finally:
        db.close()
        engine.dispose()


def test_bulk_deletes_replace_row_by_row_loops() -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from app.db.base import TenantBase

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    _sqlite_metadata(
        TenantBase.metadata,
        ("products", "product_images", "roles", "role_permissions", "member_roles", "role_binding_scopes", "tenant_settings", "audit_logs"),
    ).create_all(engine)
    db = Session(engine, expire_on_commit=False)
    try:
        # 1) delete_images 只删主图（sku_id IS NULL），单条 DELETE
        db.add_all(
            [
                ProductImage(tenant_id=1, product_id=10, sku_id=None, url="https://a/1.png", sort_order=0),
                ProductImage(tenant_id=1, product_id=10, sku_id=None, url="https://a/2.png", sort_order=1),
                ProductImage(tenant_id=1, product_id=10, sku_id=99, url="https://a/sku.png", sort_order=0),
            ]
        )
        db.commit()
        _, img_sql = _count_queries(engine, lambda: (catalog_repo.delete_images(db, 1, 10), db.commit()))
        deletes = [s for s in img_sql if s.lstrip().upper().startswith("DELETE")]
        assert len(deletes) == 1
        remaining = catalog_repo.list_images(db, 1, 10)
        assert len(remaining) == 1 and remaining[0].sku_id == 99

        # 2) _delete_bindings 批量删 RoleBindingScope 与 MemberRole
        db.add_all(
            [
                MemberRole(id=1, tenant_id=1, member_id=10, role_id=1),
                MemberRole(id=2, tenant_id=1, member_id=10, role_id=2),
                RoleBindingScope(tenant_id=1, member_role_id=1, scope_type="stores", scope_id=1),
                RoleBindingScope(tenant_id=1, member_role_id=1, scope_type="stores", scope_id=2),
                RoleBindingScope(tenant_id=1, member_role_id=2, scope_type="all", scope_id=0),
            ]
        )
        db.commit()
        _, bind_sql = _count_queries(
            engine, lambda: (identity_service._delete_bindings(db, tenant_id=1, member_role_ids=[1, 2]), db.commit())
        )
        bind_deletes = [s for s in bind_sql if s.lstrip().upper().startswith("DELETE")]
        assert len(bind_deletes) == 2
        assert db.query(RoleBindingScope).count() == 0
        assert db.query(MemberRole).count() == 0

        # 3) update_role & delete_role 批量删 RolePermission
        role = Role(id=50, tenant_id=1, code="custom", name="自定义", is_system=False, status="active")
        db.add(role)
        db.add_all(
            [
                RolePermission(tenant_id=1, role_id=50, permission_code="catalog.product.read"),
                RolePermission(tenant_id=1, role_id=50, permission_code="order.read"),
                RolePermission(tenant_id=1, role_id=50, permission_code="inventory.read"),
            ]
        )
        db.commit()
        actor_eff = EffectivePermissions(
            grants=(ScopeGrant(role_binding_id=1, role_id=1, scope_type="all", permissions=ALL_PERMISSIONS),)
        )
        _, upd_sql = _count_queries(
            engine,
            lambda: identity_service.update_role(
                db,
                tenant_id=1,
                role_id=50,
                permissions=["catalog.product.read"],
                actor_id=1,
                actor_effective=actor_eff,
            ),
        )
        upd_deletes = [s for s in upd_sql if s.lstrip().upper().startswith("DELETE")]
        assert len(upd_deletes) == 1
        assert identity_repo.role_permission_map(db, 1, [50]) == {50: ["catalog.product.read"]}

        _, del_sql = _count_queries(
            engine,
            lambda: identity_service.delete_role(db, tenant_id=1, role_id=50, actor_id=1),
        )
        del_deletes = [s for s in del_sql if s.lstrip().upper().startswith("DELETE")]
        # 1 条批量删 RolePermission + 1 条删 Role 本身
        assert len(del_deletes) == 2
        assert identity_repo.get_role(db, 1, 50) is None
    finally:
        db.close()
        engine.dispose()


def test_list_invitations_with_total_returns_real_total() -> None:
    center_factory, tenant_factory, center_engine, tenant_engine = _build_sqlite_sessions()
    center = center_factory()
    db = tenant_factory()
    try:
        now = datetime.utcnow()
        for idx in range(1, 6):
            center.add(
                TenantInvitation(
                    tenant_id=1,
                    email=f"inv{idx}@example.com",
                    token_hash=f"{idx:064d}",
                    role_ids=[],
                    status="pending",
                    expires_at=now + timedelta(days=1),
                    invited_by=10,
                )
            )
        center.add(
            TenantInvitation(
                tenant_id=2,
                email="other@example.com",
                token_hash="f" * 64,
                role_ids=[],
                status="pending",
                expires_at=now + timedelta(days=1),
                invited_by=10,
            )
        )
        center.commit()

        page1, total1 = identity_repo.list_invitations_with_total(center, 1, offset=0, limit=2)
        assert total1 == 5
        assert len(page1) == 2
        assert [row.email for row in page1] == ["inv5@example.com", "inv4@example.com"]

        page3, total3 = identity_repo.list_invitations_with_total(center, 1, offset=4, limit=2)
        assert total3 == 5
        assert len(page3) == 1
        assert page3[0].email == "inv1@example.com"

        empty_rows, empty_total = identity_repo.list_invitations_with_total(center, 999, offset=0, limit=20)
        assert empty_rows == []
        assert empty_total == 0
    finally:
        center.close()
        db.close()
        center_engine.dispose()
        tenant_engine.dispose()


def test_new_fk_free_model_indexes_present() -> None:
    ti_indexes = {idx.name: [col.name for col in idx.columns] for idx in TenantInstance.__table__.indexes}
    assert ti_indexes["ix_tenant_instances_deployment_mode"] == ["deployment_mode"]
    assert ti_indexes["ix_tenant_instances_migration_status"] == ["migration_status"]

    prod_indexes = {idx.name: [col.name for col in idx.columns] for idx in Product.__table__.indexes}
    assert prod_indexes["ix_products_tenant_status_id"] == ["tenant_id", "status", "id"]
    assert prod_indexes["ix_products_tenant_category_status"] == ["tenant_id", "category", "status"]
    assert prod_indexes["ix_products_tenant_brand_status"] == ["tenant_id", "brand", "status"]
    assert prod_indexes["ix_products_tenant_preferred_supplier"] == ["tenant_id", "preferred_supplier_id"]

    audit_indexes = {idx.name: [col.name for col in idx.columns] for idx in AuditLog.__table__.indexes}
    assert audit_indexes["ix_audit_logs_tenant_resource_id"] == ["tenant_id", "resource_type", "resource_id", "id"]
    assert audit_indexes["ix_audit_logs_tenant_id_id"] == ["tenant_id", "id"]

    plat_indexes = {idx.name: [col.name for col in idx.columns] for idx in PlatformAuditLog.__table__.indexes}
    assert plat_indexes["ix_platform_audit_logs_tenant_id_id"] == ["tenant_id", "id"]
    assert plat_indexes["ix_platform_audit_logs_action_id"] == ["action", "id"]

    for md in (center_metadata, tenant_metadata):
        for table in md.tables.values():
            assert not table.foreign_keys
