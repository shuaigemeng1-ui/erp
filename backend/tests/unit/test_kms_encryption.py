"""Phase 3 KMS 与多版本密钥环轮换测试。"""

from __future__ import annotations

import json

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.core.kms import HttpKmsProvider, LocalKeyringProvider, get_key_provider
from app.core.security import decrypt_secret, encrypt_secret
from app.db.base import CenterBase, TenantBase
from app.modules.channels.models_tenant import StoreCredential
from app.modules.identity.models_center import TenantDatabase
from scripts.reencrypt_secrets import run_reencryption


def test_local_keyring_backward_compat_and_v2_rotation(monkeypatch) -> None:
    key_v2 = Fernet.generate_key().decode("ascii")
    key_v3 = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "kms_provider", "local")
    monkeypatch.setattr(settings, "encryption_key", Fernet.generate_key().decode("ascii"))
    monkeypatch.setattr(settings, "encryption_active_key_id", "v1")
    monkeypatch.setattr(settings, "encryption_keyring_json", "")

    cipher_v1 = encrypt_secret("top-secret-v1")
    assert cipher_v1.startswith("enc:v1:")
    assert decrypt_secret(cipher_v1) == "top-secret-v1"

    # 激活 v2 密钥环后，v1 仍可解密但标记 needs_rotation=True
    monkeypatch.setattr(
        settings,
        "encryption_keyring_json",
        json.dumps({"v2": key_v2, "v3": key_v3}),
    )
    monkeypatch.setattr(settings, "encryption_active_key_id", "v2")
    provider = get_key_provider()
    assert isinstance(provider, LocalKeyringProvider)
    assert provider.needs_rotation(cipher_v1) is True
    assert decrypt_secret(cipher_v1) == "top-secret-v1"

    cipher_v2 = encrypt_secret("top-secret-v2")
    assert cipher_v2.startswith("enc:v2:v2:")
    assert provider.needs_rotation(cipher_v2) is False
    assert decrypt_secret(cipher_v2) == "top-secret-v2"

    # 再切换到 v3：v2 密文需要轮换，但旧密文仍可解密
    monkeypatch.setattr(settings, "encryption_active_key_id", "v3")
    assert get_key_provider().needs_rotation(cipher_v2) is True
    assert decrypt_secret(cipher_v2) == "top-secret-v2"
    cipher_v3 = encrypt_secret("top-secret-v3")
    assert cipher_v3.startswith("enc:v2:v3:")
    assert decrypt_secret(cipher_v3) == "top-secret-v3"


def test_local_keyring_unknown_key_id_fails(monkeypatch) -> None:
    monkeypatch.setattr(settings, "kms_provider", "local")
    monkeypatch.setattr(settings, "encryption_keyring_json", "")
    monkeypatch.setattr(settings, "encryption_active_key_id", "v99")
    with pytest.raises(ValueError, match="v99"):
        encrypt_secret("abc")

    monkeypatch.setattr(settings, "encryption_active_key_id", "v1")
    with pytest.raises(ValueError, match="missing-kid"):
        decrypt_secret("enc:v2:missing-kid:AAAA")


def test_http_kms_provider_roundtrip_and_local_fallback(monkeypatch) -> None:
    monkeypatch.setattr(settings, "kms_provider", "local")
    monkeypatch.setattr(settings, "encryption_active_key_id", "v1")
    local_cipher = encrypt_secret("legacy-local-value")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization") == "Bearer kms-token-1"
        body = json.loads(request.content.decode("utf-8"))
        if request.url.path == "/encrypt":
            encoded = body["plaintext"][::-1]
            return httpx.Response(200, json={"key_id": body["key_id"], "ciphertext": encoded})
        if request.url.path == "/decrypt":
            return httpx.Response(200, json={"plaintext": body["ciphertext"][::-1]})
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = HttpKmsProvider(
        endpoint="http://kms.internal",
        token="kms-token-1",
        active_key_id_override="kms-2026",
        http_client=http_client,
    )
    encrypted = provider.encrypt("hello-kms")
    assert encrypted == "enc:kms:kms-2026:smk-olleh"
    assert provider.decrypt(encrypted) == "hello-kms"
    assert provider.needs_rotation(encrypted) is False
    assert provider.needs_rotation(local_cipher) is True
    assert provider.decrypt(local_cipher) == "legacy-local-value"


def test_reencrypt_secrets_rotates_v1_to_v2_keyring(monkeypatch) -> None:
    center_engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    tenant_engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    CenterBase.metadata.create_all(center_engine)
    TenantBase.metadata.create_all(tenant_engine)
    CenterSession = sessionmaker(bind=center_engine, expire_on_commit=False)
    TenantSession = sessionmaker(bind=tenant_engine, expire_on_commit=False)

    monkeypatch.setattr(settings, "kms_provider", "local")
    monkeypatch.setattr(settings, "encryption_key", Fernet.generate_key().decode("ascii"))
    monkeypatch.setattr(settings, "encryption_active_key_id", "v1")
    monkeypatch.setattr(settings, "encryption_keyring_json", "")

    with CenterSession() as cdb:
        cdb.add(
            TenantDatabase(
                id=1,
                tenant_id=1,
                host="127.0.0.1",
                port=3306,
                database_name="erp_tenant_1",
                username="tenant_1",
                password_cipher=encrypt_secret("db-pass-1"),
                status="ready",
                credentials_version=1,
            )
        )
        cdb.commit()

    with TenantSession() as tdb:
        tdb.add(
            StoreCredential(
                id=1,
                tenant_id=1,
                store_id=1,
                access_token_cipher=encrypt_secret("tok-access-1"),
                refresh_token_cipher=encrypt_secret("tok-refresh-1"),
                shop_cipher_cipher="",
                status="active",
            )
        )
        tdb.commit()

    key_v2 = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "encryption_keyring_json", json.dumps({"v2": key_v2}))

    dry_report = run_reencryption(
        apply=False,
        target_key_id="v2",
        center_session_ctx=lambda: CenterSession(),
        tenant_session_ctx=lambda _route: TenantSession(),
    )
    assert dry_report["target_key_id"] == "v2"
    assert dry_report["totals"]["failed"] == 0
    assert dry_report["totals"]["needs_reencrypt"] == 3
    assert dry_report["totals"]["reencrypted"] == 0

    apply_report = run_reencryption(
        apply=True,
        target_key_id="v2",
        center_session_ctx=lambda: CenterSession(),
        tenant_session_ctx=lambda _route: TenantSession(),
    )
    assert apply_report["totals"]["failed"] == 0
    assert apply_report["totals"]["reencrypted"] == 3

    monkeypatch.setattr(settings, "encryption_active_key_id", "v2")
    with CenterSession() as cdb:
        row = cdb.execute(select(TenantDatabase)).scalar_one()
        assert row.password_cipher.startswith("enc:v2:v2:")
        assert decrypt_secret(row.password_cipher) == "db-pass-1"

    with TenantSession() as tdb:
        cred = tdb.execute(select(StoreCredential)).scalar_one()
        assert cred.access_token_cipher.startswith("enc:v2:v2:")
        assert decrypt_secret(cred.access_token_cipher) == "tok-access-1"
        assert decrypt_secret(cred.refresh_token_cipher) == "tok-refresh-1"
