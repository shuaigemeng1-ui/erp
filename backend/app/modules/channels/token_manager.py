"""店铺访问令牌解密、校验、刷新与平台客户端构造。"""

from __future__ import annotations

import logging
from datetime import timedelta

from sqlalchemy.orm import Session

from app.core.errors import AppError, ErrorCode
from app.core.redis import acquire_lock, release_lock
from app.core.security import decrypt_secret, encrypt_secret, utc_now
from app.modules.channels.constants import (
    CHANNEL_SHOPEE,
    CHANNEL_TIKTOK,
    CREDENTIAL_STATUS_ACTIVE,
    CREDENTIAL_STATUS_INVALID,
    CREDENTIAL_STATUS_REVOKED,
    STORE_STATUS_CONNECTED,
    STORE_STATUS_DISCONNECTED,
    STORE_STATUS_REAUTH_REQUIRED,
    TOKEN_REFRESH_SKEW_SECONDS,
)
from app.modules.channels.models_tenant import Store, StoreCredential
from app.modules.channels.shopee import oauth
from app.modules.channels.shopee.client import (
    ShopeeApiError,
    ShopeeClient,
    build_client_for_environment,
    is_auth_invalid_error_code,
)
from app.modules.channels.shopee.signature import is_expired
from app.modules.channels.tiktok.client import (
    TikTokApiError,
    TikTokClient,
)
from app.modules.channels.tiktok.client import (
    normalize_token_payload as normalize_tiktok_token,
)
from app.modules.channels.tiktok.client import (
    token_expiry_times as tiktok_token_expiry_times,
)

logger = logging.getLogger("ventasync.channels")

TOKEN_REFRESH_LOCK_TTL_SECONDS = 120


def _svc():
    from app.modules.channels import service

    return service


def _decrypt_tokens(credential: StoreCredential | None) -> tuple[str, str]:
    if credential is None:
        return "", ""
    access_token = ""
    refresh_token = ""
    if credential.access_token_cipher:
        try:
            access_token = decrypt_secret(credential.access_token_cipher)
        except Exception:  # noqa: BLE001
            logger.warning("店铺 access_token 解密失败：store=%s", credential.store_id)
    if credential.refresh_token_cipher:
        try:
            refresh_token = decrypt_secret(credential.refresh_token_cipher)
        except Exception:  # noqa: BLE001
            logger.warning("店铺 refresh_token 解密失败：store=%s", credential.store_id)
    return access_token, refresh_token


def _token_is_usable(credential: StoreCredential, access_token: str) -> bool:
    if not access_token or credential.status != CREDENTIAL_STATUS_ACTIVE:
        return False
    return not is_expired(
        credential.access_token_expires_at, utc_now(), TOKEN_REFRESH_SKEW_SECONDS
    )


def mark_store_reauth_required(
    db: Session, tenant_id: int, store_id: int, reason: str
) -> None:
    """凭据失效：标记需要重新授权并暂停依赖该凭据的任务。"""
    now = utc_now()
    store = _svc().repo.get_store(db, tenant_id, store_id)
    if store is not None and store.status != STORE_STATUS_DISCONNECTED:
        store.status = STORE_STATUS_REAUTH_REQUIRED
        store.last_error = (reason or "凭据失效，请重新授权")[:500]
        store.updated_at = now
    credential = _svc().repo.get_credential(db, tenant_id, store_id)
    if credential is not None and credential.status != CREDENTIAL_STATUS_REVOKED:
        credential.status = CREDENTIAL_STATUS_INVALID
        credential.last_error = (reason or "凭据失效，请重新授权")[:500]
        credential.updated_at = now
    logger.warning("店铺凭据失效，标记重新授权：tenant=%s store=%s", tenant_id, store_id)


def raise_store_api_error(
    db: Session, tenant_id: int, store_id: int, exc: ShopeeApiError
) -> None:
    """统一处理店铺接口错误：鉴权失效标记重新授权，其余原样抛出（由任务决定重试）。"""
    if is_auth_invalid_error_code(exc.error_code) or exc.status_code == 401:
        _svc().mark_store_reauth_required(
            db, tenant_id, store_id, f"平台鉴权失败：{exc.error_code or 'unauthorized'}"
        )
        db.commit()
        raise AppError(ErrorCode.STORE_REAUTH_REQUIRED, "店铺凭据已失效，请重新授权") from exc
    raise exc


