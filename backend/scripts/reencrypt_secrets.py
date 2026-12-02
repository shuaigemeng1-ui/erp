#!/usr/bin/env python3
"""存量加密字段排查与密钥重加密工具（R5/R6）。

用途：
1. 盘点中心库 6 张加密表与全部租户库 ``store_credentials`` 中的未加密明文、旧密钥密文、新密钥密文数量；
2. ``--apply`` 模式下将历史明文与（可选 ``--legacy-secret-key-fallback`` / ``OLD_ENCRYPTION_KEY``）旧密钥密文
   安全重加密为当前 ``ENCRYPTION_KEY`` 密文；
3. 绝不在 stdout/stderr/日志中输出任何明文或密文凭据内容，仅输出计数与失败行定位。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sys
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import select
from sqlalchemy.orm import Session

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.core.config import settings  # noqa: E402
from app.core.context import TenantDbRoute  # noqa: E402
from app.core.kms import KeyProvider, LocalKeyringProvider, get_key_provider  # noqa: E402
from app.db.session import center_session, tenant_session  # noqa: E402
from app.modules.channels.models_center import AuthorizationLink, PlatformChannelApp  # noqa: E402
from app.modules.channels.models_tenant import StoreCredential  # noqa: E402
from app.modules.email.models_center import EmailProfile  # noqa: E402
from app.modules.identity.models_center import TenantDatabase  # noqa: E402
from app.modules.ops.models_center import ServerNode  # noqa: E402
from app.modules.storage.models_center import StorageProfile  # noqa: E402

_NONCE_BYTES = 12

CENTER_ENCRYPTED_TABLES: tuple[tuple[type[Any], tuple[str, ...]], ...] = (
    (PlatformChannelApp, ("app_secret_cipher", "partner_key_cipher", "partner_secret_cipher")),
    (AuthorizationLink, ("result_cipher",)),
    (EmailProfile, ("access_key_id_cipher", "secret_access_key_cipher")),
    (StorageProfile, ("access_key_id_cipher", "secret_access_key_cipher")),
    (TenantDatabase, ("password_cipher",)),
    (ServerNode, ("ssh_username_cipher", "ssh_password_cipher")),
)

TENANT_ENCRYPTED_TABLES: tuple[tuple[type[Any], tuple[str, ...]], ...] = (
    (StoreCredential, ("access_token_cipher", "refresh_token_cipher", "shop_cipher_cipher")),
)


@dataclass
class TableAuditStats:
    table: str
    rows: int = 0
    fields_checked: int = 0
    empty: int = 0
    already_new_key: int = 0
    needs_reencrypt: int = 0
    reencrypted: int = 0
    plaintext: int = 0
    encrypted_from_plaintext: int = 0
    failed: int = 0


def derive_encryption_key(raw_key: str) -> bytes:
    """与 ``Settings.derived_encryption_key`` 一致的 32 字节密钥派生。"""
    raw = raw_key.encode("utf-8")
    try:
        decoded = base64.urlsafe_b64decode(raw + b"=" * (-len(raw) % 4))
        if len(decoded) == 32:
            return decoded
    except Exception:  # noqa: BLE001
        pass
    return hashlib.sha256(raw).digest()


def derive_legacy_secret_key(secret_key: str) -> bytes:
    """旧版从 ``SECRET_KEY`` 派生 AES 密钥的兼容算法，仅用于离线迁移解密。"""
    return hashlib.sha256(b"ventasync-encryption|" + secret_key.encode("utf-8")).digest()


def _encrypt_with_key(plaintext: str, key: bytes, prefix: str) -> str:
    nonce = os.urandom(_NONCE_BYTES)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), None)
    payload = base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")
    return f"{prefix}{payload}"


def _decrypt_with_key(stored: str, key: bytes, prefix: str) -> str:
    payload = stored[len(prefix) :]
    raw = base64.urlsafe_b64decode(payload.encode("ascii"))
    if len(raw) <= _NONCE_BYTES:
        raise ValueError("invalid ciphertext length")
    nonce, ciphertext = raw[:_NONCE_BYTES], raw[_NONCE_BYTES:]
    return AESGCM(key).decrypt(nonce, ciphertext, None).decode("utf-8")


def _build_legacy_keys(
    *,
    legacy_secret_key_fallback: bool,
    old_encryption_key: str,
    secret_key: str,
) -> list[bytes]:
    keys: list[bytes] = []
    if old_encryption_key.strip():
        keys.append(derive_encryption_key(old_encryption_key.strip()))
    if legacy_secret_key_fallback and secret_key:
        legacy = derive_legacy_secret_key(secret_key)
        if legacy not in keys:
            keys.append(legacy)
    return keys


def _decrypt_any(
    stored: str,
    *,
    new_key: bytes,
    legacy_keys: list[bytes],
    prefix: str,
    provider: KeyProvider | None = None,
) -> tuple[str, str]:
    """返回 ``(status, plaintext)``，status 为 new/legacy/plaintext/failed。"""
    if stored.startswith(("enc:v2:", "enc:kms:")):
        if provider is None:
            provider = get_key_provider()
        try:
            plaintext = provider.decrypt(stored)
            return ("legacy" if provider.needs_rotation(stored) else "new"), plaintext
        except Exception:  # noqa: BLE001
            return "failed", ""

    if not stored.startswith(prefix):
        return "plaintext", stored

    provider_rotates_v1 = provider is not None and (
        provider.active_key_id() != "v1" or settings.kms_provider != "local"
    )
    if provider_rotates_v1 and provider is not None:
        try:
            return "legacy", provider.decrypt(stored)
        except Exception:  # noqa: BLE001
            pass

    try:
        plaintext = _decrypt_with_key(stored, new_key, prefix)
        return ("legacy" if provider_rotates_v1 else "new"), plaintext
    except Exception:  # noqa: BLE001
        pass
    for old_key in legacy_keys:
        try:
            return "legacy", _decrypt_with_key(stored, old_key, prefix)
        except Exception:  # noqa: BLE001
            continue
    return "failed", ""


def _process_session_tables(
    db: Session,
    tables: tuple[tuple[type[Any], tuple[str, ...]], ...],
    *,
    new_key: bytes,
    legacy_keys: list[bytes],
    prefix: str,
    apply: bool,
    scope_prefix: str,
    failures: list[str],
    provider: KeyProvider | None = None,
    use_provider_encrypt: bool = False,
) -> list[TableAuditStats]:
    stats_list: list[TableAuditStats] = []
    dirty = False
    for model, columns in tables:
        table_name = f"{scope_prefix}{model.__tablename__}"
        stat = TableAuditStats(table=table_name)
        rows = list(db.execute(select(model)).scalars().all())
        stat.rows = len(rows)
        for row in rows:
            for col in columns:
                stat.fields_checked += 1
                stored = getattr(row, col)
                if stored is None or stored == "":
                    stat.empty += 1
                    continue
                if not isinstance(stored, str):
                    stat.failed += 1
                    failures.append(f"{table_name}#id={getattr(row, 'id', '?')}.{col}:non_string")
                    continue
                status, plaintext = _decrypt_any(
                    stored,
                    new_key=new_key,
                    legacy_keys=legacy_keys,
                    prefix=prefix,
                    provider=provider,
                )
                if status == "new":
                    stat.already_new_key += 1
                elif status == "legacy":
                    stat.needs_reencrypt += 1
                    if apply:
                        cipher = (
                            provider.encrypt(plaintext)
                            if (use_provider_encrypt and provider is not None)
                            else _encrypt_with_key(plaintext, new_key, prefix)
                        )
                        setattr(row, col, cipher)
                        stat.reencrypted += 1
                        dirty = True
                elif status == "plaintext":
                    stat.plaintext += 1
                    if apply:
                        cipher = (
                            provider.encrypt(plaintext)
                            if (use_provider_encrypt and provider is not None)
                            else _encrypt_with_key(plaintext, new_key, prefix)
                        )
                        setattr(row, col, cipher)
                        stat.encrypted_from_plaintext += 1
                        dirty = True
                else:
                    stat.failed += 1
                    failures.append(f"{table_name}#id={getattr(row, 'id', '?')}.{col}:decrypt_failed")
        stats_list.append(stat)
    if apply and dirty:
        db.commit()
    return stats_list


def run_reencryption(
    *,
    apply: bool = False,
    legacy_secret_key_fallback: bool = False,
    old_encryption_key: str = "",
    encryption_key: str | None = None,
    secret_key: str | None = None,
    prefix: str | None = None,
    target_key_id: str | None = None,
    center_session_ctx: Callable[[], AbstractContextManager[Session]] = center_session,
    tenant_session_ctx: Callable[[TenantDbRoute], AbstractContextManager[Session]] = tenant_session,
) -> dict[str, Any]:
    """执行加密盘点与可选重加密，返回脱敏汇总字典（绝不含任何凭据原文）。"""
    effective_enc = (settings.encryption_key if encryption_key is None else encryption_key).strip()
    if not effective_enc:
        raise ValueError("必须配置 ENCRYPTION_KEY 才能执行盘点/重加密")
    new_key = derive_encryption_key(effective_enc)
    effective_secret = settings.secret_key if secret_key is None else secret_key
    token_prefix = settings.token_encryption_prefix if prefix is None else prefix
    legacy_keys = _build_legacy_keys(
        legacy_secret_key_fallback=legacy_secret_key_fallback,
        old_encryption_key=old_encryption_key,
        secret_key=effective_secret,
    )
    use_provider_encrypt = target_key_id is not None or encryption_key is None
    provider = get_key_provider(active_key_id_override=target_key_id)
    if use_provider_encrypt and isinstance(provider, LocalKeyringProvider):
        ring = provider._keyring()
        if provider.active_key_id() not in ring:
            raise ValueError(
                f"目标密钥版本 {provider.active_key_id()!r} 未在 ENCRYPTION_KEYRING_JSON 中配置"
            )

    failures: list[str] = []
    all_stats: list[TableAuditStats] = []
    tenant_routes: list[TenantDbRoute] = []

    with center_session_ctx() as center:
        db_rows = list(center.execute(select(TenantDatabase)).scalars().all())
        for db_row in db_rows:
            if db_row.status != "ready":
                continue
            status, password = _decrypt_any(
                db_row.password_cipher or "",
                new_key=new_key,
                legacy_keys=legacy_keys,
                prefix=token_prefix,
                provider=provider,
            )
            if status == "failed":
                failures.append(
                    f"center.tenant_databases#id={db_row.id}.password_cipher:route_decrypt_failed"
                )
                continue
            tenant_routes.append(
                TenantDbRoute(
                    tenant_id=int(db_row.tenant_id),
                    host=db_row.host,
                    port=int(db_row.port),
                    database=db_row.database_name,
                    username=db_row.username,
                    password=password,
                    credentials_version=int(db_row.credentials_version or 1),
                )
            )
        all_stats.extend(
            _process_session_tables(
                center,
                CENTER_ENCRYPTED_TABLES,
                new_key=new_key,
                legacy_keys=legacy_keys,
                prefix=token_prefix,
                apply=apply,
                scope_prefix="center.",
                failures=failures,
                provider=provider,
                use_provider_encrypt=use_provider_encrypt,
            )
        )

    for route in tenant_routes:
        with tenant_session_ctx(route) as tenant_db:
            all_stats.extend(
                _process_session_tables(
                    tenant_db,
                    TENANT_ENCRYPTED_TABLES,
                    new_key=new_key,
                    legacy_keys=legacy_keys,
                    prefix=token_prefix,
                    apply=apply,
                    scope_prefix=f"tenant[{route.tenant_id}:{route.database}].",
                    failures=failures,
                    provider=provider,
                    use_provider_encrypt=use_provider_encrypt,
                )
            )

    totals = {
        "tables": len(all_stats),
        "tenant_databases_scanned": len(tenant_routes),
        "rows": sum(s.rows for s in all_stats),
        "fields_checked": sum(s.fields_checked for s in all_stats),
        "empty": sum(s.empty for s in all_stats),
        "already_new_key": sum(s.already_new_key for s in all_stats),
        "needs_reencrypt": sum(s.needs_reencrypt for s in all_stats),
        "reencrypted": sum(s.reencrypted for s in all_stats),
        "plaintext": sum(s.plaintext for s in all_stats),
        "encrypted_from_plaintext": sum(s.encrypted_from_plaintext for s in all_stats),
        "failed": sum(s.failed for s in all_stats),
    }
    return {
        "mode": "apply" if apply else "dry-run",
        "target_key_id": provider.active_key_id() if use_provider_encrypt else "v1",
        "legacy_secret_key_fallback": bool(legacy_secret_key_fallback),
        "totals": totals,
        "tables": [asdict(item) for item in all_stats],
        "failure_locations": failures,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="盘点并重加密中心库与租户库敏感字段")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="只盘点计数，不写入数据库（默认）")
    mode.add_argument("--apply", action="store_true", help="执行明文加密与旧密钥密文重加密")
    parser.add_argument(
        "--target-key-id",
        default="",
        help="目标密钥环版本 ID（如 v2；不传则使用当前 ENCRYPTION_ACTIVE_KEY_ID）",
    )
    parser.add_argument(
        "--legacy-secret-key-fallback",
        action="store_true",
        help="允许使用旧 SECRET_KEY 派生密钥解密存量 enc:v1 密文并重加密为当前激活密钥",
    )
    parser.add_argument(
        "--fail-on-plaintext",
        action="store_true",
        help="dry-run 发现未加密明文或待重加密密文时返回非零退出码",
    )
    args = parser.parse_args(argv)
    old_enc = os.environ.get("OLD_ENCRYPTION_KEY", "")
    report = run_reencryption(
        apply=bool(args.apply),
        legacy_secret_key_fallback=bool(args.legacy_secret_key_fallback),
        old_encryption_key=old_enc,
        target_key_id=(args.target_key_id or "").strip() or None,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    totals = report["totals"]
    if totals["failed"] > 0 or report["failure_locations"]:
        return 1
    if args.fail_on_plaintext and (totals["plaintext"] > 0 or totals["needs_reencrypt"] > 0):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
