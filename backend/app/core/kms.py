"""多版本密钥环与可插拔 KMS 加密提供器（兼容 ``enc:v1:`` 与多版本 ``enc:v2:<kid>:``）。

设计原则：
1. **向后兼容**：默认 ``active_key_id == "v1"`` 时，输出沿用历史 ``enc:v1:<base64>``，
   与既有凭据、单元测试及零停机滚动升级完全兼容。
2. **动态配置读取**：``LocalKeyringProvider`` 与 ``get_key_provider()`` 在每次加解密时
   实时读取 ``settings``（不跨调用缓存密钥），确保测试 ``monkeypatch`` 与热重载安全。
3. **无停机轮换**：新增 ``ENCRYPTION_KEYRING_JSON={"v2":"..."}`` 并切换
   ``ENCRYPTION_ACTIVE_KEY_ID=v2`` 后，新密文写入 ``enc:v2:v2:...``，旧 ``enc:v1:`` 与
   历史 ``enc:v2:<old_kid>:`` 仍可平滑解密，配合 ``rotate-keys`` 命令后台重加密迁移。
4. **外部 HTTP KMS 适配**：``KMS_PROVIDER=http`` 时通过 ``/encrypt`` 与 ``/decrypt``
   委托外部 KMS 托管加密，格式为 ``enc:kms:<kid>:<ciphertext>``，并保留本地密文回退解密。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from typing import Any, Protocol

import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import settings

_NONCE_BYTES = 12
_V2_PREFIX = "enc:v2:"
_KMS_PREFIX = "enc:kms:"


class KeyProvider(Protocol):
    def active_key_id(self) -> str: ...
    def encrypt(self, plaintext: str | None) -> str: ...
    def decrypt(self, stored: str | None) -> str: ...
    def needs_rotation(self, stored: str | None) -> bool: ...


def derive_aes256_key(raw_secret: str) -> bytes:
    """将任意密钥串规范化为 32 字节 AES-256 密钥（与 ``settings.derived_encryption_key`` 一致）。"""
    secret = (raw_secret or "").strip()
    if not secret:
        raise ValueError("密钥材料不能为空")
    try:
        decoded = base64.urlsafe_b64decode(secret.encode("ascii"))
        if len(decoded) == 32:
            return decoded
    except Exception:  # noqa: BLE001 - 非 base64 字符串直接走 SHA-256 摘要派生
        pass
    return hashlib.sha256(secret.encode("utf-8")).digest()


def _parse_keyring_json(raw_json: str) -> dict[str, bytes]:
    raw = (raw_json or "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"ENCRYPTION_KEYRING_JSON 不是合法 JSON：{exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("ENCRYPTION_KEYRING_JSON 必须是 {\"key_id\": \"secret\"} 对象")
    ring: dict[str, bytes] = {}
    for key_id, secret in parsed.items():
        kid = str(key_id or "").strip()
        if not kid or ":" in kid:
            raise ValueError(f"密钥版本 ID 不合法：{key_id!r}")
        ring[kid] = derive_aes256_key(str(secret or ""))
    return ring


def _load_local_keyring() -> dict[str, bytes]:
    ring = _parse_keyring_json(settings.encryption_keyring_json)
    ring.setdefault("v1", settings.derived_encryption_key)
    return ring


def _aes_gcm_encrypt(plaintext: str, key: bytes) -> str:
    nonce = os.urandom(_NONCE_BYTES)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), None)
    return base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")


def _aes_gcm_decrypt(b64_payload: str, key: bytes) -> str:
    raw = base64.urlsafe_b64decode(b64_payload.encode("ascii"))
    if len(raw) <= _NONCE_BYTES:
        raise ValueError("密文长度不合法")
    nonce, ciphertext = raw[:_NONCE_BYTES], raw[_NONCE_BYTES:]
    return AESGCM(key).decrypt(nonce, ciphertext, None).decode("utf-8")


def _split_v2_token(stored: str) -> tuple[str, str]:
    body = stored[len(_V2_PREFIX) :]
    kid, sep, payload = body.partition(":")
    if not sep or not kid or not payload:
        raise ValueError("enc:v2 密文格式不合法")
    return kid, payload


def _split_kms_token(stored: str) -> tuple[str, str]:
    body = stored[len(_KMS_PREFIX) :]
    kid, sep, payload = body.partition(":")
    if not sep or not kid or not payload:
        raise ValueError("enc:kms 密文格式不合法")
    return kid, payload


class LocalKeyringProvider:
    """基于本地多版本密钥环（``v1`` 主密钥 + ``ENCRYPTION_KEYRING_JSON``）的加解密提供器。"""

    def __init__(self, *, active_key_id_override: str | None = None) -> None:
        self._active_key_id_override = (
            active_key_id_override.strip() if active_key_id_override else None
        )

    def active_key_id(self) -> str:
        kid = self._active_key_id_override or (settings.encryption_active_key_id or "v1").strip()
        return kid or "v1"

    def _keyring(self) -> dict[str, bytes]:
        return _load_local_keyring()

    def encrypt(self, plaintext: str | None) -> str:
        if plaintext is None or plaintext == "":
            return ""
        ring = self._keyring()
        kid = self.active_key_id()
        key = ring.get(kid)
        if key is None:
            raise ValueError(f"当前激活密钥 {kid!r} 未在 ENCRYPTION_KEYRING_JSON 中配置")
        payload = _aes_gcm_encrypt(plaintext, key)
        if kid == "v1":
            return f"{settings.token_encryption_prefix}{payload}"
        return f"{_V2_PREFIX}{kid}:{payload}"

    def decrypt(self, stored: str | None) -> str:
        if not stored:
            return ""
        ring = self._keyring()
        v1_prefix = settings.token_encryption_prefix

        if stored.startswith(_V2_PREFIX):
            kid, payload = _split_v2_token(stored)
            key = ring.get(kid)
            if key is None:
                raise ValueError(f"未知密文密钥版本：{kid!r}")
            return _aes_gcm_decrypt(payload, key)

        if stored.startswith(v1_prefix):
            payload = stored[len(v1_prefix) :]
            candidates: list[bytes] = [ring["v1"]]
            for candidate_kid, candidate_key in ring.items():
                if candidate_kid != "v1":
                    candidates.append(candidate_key)
            last_error: Exception | None = None
            for key in candidates:
                try:
                    return _aes_gcm_decrypt(payload, key)
                except Exception as exc:  # noqa: BLE001
                    last_error = exc
            assert last_error is not None
            raise last_error

        if settings.is_production:
            raise ValueError(
                "生产环境禁止读取无前缀明文凭据，请先运行 reencrypt_secrets.py 完成重加密"
            )
        return stored

    def needs_rotation(self, stored: str | None) -> bool:
        if not stored:
            return False
        kid = self.active_key_id()
        if stored.startswith(_V2_PREFIX):
            token_kid, _ = _split_v2_token(stored)
            return token_kid != kid
        if stored.startswith(settings.token_encryption_prefix):
            return kid != "v1"
        if stored.startswith(_KMS_PREFIX):
            return True
        return True


class HttpKmsProvider:
    """通过 HTTP KMS 服务完成数据密钥加解密（保留本地密文降级解密能力）。"""

    def __init__(
        self,
        *,
        endpoint: str | None = None,
        token: str | None = None,
        active_key_id_override: str | None = None,
        timeout_seconds: float | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._endpoint = (endpoint if endpoint is not None else settings.kms_http_endpoint).rstrip("/")
        self._token = token if token is not None else settings.kms_http_token
        self._active_override = active_key_id_override
        self._timeout = float(
            timeout_seconds if timeout_seconds is not None else settings.kms_http_timeout_seconds
        )
        self._http_client = http_client
        self._local = LocalKeyringProvider(active_key_id_override=active_key_id_override)

    def active_key_id(self) -> str:
        kid = self._active_override or (settings.encryption_active_key_id or "v1").strip()
        return kid or "v1"

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        if not self._endpoint:
            raise ValueError("KMS_PROVIDER=http 时必须配置 KMS_HTTP_ENDPOINT")
        url = f"{self._endpoint}{path}"
        if self._http_client is not None:
            resp = self._http_client.post(url, json=body, headers=self._headers())
        else:
            with httpx.Client(timeout=self._timeout) as client:
                resp = client.post(url, json=body, headers=self._headers())
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict):
            raise ValueError("HTTP KMS 响应格式非 JSON 对象")
        return data

    def encrypt(self, plaintext: str | None) -> str:
        if plaintext is None or plaintext == "":
            return ""
        kid = self.active_key_id()
        data = self._post("/encrypt", {"key_id": kid, "plaintext": plaintext})
        returned_kid = str(data.get("key_id") or kid).strip()
        ciphertext = str(data.get("ciphertext") or "").strip()
        if not ciphertext:
            raise ValueError("HTTP KMS /encrypt 未返回 ciphertext")
        return f"{_KMS_PREFIX}{returned_kid}:{ciphertext}"

    def decrypt(self, stored: str | None) -> str:
        if not stored:
            return ""
        if stored.startswith(_KMS_PREFIX):
            kid, ciphertext = _split_kms_token(stored)
            data = self._post("/decrypt", {"key_id": kid, "ciphertext": ciphertext})
            plaintext = data.get("plaintext")
            if not isinstance(plaintext, str):
                raise ValueError("HTTP KMS /decrypt 未返回 plaintext 字符串")
            return plaintext
        return self._local.decrypt(stored)

    def needs_rotation(self, stored: str | None) -> bool:
        if not stored:
            return False
        if stored.startswith(_KMS_PREFIX):
            kid, _ = _split_kms_token(stored)
            return kid != self.active_key_id()
        return True


def get_key_provider(*, active_key_id_override: str | None = None) -> KeyProvider:
    """按当前运行配置返回 KMS 提供器实例（实时读取 settings）。"""
    if settings.kms_provider == "http":
        return HttpKmsProvider(active_key_id_override=active_key_id_override)
    return LocalKeyringProvider(active_key_id_override=active_key_id_override)


__all__ = [
    "HttpKmsProvider",
    "KeyProvider",
    "LocalKeyringProvider",
    "derive_aes256_key",
    "get_key_provider",
]