def ensure_access_token(
    center: Session,
    db: Session,
    tenant_id: int,
    store_id: int,
    *,
    force: bool = False,
) -> str:
    """确保店铺有可用 access token；必要时串行刷新（失败的店铺标记重新授权）。

    刷新成功后提交事务，避免调用方只读场景丢失新令牌。
    """
    svc = _svc()
    store = svc.get_store_or_raise(db, tenant_id, store_id)
    if store.status == STORE_STATUS_DISCONNECTED:
        raise AppError(ErrorCode.STORE_NOT_CONNECTED)
    credential = svc.repo.get_credential(db, tenant_id, store_id)
    access_token, refresh_token = svc._decrypt_tokens(credential)
    if (
        not force
        and credential is not None
        and svc._token_is_usable(credential, access_token)
        and store.status == STORE_STATUS_CONNECTED
    ):
        return access_token

    lock_name = f"shopee:token:{tenant_id}:{store_id}"
    from app.modules.channels import gateway_relay

    gateway_lock = gateway_relay.acquire_refresh_lock(
        tenant_id=tenant_id,
        store_id=store_id,
        channel=CHANNEL_SHOPEE,
        ttl_seconds=TOKEN_REFRESH_LOCK_TTL_SECONDS,
    )
    lock_token = None
    if gateway_lock == "busy":
        # 网关显示其他执行者正在刷新：重新读取，避免重复刷新
        credential = svc.repo.get_credential(db, tenant_id, store_id)
        access_token, _ = svc._decrypt_tokens(credential)
        if credential is not None and svc._token_is_usable(credential, access_token):
            return access_token
        raise AppError(ErrorCode.JOB_IN_PROGRESS, "店铺令牌正在刷新，请稍后重试")
    if gateway_lock is None:
        try:
            lock_token = acquire_lock(lock_name, ttl_seconds=TOKEN_REFRESH_LOCK_TTL_SECONDS)
        except Exception as exc:  # noqa: BLE001 - 缓存不可用统一转 503
            raise AppError(ErrorCode.SERVICE_UNAVAILABLE, "缓存服务不可用") from exc
        if lock_token is None:
            # 其他任务正在刷新：重新读取一次，避免重复刷新
            credential = svc.repo.get_credential(db, tenant_id, store_id)
            access_token, _ = svc._decrypt_tokens(credential)
            if credential is not None and svc._token_is_usable(credential, access_token):
                return access_token
            raise AppError(ErrorCode.JOB_IN_PROGRESS, "店铺令牌正在刷新，请稍后重试")
    try:
        credential = svc.repo.get_credential(db, tenant_id, store_id)
        access_token, refresh_token = svc._decrypt_tokens(credential)
        if not force and credential is not None and svc._token_is_usable(credential, access_token):
            return access_token
        config = svc.require_channel_app(center, store.environment)
        if not refresh_token:
            svc.mark_store_reauth_required(db, tenant_id, store_id, "刷新令牌缺失")
            db.commit()
            raise AppError(ErrorCode.STORE_REAUTH_REQUIRED)
        client = build_client_for_environment(
            environment=store.environment,
            partner_id=int(config.partner_id or 0),
            partner_key=config.partner_key,
            access_token=access_token,
            shop_id=store.external_store_id,
        )
        try:
            raw = client.refresh_access_token(refresh_token)
        finally:
            client.close()
        token = oauth.normalize_token_payload(raw)
        if not token["access_token"]:
            svc.mark_store_reauth_required(db, tenant_id, store_id, "刷新令牌未返回访问令牌")
            db.commit()
            raise AppError(ErrorCode.STORE_REAUTH_REQUIRED)
        access_expires, refresh_expires = oauth.token_expiry_times(token)
        credential = svc.repo.get_credential(db, tenant_id, store_id)
        if credential is None:  # pragma: no cover - 授权写入保证存在
            raise AppError(ErrorCode.STORE_NOT_CONNECTED)
        credential.access_token_cipher = encrypt_secret(token["access_token"])
        if token["refresh_token"]:
            credential.refresh_token_cipher = encrypt_secret(token["refresh_token"])
        credential.access_token_expires_at = access_expires
        credential.refresh_token_expires_at = refresh_expires
        credential.status = CREDENTIAL_STATUS_ACTIVE
        credential.refreshed_at = utc_now()
        credential.last_error = None
        credential.updated_at = utc_now()
        store.status = STORE_STATUS_CONNECTED
        store.last_error = None
        store.updated_at = utc_now()
        db.commit()
        logger.info("店铺令牌刷新成功：tenant=%s store=%s", tenant_id, store_id)
        return token["access_token"]
    except ShopeeApiError as exc:
        if exc.transient:
            raise AppError(ErrorCode.SERVICE_UNAVAILABLE, "Shopee 接口暂不可用，请稍后重试") from exc
        reason = f"刷新令牌失败：{exc.error_code or 'invalid_token'}"
        svc.mark_store_reauth_required(db, tenant_id, store_id, reason)
        db.commit()
        raise AppError(ErrorCode.STORE_REAUTH_REQUIRED, "店铺凭据已失效，请重新授权") from exc
    finally:
        if gateway_lock is not None:
            gateway_lock.release()
        else:
            try:
                release_lock(lock_name, lock_token)
            except Exception:  # noqa: BLE001 - 释放锁失败不影响业务结果
                logger.warning("释放店铺令牌刷新锁失败：%s", lock_name)


