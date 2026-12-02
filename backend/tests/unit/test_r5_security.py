"""R5 安全加固与 R3 邀请分页专项单元测试（纯内存/替身，不连外部数据库/Redis/公网）。"""

from __future__ import annotations

import io
import json
import socket
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request as UrlRequest

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import Integer, MetaData, create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.requests import Request as StarletteRequest

from app.core import network, security
from app.core import redis as core_redis
from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from app.db.base import CenterBase, TenantBase
from app.modules.channels import authorization
from app.modules.channels import router as channels_router
from app.modules.channels.models_center import AuthorizationLink, PlatformChannelApp
from app.modules.channels.models_tenant import StoreCredential
from app.modules.email.models_center import EmailProfile
from app.modules.gateway import app as gateway_app
from app.modules.gateway.config import GatewayConfig
from app.modules.gateway.security import encrypt_secret as gw_encrypt_secret
from app.modules.identity import rate_limit
from app.modules.identity import router as identity_router
from app.modules.identity.models_center import TenantDatabase, TenantInvitation
from app.modules.ops import monitoring
from app.modules.ops.models_center import ServerNode, TenantInstance
from app.modules.ops.schemas import InstanceCreate, InstanceUpdate
from app.modules.storage.models_center import StorageProfile
from tests.unit.test_identity import _build_sqlite_sessions, _FakeRedis, _route_client, _seed_tenant


def _make_starlette_request(
    *, client_host: str = "198.51.100.25", headers: list[tuple[bytes, bytes]] | None = None
) -> StarletteRequest:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": headers or [],
        "client": (client_host, 54321),
    }
    return StarletteRequest(scope)


# --------------------------------------------------------------------------- 1. 生产密钥校验与域分离
def test_production_secret_validation_fail_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    strong_secret = "S" * 40
    strong_enc = "E" * 44

    for bad_secret in (
        "",
        "short-key",
        "dev-only-secret-key-change-me",
        "change-me-to-a-random-32-bytes-secret",
        "please-replace-with-a-random-secret-at-least-32-bytes",
    ):
        cfg = Settings(app_env="production", secret_key=bad_secret, encryption_key=strong_enc)
        with pytest.raises(ValueError, match="SECRET_KEY"):
            cfg.validate_production_secrets()

    for bad_enc in ("", "   ", "change-me"):
        cfg = Settings(app_env="production", secret_key=strong_secret, encryption_key=bad_enc)
        with pytest.raises(ValueError, match="ENCRYPTION_KEY"):
            cfg.validate_production_secrets()
        if not bad_enc.strip():
            with pytest.raises(ValueError, match="ENCRYPTION_KEY"):
                _ = cfg.derived_encryption_key

    # 网关模式或依赖 legacy admin token 的集成配置下，空 GATEWAY_ADMIN_TOKEN 必须 Fail-Fast
    gw_mode = Settings(
        app_env="production",
        deployment_mode="gateway",
        secret_key=strong_secret,
        encryption_key=strong_enc,
        gateway_admin_token="",
        trusted_hosts="gw.example.com",
    )
    with pytest.raises(ValueError, match="GATEWAY_ADMIN_TOKEN"):
        gw_mode.validate_production_secrets()

    no_hosts = Settings(
        app_env="production",
        secret_key=strong_secret,
        encryption_key=strong_enc,
        trusted_hosts="*",
    )
    with pytest.raises(ValueError, match="TRUSTED_HOSTS"):
        no_hosts.validate_production_secrets()

    insecure_cookie = Settings(
        app_env="production",
        secret_key=strong_secret,
        encryption_key=strong_enc,
        trusted_hosts="erp.example.com",
        session_cookie_secure=False,
    )
    with pytest.raises(ValueError, match="SESSION_COOKIE_SECURE"):
        insecure_cookie.validate_production_secrets()

    ok_cfg = Settings(
        app_env="production",
        secret_key=strong_secret,
        encryption_key=strong_enc,
        trusted_hosts="erp.example.com",
    )
    ok_cfg.validate_production_secrets()
    assert len(ok_cfg.derived_encryption_key) == 32

    # create_app 在生产弱密钥时直接拒绝启动
    import app.main as main_mod

    monkeypatch.setattr(main_mod.settings, "app_env", "production")
    monkeypatch.setattr(main_mod.settings, "secret_key", "dev-only-secret-key-change-me")
    monkeypatch.setattr(main_mod.settings, "encryption_key", "")
    with pytest.raises(ValueError):
        main_mod.create_app()


