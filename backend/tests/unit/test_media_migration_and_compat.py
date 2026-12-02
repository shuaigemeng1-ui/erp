"""API 无状态化媒体迁移、发布包 S3 预签名分发、Deprecation 头与 OpenAPI 兼容性门禁单测。"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

from fastapi import Response
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.http import apply_deprecation_headers
from app.db.base import CenterBase, TenantBase
from app.main import create_app
from app.modules.catalog.models_tenant import Product, ProductImage, ProductSku
from app.modules.storage import providers as storage_providers
from app.modules.storage import service as storage_service
from app.modules.storage.models_center import StorageProfile, SystemSettings
from app.modules.storage.models_tenant import FileRecord
from scripts import check_openapi_compat, migrate_media_to_s3
from tests.unit.test_identity import _build_sqlite_sessions, _sqlite_metadata


class _FakeS3SdkClient:
    def __init__(self) -> None:
        self.puts: list[dict] = []
        self.presigns: list[tuple[str, dict, int]] = []
        self.meta = None

    def put_object(self, **kwargs):
        self.puts.append(kwargs)
        return {"ETag": "ok"}

    def generate_presigned_url(self, operation: str, Params: dict, ExpiresIn: int) -> str:  # noqa: N803
        self.presigns.append((operation, dict(Params), int(ExpiresIn)))
        return f"https://oss.example.com/{Params['Key']}?expires={ExpiresIn}"

    def head_bucket(self, **_kwargs):
        return {}

    def close(self) -> None:
        return None


def test_migrate_media_to_s3_dry_run_and_apply(tmp_path: Path, monkeypatch) -> None:
    cf, tf, ce, te = _build_sqlite_sessions()
    import app.modules.catalog.models_tenant  # noqa: F401
    import app.modules.storage.models_center  # noqa: F401
    import app.modules.storage.models_tenant  # noqa: F401

    _sqlite_metadata(CenterBase.metadata, ("storage_profiles", "platform_system_settings")).create_all(ce)
    _sqlite_metadata(
        TenantBase.metadata,
        ("products", "product_skus", "product_images", "files"),
    ).create_all(te)
    local_file = tmp_path / "catalog" / "1" / "pic.png"
    local_file.parent.mkdir(parents=True, exist_ok=True)
    local_file.write_bytes(b"\x89PNG\r\n\x1a\nfake-png-bytes")

    from app.core.security import encrypt_secret
    from app.modules.identity.models_center import Tenant

    with cf() as center:
        center.add(Tenant(id=1, code="t1", name="T1", status="active", plan_id=1))
        profile = StorageProfile(
            name="default-oss",
            provider="oss",
            endpoint="https://oss-cn-hangzhou.aliyuncs.com",
            bucket="erp-media",
            region="cn-hangzhou",
            access_key_id_cipher=encrypt_secret("ak-test"),
            secret_access_key_cipher=encrypt_secret("sk-test"),
            public_base_url="https://cdn.example.com",
            enabled=True,
            version=1,
        )
        center.add(profile)
        center.flush()
        center.add(SystemSettings(id=1, default_storage_profile_id=int(profile.id), version=1))
        center.commit()

    with tf() as db:
        prod = Product(tenant_id=1, code="P1", name="Prod1", status="active")
        db.add(prod)
        db.flush()
        f_row = FileRecord(
            tenant_id=1,
            object_key="catalog/1/pic.png",
            filename="pic.png",
            content_type="image/png",
            size_bytes=local_file.stat().st_size,
            status="active",
            storage_provider="local",
            url="/api/v1/tenants/1/products/media/1",
        )
        db.add(f_row)
        db.flush()
        old_url = f"/api/v1/tenants/1/products/media/{int(f_row.id)}"
        f_row.url = old_url
        sku = ProductSku(tenant_id=1, product_id=int(prod.id), sku_code="S1", name="S1", image_url=old_url)
        img = ProductImage(tenant_id=1, product_id=int(prod.id), url=old_url, sort_order=0)
        db.add_all([sku, img])
        db.commit()
        file_id = int(f_row.id)

    fake_sdk = _FakeS3SdkClient()
    monkeypatch.setattr(settings, "catalog_media_dir", str(tmp_path))
    monkeypatch.setattr(storage_providers, "create_client", lambda cfg: storage_providers.S3StorageClient(cfg, sdk_client=fake_sdk))

    @contextmanager
    def _fake_center():
        with cf() as c:
            yield c

    @contextmanager
    def _fake_tenant(_route):
        with tf() as db:
            yield db

    import app.db.session as db_session
    import app.modules.tasks.tenancy as tasks_tenancy

    monkeypatch.setattr(db_session, "center_session", _fake_center)
    monkeypatch.setattr(db_session, "tenant_session", _fake_tenant)
    monkeypatch.setattr(tasks_tenancy, "active_tenant_ids", lambda: [1])
    monkeypatch.setattr(tasks_tenancy, "load_tenant_route", lambda _c, _tid: object())

    dry = migrate_media_to_s3.run_media_migration(apply=False, tenant_id=1)
    assert dry["totals"]["candidates"] == 1
    assert dry["totals"]["migrated"] == 0
    assert len(fake_sdk.puts) == 0

    applied = migrate_media_to_s3.run_media_migration(apply=True, tenant_id=1)
    assert applied["totals"]["migrated"] == 1
    assert applied["totals"]["updated_image_refs"] == 2
    assert len(fake_sdk.puts) == 1

    with tf() as db:
        refreshed_file = db.get(FileRecord, file_id)
        assert refreshed_file.storage_provider == "oss"
        assert refreshed_file.url == "https://cdn.example.com/catalog/1/pic.png"
        assert db.query(ProductSku).first().image_url == "https://cdn.example.com/catalog/1/pic.png"
        assert db.query(ProductImage).first().url == "https://cdn.example.com/catalog/1/pic.png"

    # 幂等重跑不再重复迁移
    rerun = migrate_media_to_s3.run_media_migration(apply=True, tenant_id=1)
    assert rerun["totals"]["candidates"] == 0

    ce.dispose()
    te.dispose()


def test_release_bundle_s3_presigned_redirect(tmp_path: Path, monkeypatch) -> None:
    fake_sdk = _FakeS3SdkClient()
    monkeypatch.setattr(settings, "release_bundle_dir", str(tmp_path / "empty-releases"))
    monkeypatch.setattr(storage_providers, "create_client", lambda cfg: storage_providers.S3StorageClient(cfg, sdk_client=fake_sdk))
    monkeypatch.setattr(storage_service, "has_default_storage", lambda _center: True)
    monkeypatch.setattr(storage_service, "presigned_download_url", lambda _c, **kw: f"https://oss.example.com/{kw['object_key']}?sig=1")

    from app.api import deps
    from app.modules.ops import agent_router

    monkeypatch.setattr(agent_router, "_auth_node", lambda _c, _auth: object())
    app = create_app()
    app.dependency_overrides[deps.get_center_db] = lambda: iter([object()])

    with TestClient(app) as client:
        resp = client.get("/api/v1/agent/releases/v2.0.1/bundle", follow_redirects=False)
        assert resp.status_code == 302
        assert resp.headers["location"].startswith("https://oss.example.com/releases/v2.0.1.tar.gz")


def test_deprecation_headers_and_openapi_compat_diff() -> None:
    resp = Response()
    apply_deprecation_headers(
        resp,
        sunset="Wed, 01 Jul 2027 00:00:00 GMT",
        successor_url="/api/v2/orders",
    )
    assert resp.headers["Deprecation"] == "true"
    assert resp.headers["Sunset"] == "Wed, 01 Jul 2027 00:00:00 GMT"
    assert resp.headers["Link"] == '</api/v2/orders>; rel="successor-version"'

    base = {
        "version": 1,
        "routes": {
            "/api/v1/items": {
                "GET": {
                    "required_params": ["query:tenant_id"],
                    "required_body_fields": [],
                    "success_codes": ["200"],
                    "response_fields": {"200": ["data", "data.items", "request_id"]},
                }
            }
        },
    }
    additive = {
        "version": 1,
        "routes": {
            "/api/v1/items": {
                "GET": {
                    "required_params": ["query:tenant_id"],
                    "required_body_fields": [],
                    "success_codes": ["200", "202"],
                    "response_fields": {"200": ["data", "data.extra", "data.items", "request_id"]},
                }
            },
            "/api/v1/new-route": {"GET": {"required_params": [], "required_body_fields": [], "success_codes": ["200"], "response_fields": {}}},
        },
    }
    assert check_openapi_compat.diff_contract_snapshots(base, additive) == []

    breaking = {
        "version": 1,
        "routes": {
            "/api/v1/items": {
                "GET": {
                    "required_params": ["query:tenant_id", "query:mandatory_new"],
                    "required_body_fields": [],
                    "success_codes": ["200"],
                    "response_fields": {"200": ["data", "request_id"]},
                }
            }
        },
    }
    issues = check_openapi_compat.diff_contract_snapshots(base, breaking)
    assert len(issues) == 2
    assert any("新增必填参数" in item for item in issues)
    assert any("移除响应字段" in item for item in issues)