def refresh_store_token(
    center: Session, db: Session, tenant_id: int, store_id: int
) -> str:
    """强制刷新店铺令牌（凭据刷新任务 / 管理操作）。"""
    return _svc().ensure_access_token(center, db, tenant_id, store_id, force=True)


def build_store_client(
    center: Session,
    db: Session,
    tenant_id: int,
    store: Store,
    *,
    force_refresh: bool = False,
) -> ShopeeClient:
    """用店铺凭据构造 Shopee 客户端（凭据已解密、只存在内存）。"""
    svc = _svc()
    token = svc.ensure_access_token(center, db, tenant_id, store.id, force=force_refresh)
    config = svc.require_channel_app(center, store.environment)
    return build_client_for_environment(
        environment=store.environment,
        partner_id=int(config.partner_id or 0),
        partner_key=config.partner_key,
        access_token=token,
        shop_id=store.external_store_id,
    )


def _decrypt_shop_cipher(credential: StoreCredential | None) -> str:
    if credential is None or not credential.shop_cipher_cipher:
        return ""
    try:
        return decrypt_secret(credential.shop_cipher_cipher)
    except Exception:  # noqa: BLE001
        logger.warning("店铺 shop_cipher 解密失败")
        return ""


def _tiktok_error(exc: TikTokApiError) -> AppError:
    if exc.transient:
        return AppError(ErrorCode.SERVICE_UNAVAILABLE, "TikTok 接口暂不可用，请稍后重试")
    return AppError(ErrorCode.STORE_REAUTH_REQUIRED, "TikTok 授权已失效，请重新授权")