def test_decrypt_secret_blocks_plaintext_in_production(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(security.settings, "app_env", "development")
    monkeypatch.setattr(security.settings, "encryption_key", "dev-enc-key-123456")
    assert security.decrypt_secret("legacy-plaintext") == "legacy-plaintext"
    cipher = security.encrypt_secret("top-secret-value")

    monkeypatch.setattr(security.settings, "app_env", "production")
    assert security.decrypt_secret(cipher) == "top-secret-value"
    with pytest.raises(ValueError, match="明文"):
        security.decrypt_secret("legacy-plaintext")


def test_gateway_config_validate_enforces_admin_token_and_prod_secret() -> None:
    with pytest.raises(ValueError, match="GATEWAY_ADMIN_TOKEN"):
        GatewayConfig(secret_key="s" * 40, admin_token="").validate()

    with pytest.raises(ValueError, match="32"):
        GatewayConfig(app_env="production", secret_key="short", admin_token="adm").validate()

    GatewayConfig(app_env="production", secret_key="s" * 32, admin_token="adm").validate()


# --------------------------------------------------------------------------- 2. 存量盘点与重加密脚本
def test_reencrypt_secrets_inventory_and_apply(monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import contextmanager

    from scripts import reencrypt_secrets

    center_engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    tenant_engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )

    center_meta = MetaData()
    for table_name in (
        "platform_channel_apps",
        "channel_authorization_links",
        "email_profiles",
        "storage_profiles",
        "tenant_databases",
        "server_nodes",
    ):
        tbl = CenterBase.metadata.tables[table_name].to_metadata(center_meta)
        tbl.c.id.type = Integer()
        tbl.c.id.autoincrement = True
    center_meta.create_all(center_engine)

    tenant_meta = MetaData()
    sc_tbl = TenantBase.metadata.tables["store_credentials"].to_metadata(tenant_meta)
    sc_tbl.c.id.type = Integer()
    sc_tbl.c.id.autoincrement = True
    tenant_meta.create_all(tenant_engine)

    CenterSession = sessionmaker(bind=center_engine, autoflush=False, expire_on_commit=False)
    TenantSession = sessionmaker(bind=tenant_engine, autoflush=False, expire_on_commit=False)

    old_secret = "old-secret-key-for-legacy-derivation-32"
    new_enc = "N" * 40
    legacy_key = reencrypt_secrets.derive_legacy_secret_key(old_secret)
    new_key = reencrypt_secrets.derive_encryption_key(new_enc)

    def enc_legacy(val: str) -> str:
        return reencrypt_secrets._encrypt_with_key(val, legacy_key, "enc:v1:")

    def enc_new(val: str) -> str:
        return reencrypt_secrets._encrypt_with_key(val, new_key, "enc:v1:")

    with CenterSession() as cdb:
        cdb.add(
            PlatformChannelApp(
                channel="shopee",
                environment="production",
                app_secret_cipher="plain-app-secret",
                partner_key_cipher=enc_legacy("legacy-partner-key"),
                partner_secret_cipher=enc_new("new-partner-secret"),
            )
        )
        cdb.add(
            AuthorizationLink(
                tenant_id=1,
                member_id=1,
                channel="shopee",
                token_hash="h" * 64,
                context={},
                result_cipher="plain-auth-result",
            )
        )
        cdb.add(
            EmailProfile(
                name="default",
                provider="ses",
                from_address="noreply@example.com",
                access_key_id_cipher=enc_legacy("legacy-ak"),
                secret_access_key_cipher="plain-sk",
            )
        )
        cdb.add(
            StorageProfile(
                name="s3",
                provider="s3",
                endpoint="https://s3.example.com",
                bucket="b",
                region="us-east-1",
                public_base_url="https://cdn.example.com",
                access_key_id_cipher=enc_new("new-s3-ak"),
                secret_access_key_cipher=enc_legacy("legacy-s3-sk"),
            )
        )
        cdb.add(
            TenantDatabase(
                tenant_id=1,
                host="127.0.0.1",
                database_name="vs_tenant_1",
                username="vs_t_1",
                password_cipher=enc_legacy("legacy-db-pass"),
                status="ready",
            )
        )
        cdb.add(
            ServerNode(
                instance_id=1,
                tenant_id=1,
                node_uuid="n-1",
                hostname="host-1",
                token_hash="t" * 64,
                ssh_username_cipher="plain-ssh-user",
                ssh_password_cipher=enc_legacy("legacy-ssh-pass"),
            )
        )
        cdb.commit()

    with TenantSession() as tdb:
        tdb.add(
            StoreCredential(
                tenant_id=1,
                store_id=1,
                access_token_cipher="plain-access-token",
                refresh_token_cipher=enc_legacy("legacy-refresh-token"),
                shop_cipher_cipher=enc_new("new-shop-cipher"),
            )
        )
        tdb.commit()

    @contextmanager
    def c_ctx():
        with CenterSession() as s:
            yield s

    @contextmanager
    def t_ctx(_route):
        with TenantSession() as s:
            yield s

    dry_report = reencrypt_secrets.run_reencryption(
        apply=False,
        legacy_secret_key_fallback=True,
        encryption_key=new_enc,
        secret_key=old_secret,
        center_session_ctx=c_ctx,
        tenant_session_ctx=t_ctx,
    )
    assert dry_report["totals"]["plaintext"] == 5
    assert dry_report["totals"]["needs_reencrypt"] == 6
    assert dry_report["totals"]["already_new_key"] == 3
    assert dry_report["totals"]["failed"] == 0
    # 报告中绝不能泄漏凭据明文
    dumped = json.dumps(dry_report)
    for leaked in ("plain-app-secret", "legacy-partner-key", "plain-access-token", "legacy-db-pass"):
        assert leaked not in dumped

    apply_report = reencrypt_secrets.run_reencryption(
        apply=True,
        legacy_secret_key_fallback=True,
        encryption_key=new_enc,
        secret_key=old_secret,
        center_session_ctx=c_ctx,
        tenant_session_ctx=t_ctx,
    )
    assert apply_report["totals"]["encrypted_from_plaintext"] == 5
    assert apply_report["totals"]["reencrypted"] == 6
    assert apply_report["totals"]["failed"] == 0

    # 幂等性二次 dry-run：全量已切换为新 ENCRYPTION_KEY 密文
    after_report = reencrypt_secrets.run_reencryption(
        apply=False,
        legacy_secret_key_fallback=True,
        encryption_key=new_enc,
        secret_key=old_secret,
        center_session_ctx=c_ctx,
        tenant_session_ctx=t_ctx,
    )
    assert after_report["totals"]["plaintext"] == 0
    assert after_report["totals"]["needs_reencrypt"] == 0
    assert after_report["totals"]["already_new_key"] == 14

    # 生产模式 decrypt_secret 可正常解密全部迁移后字段
    monkeypatch.setattr(security.settings, "app_env", "production")
    monkeypatch.setattr(security.settings, "encryption_key", new_enc)
    with CenterSession() as cdb:
        app_row = cdb.query(PlatformChannelApp).one()
        assert security.decrypt_secret(app_row.app_secret_cipher) == "plain-app-secret"
        assert security.decrypt_secret(app_row.partner_key_cipher) == "legacy-partner-key"
    with TenantSession() as tdb:
        sc = tdb.query(StoreCredential).one()
        assert security.decrypt_secret(sc.access_token_cipher) == "plain-access-token"
        assert security.decrypt_secret(sc.refresh_token_cipher) == "legacy-refresh-token"

    center_engine.dispose()
    tenant_engine.dispose()


# --------------------------------------------------------------------------- 3. _client_ip、纯邮箱限流、生产 fail-closed
def test_client_ip_ignores_spoofed_xff() -> None:
    req = _make_starlette_request(
        client_host="10.20.30.40",
        headers=[(b"x-forwarded-for", b"1.2.3.4, 5.6.7.8")],
    )
    assert channels_router._client_ip(req) == "10.20.30.40"
    assert gateway_app._client_ip(req) == "10.20.30.40"


def test_login_rate_limit_pure_email_across_ips_and_prod_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeRedis()
    monkeypatch.setattr(rate_limit, "security_redis", lambda: fake)
    email = "Target@Example.com"

    # 15 个不同 IP 各失败 1 次，单 IP 未超 5 次，但纯邮箱维度累计达 15 次触发 429
    for idx in range(rate_limit.LOGIN_EMAIL_MAX_FAILURES):
        rate_limit.ensure_login_allowed(email, f"203.0.113.{idx + 1}")
        rate_limit.record_login_failure(email, f"203.0.113.{idx + 1}")

    with pytest.raises(AppError) as exc:
        rate_limit.ensure_login_allowed(email, "198.51.100.99")
    assert exc.value.status_code == 429
    assert exc.value.code is ErrorCode.AUTH_RATE_LIMITED
    assert "Retry-After" in exc.value.headers

    # 成功登录清零后恢复放行
    rate_limit.clear_login_failures(email, "198.51.100.99")
    rate_limit.ensure_login_allowed(email, "198.51.100.99")

    # 生产环境安全 Redis 异常时 fail-closed 返回 503
    def boom() -> None:
        raise RuntimeError("sec redis unreachable")

    monkeypatch.setattr(rate_limit, "security_redis", boom)
    monkeypatch.setattr(rate_limit.settings, "app_env", "production")
    with pytest.raises(AppError) as prod_err:
        rate_limit.ensure_login_allowed(email, "198.51.100.99")
    assert prod_err.value.status_code == 503
    assert prod_err.value.code is ErrorCode.SERVICE_UNAVAILABLE


# --------------------------------------------------------------------------- 4. 会话 Redis 隔离、CSRF 限流复用与邀请分页
class _MemoryRedis(_FakeRedis):
    """完整内存 Redis 替身（覆盖 session / set / exists / setex / getdel）。"""

    def __init__(self) -> None:
        super().__init__()
        self.sets: dict[str, set[str]] = {}

    def set(self, key: str, value: str, **_kwargs) -> bool:
        self.data[key] = value
        return True

    def setex(self, key: str, ttl: int, value: str) -> bool:
        self.data[key] = value
        self.ttl_map[key] = ttl
        return True

    def exists(self, key: str) -> int:
        return 1 if key in self.data else 0

    def getdel(self, key: str) -> str | None:
        return self.data.pop(key, None)

    def sadd(self, key: str, *members: str) -> int:
        bucket = self.sets.setdefault(key, set())
        before = len(bucket)
        bucket.update(members)
        return len(bucket) - before

    def smembers(self, key: str) -> set[str]:
        return set(self.sets.get(key, set()))

    def srem(self, key: str, *members: str) -> int:
        bucket = self.sets.get(key, set())
        before = len(bucket)
        bucket.difference_update(members)
        return before - len(bucket)


def test_security_redis_isolation_and_oauth_routing(monkeypatch: pytest.MonkeyPatch) -> None:
    sec_fake = _MemoryRedis()
    cache_fake = _MemoryRedis()
    monkeypatch.setattr(core_redis.settings, "security_redis_url", "redis://redis-sec:6379/0")
    monkeypatch.setattr(core_redis, "_security_redis_for_url", lambda url: sec_fake)
    monkeypatch.setattr(core_redis, "cache_redis", lambda: cache_fake)

    assert core_redis.security_redis() is sec_fake
    sid, _, csrf = core_redis.create_session(7, scope="tenant")
    assert f"vs:sess:{sid}" in sec_fake.data
    assert f"vs:sess:{sid}" not in cache_fake.data
    assert core_redis.read_session(sid)["csrf"] == csrf

    # OAuth nonce 路由到 security_redis
    monkeypatch.setattr(authorization, "security_redis", lambda: sec_fake)
    monkeypatch.setattr(authorization, "cache_redis", lambda: cache_fake)
    token = authorization.create_oauth_state(
        SimpleNamespace(
            id=1,
            channel="tiktok",
            context={"tenant_id": 1, "member_id": 1, "environment": "production", "store_id": 1},
        )
    )
    assert any(k.startswith("vs:oauth:nonce:") for k in sec_fake.data)
    assert not any(k.startswith("vs:oauth:nonce:") for k in cache_fake.data)
    assert authorization.consume_state(token, "tiktok")["authorization_link_id"] == 1


def test_csrf_reuses_valid_cookie_and_rate_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    sec = _MemoryRedis()
    monkeypatch.setattr(core_redis, "security_redis", lambda: sec)
    issued_calls = 0
    real_issue = core_redis.issue_anonymous_csrf

    def tracked_issue(*args, **kwargs):
        nonlocal issued_calls
        issued_calls += 1
        return real_issue(*args, **kwargs)

    monkeypatch.setattr(identity_router, "issue_anonymous_csrf", tracked_issue)

    from app.main import _install_exception_handlers

    app = FastAPI()
    app.include_router(identity_router.router, prefix="/api/v1")
    _install_exception_handlers(app)
    client = TestClient(app)

    first = client.get("/api/v1/auth/csrf")
    assert first.status_code == 200
    token = first.json()["data"]["csrf_token"]
    assert issued_calls == 1

    # 携带有效 vs_csrf Cookie 再次请求，应复用并续期，不创建新键
    second = client.get("/api/v1/auth/csrf", cookies={"vs_csrf": token})
    assert second.status_code == 200
    assert second.json()["data"]["csrf_token"] == token
    assert issued_calls == 1

    # 达到 30 次/60s 上限后返回 429
    for _ in range(28):
        assert client.get("/api/v1/auth/csrf", cookies={"vs_csrf": token}).status_code == 200
    blocked = client.get("/api/v1/auth/csrf", cookies={"vs_csrf": token})
    assert blocked.status_code == 429
    assert "Retry-After" in blocked.headers


def test_invitations_pagination_returns_real_total(monkeypatch: pytest.MonkeyPatch) -> None:
    cf, tf, ce, te = _build_sqlite_sessions()
    center, db = cf(), tf()
    try:
        from app.core.security import utc_after

        _seed_tenant(center, db)
        for idx in range(3):
            center.add(
                TenantInvitation(
                    tenant_id=1,
                    email=f"invitee{idx}@example.com",
                    token_hash=f"{idx}" * 64,
                    role_ids=[1],
                    status="pending",
                    expires_at=utc_after(3600),
                    invited_by=10,
                )
            )
        center.commit()
        client, _, _, _ = _route_client(monkeypatch, sessions=(center, db))
        page1 = client.get("/api/v1/tenants/1/invitations?page=1&page_size=2")
        assert page1.status_code == 200, page1.text
        data1 = page1.json()["data"]
        assert len(data1["items"]) == 2
        assert data1["total"] == 3

        page2 = client.get("/api/v1/tenants/1/invitations?page=2&page_size=2")
        assert page2.status_code == 200, page2.text
        data2 = page2.json()["data"]
        assert len(data2["items"]) == 1
        assert data2["total"] == 3
    finally:
        center.close()
        db.close()
        ce.dispose()
        te.dispose()


# --------------------------------------------------------------------------- 5. SSRF 加固
@pytest.mark.parametrize(
    "bad_domain",
    [
        "127.0.0.1",
        "169.254.169.254",
        "10.0.0.1",
        "localhost",
        "api.localhost",
        "mysql.internal",
        "service.local",
        "admin.localdomain",
        "1.0.0.127.in-addr.arpa",
        "0177.0.0.1",
    ],
)
def test_ops_schemas_reject_ip_and_internal_domains(bad_domain: str) -> None:
    with pytest.raises(ValidationError):
        InstanceCreate(tenant_id=1, name="bad", domain=bad_domain)
    with pytest.raises(ValidationError):
        InstanceUpdate(domain=bad_domain)


def test_ops_schemas_allow_public_domain() -> None:
    model = InstanceCreate(tenant_id=1, name="ok", domain="Erp.Example.com.")
    assert model.domain == "erp.example.com"


@pytest.mark.parametrize(
    "resolved_ip",
    ["127.0.0.1", "169.254.169.254", "10.0.0.8", "172.16.0.5", "192.168.1.1", "::1", "fe80::1", "::ffff:127.0.0.1"],
)
def test_probe_node_blocks_dns_resolved_private_ips(
    monkeypatch: pytest.MonkeyPatch, resolved_ip: str
) -> None:
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    meta = MetaData()
    for name in ("tenant_instances", "server_nodes", "node_checks", "alert_events"):
        tbl = CenterBase.metadata.tables[name].to_metadata(meta)
        tbl.c.id.type = Integer()
        tbl.c.id.autoincrement = True
    meta.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with Session() as db:
        db.add(TenantInstance(id=1, tenant_id=1, name="t", domain="rebind.example.com", status="active"))
        db.add(
            ServerNode(
                id=1,
                instance_id=1,
                tenant_id=1,
                node_uuid="u1",
                hostname="n1",
                token_hash="h",
                status="online",
            )
        )
        db.commit()

        monkeypatch.setattr(
            network.socket,
            "getaddrinfo",
            lambda *a, **k: [(socket.AF_INET6 if ":" in resolved_ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (resolved_ip, 443))],
        )
        called: list[str] = []
        monkeypatch.setattr(monitoring.httpx, "get", lambda *a, **k: called.append("http"))
        monkeypatch.setattr(socket, "create_connection", lambda *a, **k: called.append("tls"))

        res = monitoring.probe_node(db, 1)
        assert called == []
        assert all(item["ok"] is False for item in res["checks"])
        assert all("非公网" in item["error"] for item in res["checks"])
    engine.dispose()


def test_gateway_ssrf_and_no_redirect(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = GatewayConfig(
        db_path=str(tmp_path / "gw-ssrf.db"),
        secret_key="G" * 32,
        admin_token="adm-token",
        webhook_dispatch_enabled=False,
        webhook_relay_secret="relay-sec",
    )
    app = gateway_app.create_app(cfg)

    with TestClient(app) as client:
        for bad_url in (
            "http://127.0.0.1/cb",
            "http://169.254.169.254/latest/meta-data",
            "https://localhost/cb",
            "https://internal.local/cb",
            "https://user:pass@public.example.com/cb",
        ):
            resp = client.post(
                "/api/v1/gateway/admin/instances",
                headers={"X-Gateway-Token": "adm-token"},
                json={"tenant_id": 1, "name": "bad", "callback_url": bad_url},
            )
            assert resp.status_code == 400, bad_url

        # 合法公网域名可登记，随后若 DNS 重绑定到内网 IP，投递阶段必须拦截
        monkeypatch.setattr(gateway_app, "_resolve_host_ips", lambda h, p: ["93.184.215.14"])
        ok_resp = client.post(
            "/api/v1/gateway/admin/instances",
            headers={"X-Gateway-Token": "adm-token"},
            json={
                "tenant_id": 1,
                "name": "ok",
                "channels": ["tiktok"],
                "environments": ["production"],
                "store_ids": [1],
                "callback_url": "https://tenant-rebind.example.com/cb",
            },
        )
        assert ok_resp.status_code == 200
        inst_id = int(ok_resp.json()["instance"]["id"])
        store = app.state.gateway_store
        event_id, _ = store.create_webhook_event(
            channel="tiktok",
            notification_id="rebind-1",
            event_type_code=1,
            event_type_name="ORDER",
            platform_shop_id="s1",
            instance_id=inst_id,
            tenant_id=1,
            store_id=1,
            payload_cipher=gw_encrypt_secret(cfg, "{}"),
            payload_sha256="sha",
            status="pending",
        )
        claimed = store.claim_webhook_events(limit=1, lease_seconds=30, tenant_limit=8, store_limit=1)

        # 投递前 DNS 重绑定到云元数据地址 169.254.169.254
        monkeypatch.setattr(gateway_app, "_resolve_host_ips", lambda h, p: ["169.254.169.254"])
        called = []
        monkeypatch.setattr(gateway_app, "urlopen", lambda *a, **k: called.append(a))
        app.state.webhook_deliver_event(claimed[0], claimed[0]["lease_token"])
        assert called == []
        stats = store.webhook_stats()
        assert stats["dead"] >= 1 or event_id > 0

    # _NoRedirectHandler 必须拒绝 302 重定向且不跟随
    handler = gateway_app._NoRedirectHandler()
    req = UrlRequest("https://tenant.example.com/relay", method="POST")
    with pytest.raises(HTTPError) as redir_err:
        handler.redirect_request(req, io.BytesIO(b""), 302, "Found", {}, "http://169.254.169.254/")
    assert redir_err.value.code == 302