def build_tiktok_client(
    center: Session,
    db: Session,
    tenant_id: int,
    store: Store,
    *,
    force_refresh: bool = False,
) -> TikTokClient:
    """构造 TikTok 客户端：凭据已解密，必要时自动刷新 access token。"""
    svc = _svc()
    credential = svc.repo.get_credential(db, tenant_id, store.id)
    access_token, refresh_token = svc._decrypt_tokens(credential)
    config = svc.require_channel_app(center, store.environment, channel=CHANNEL_TIKTOK)
    shop_cipher = _decrypt_shop_cipher(credential)

    def make_client(token: str) -> TikTokClient:
        return TikTokClient(
            app_key=config.app_key,
            app_secret=config.app_secret,
            access_token=token,
            shop_cipher=shop_cipher,
        )

    if not force_refresh and credential is not None and svc._token_is_usable(credential, access_token):
        return make_client(access_token)
    from app.modules.channels import gateway_relay

    gateway_enabled = gateway_relay.refresh_lock_enabled()
    gateway_lock = (
        gateway_relay.acquire_refresh_lock(
            tenant_id=tenant_id,
            store_id=store.id,
            channel=CHANNEL_TIKTOK,
            ttl_seconds=TOKEN_REFRESH_LOCK_TTL_SECONDS,
        )
        if gateway_enabled
        else None
    )
    local_lock = None
    lock_name = f"tiktok:token:{tenant_id}:{store.id}"
    if gateway_lock == "busy":
        credential = svc.repo.get_credential(db, tenant_id, store.id)
        access_token, _refresh = svc._decrypt_tokens(credential)
        if credential is not None and svc._token_is_usable(credential, access_token):
            return make_client(access_token)
        raise AppError(ErrorCode.JOB_IN_PROGRESS, "店铺令牌正在刷新，请稍后重试")
    if gateway_lock is None and gateway_enabled:
        try:
            local_lock = acquire_lock(lock_name, ttl_seconds=TOKEN_REFRESH_LOCK_TTL_SECONDS)
        except Exception as exc:  # noqa: BLE001 - 缓存不可用统一转 503
            raise AppError(ErrorCode.SERVICE_UNAVAILABLE, "缓存服务不可用") from exc
        if local_lock is None:
            credential = svc.repo.get_credential(db, tenant_id, store.id)
            access_token, _refresh = svc._decrypt_tokens(credential)
            if credential is not None and svc._token_is_usable(credential, access_token):
                return make_client(access_token)
            raise AppError(ErrorCode.JOB_IN_PROGRESS, "店铺令牌正在刷新，请稍后重试")
    try:
        credential = svc.repo.get_credential(db, tenant_id, store.id)
        access_token, refresh_token = svc._decrypt_tokens(credential)
        if not force_refresh and credential is not None and svc._token_is_usable(credential, access_token):
            return make_client(access_token)
        if not refresh_token:
            svc.mark_store_reauth_required(db, tenant_id, store.id, "刷新令牌缺失")
            db.commit()
            raise AppError(ErrorCode.STORE_REAUTH_REQUIRED)
        refresh_client = TikTokClient(
            app_key=config.app_key,
            app_secret=config.app_secret,
            access_token=access_token,
            shop_cipher=shop_cipher,
        )
        try:
            raw = refresh_client.refresh_token(refresh_token)
        except TikTokApiError as exc:
            raise _tiktok_error(exc) from exc
        finally:
            refresh_client.close()
        token = normalize_tiktok_token(raw)
        if not token["access_token"]:
            svc.mark_store_reauth_required(db, tenant_id, store.id, "刷新令牌未返回访问令牌")
            db.commit()
            raise AppError(ErrorCode.STORE_REAUTH_REQUIRED)
        credential = svc.repo.get_credential(db, tenant_id, store.id)
        if credential is None:  # pragma: no cover
            raise AppError(ErrorCode.STORE_NOT_CONNECTED)
        access_expires, refresh_expires = tiktok_token_expiry_times(token)
        credential.access_token_cipher = encrypt_secret(token["access_token"])
        if token["refresh_token"]:
            credential.refresh_token_cipher = encrypt_secret(token["refresh_token"])
        credential.access_token_expires_at = access_expires
        credential.refresh_token_expires_at = refresh_expires
        credential.status = CREDENTIAL_STATUS_ACTIVE
        credential.refreshed_at = utc_now()
        credential.last_error = None
        db.commit()
        return make_client(token["access_token"])
    finally:
        if isinstance(gateway_lock, gateway_relay.GatewayRefreshLock):
            gateway_lock.release()
        elif local_lock:
            try:
                release_lock(lock_name, local_lock)
            except Exception:  # noqa: BLE001 - 释放锁失败不影响业务结果
                logger.warning("释放 TikTok 令牌刷新锁失败：%s", lock_name)


def list_refresh_targets(
    db: Session, tenant_id: int, *, within_seconds: int = TOKEN_REFRESH_SKEW_SECONDS
) -> list[int]:
    """返回访问令牌即将过期的店铺 ID，供刷新任务按店铺串行处理。"""
    before = utc_now() + timedelta(seconds=max(0, int(within_seconds)))
    credentials = _svc().repo.list_credentials_need_refresh(db, tenant_id, before=before)
    return [row.store_id for row in credentials]
