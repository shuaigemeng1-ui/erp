"""店铺生命周期、授权发起、归属登记与数据范围工具。"""

from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import AppError, ErrorCode
from app.core.permissions import SCOPE_STORES
from app.core.security import encrypt_secret, utc_now
from app.modules.channels.constants import (
    CHANNEL_SHOPEE,
    CHANNEL_TIKTOK,
    CREDENTIAL_STATUS_ACTIVE,
    CREDENTIAL_STATUS_REVOKED,
    ENV_TEST,
    STORE_STATUS_CONNECTED,
    STORE_STATUS_DISCONNECTED,
    STORE_STATUS_PENDING_AUTHORIZATION,
    STORE_STATUS_REAUTH_REQUIRED,
    normalize_environment,
    normalize_external_id,
    resolve_environment,
)
from app.modules.channels.models_center import ChannelAccountRegistry
from app.modules.channels.models_tenant import Store, StoreCredential
from app.modules.channels.shopee import oauth
from app.modules.channels.shopee.client import resolve_base_url
from app.modules.channels.shopee.signature import safe_redirect_path

logger = logging.getLogger("ventasync.channels")

DEFAULT_CALLBACK_PATH = f"{settings.api_prefix}/integrations/shopee/oauth/callback"
TIKTOK_CALLBACK_PATH = f"{settings.api_prefix}/integrations/tiktok/oauth/callback"


def _svc():
    from app.modules.channels import service

    return service


@dataclass(frozen=True, slots=True)
class StoreInfo:
    """销售 / 库存模块使用的店铺最小信息（契约见 docs/architecture.md）。"""

    id: int
    channel: str
    name: str
    status: str
    region: str | None = None
    external_store_id: str = ""
    environment: str = ENV_TEST


@dataclass(frozen=True, slots=True)
class StoreSummary:
    """店铺列表展示项（不含任何明文凭据）。"""

    id: int
    channel: str
    store_code: str
    name: str
    external_name: str
    external_store_id: str
    region: str | None
    timezone: str
    status: str
    environment: str
    authorized_at: datetime | None
    last_synced_at: datetime | None
    disconnected_at: datetime | None
    last_error: str | None
    credential_status: str | None
    access_token_expires_at: datetime | None
    refresh_token_expires_at: datetime | None
    webhook_enabled: bool = False
    webhook_last_event_at: datetime | None = None


def load_store(db: Session, tenant_id: int, store_id: int) -> StoreInfo | None:
    """加载店铺最小信息；不存在或不属于该租户返回 ``None``。"""
    store = _svc().repo.get_store(db, tenant_id, store_id)
    if store is None:
        return None
    return StoreInfo(
        id=store.id,
        channel=store.channel,
        name=store.name,
        status=store.status,
        region=store.region,
        external_store_id=store.external_store_id,
        environment=store.environment,
    )


def mark_store_synced(
    db: Session, tenant_id: int, store_id: int, at: datetime | None = None
) -> None:
    """更新店铺最近同步时间（不提交事务，由调用方事务控制）。"""
    now = utc_now()
    _svc().repo.mark_store_synced(db, tenant_id, store_id, synced_at=at or now, updated_at=now)


def get_store_or_raise(db: Session, tenant_id: int, store_id: int) -> Store:
    store = _svc().repo.get_store(db, tenant_id, store_id)
    if store is None:
        raise AppError(ErrorCode.NOT_FOUND, "店铺不存在或不可见")
    return store


def _generate_store_code(db: Session, tenant_id: int, channel: str) -> str:
    prefix = "TK" if channel == CHANNEL_TIKTOK else "SP"
    for _ in range(20):
        code = f"{prefix}{secrets.token_hex(4).upper()}"
        if _svc().repo.find_store_by_code(db, tenant_id, channel, code) is None:
            return code
    raise AppError(ErrorCode.INTERNAL_ERROR, "生成店铺编码失败，请重试")


def create_store(
    db: Session,
    *,
    tenant_id: int,
    channel: str,
    name: str,
    environment: str | None = None,
    region: str | None = None,
    actor_id: int | None = None,
    request_id: str = "",
    ip: str = "",
) -> int:
    """新建店铺：只写入渠道、ERP 名称与内部编码，状态为待授权。

    真正的平台店铺 ID / 凭据在用户完成授权回调后写入；在此之前该店铺
    不参与任何同步任务（任务只处理 connected / reauth_required）。
    """
    resolved_environment = normalize_environment(environment) or resolve_environment(settings.app_env)
    channel_value, environment_value = _svc()._require_channel_environment(channel, resolved_environment)
    name_value = (name or "").strip()
    if not name_value:
        raise AppError(ErrorCode.VALIDATION_ERROR, "店铺名称不能为空")
    if len(name_value) > 128:
        raise AppError(ErrorCode.VALIDATION_ERROR, "店铺名称不能超过 128 个字符")
    region_value = (region or "").strip().upper() or None
    now = utc_now()
    from app.shared.quotas import ensure_tenant_capacity

    ensure_tenant_capacity(db, tenant_id, {"max_stores": 1})
    code = _generate_store_code(db, tenant_id, channel_value)
    store = Store(
        tenant_id=tenant_id,
        channel=channel_value,
        environment=environment_value,
        store_code=code,
        name=name_value,
        external_store_id=code,
        region=region_value,
        timezone="UTC",
        status=STORE_STATUS_PENDING_AUTHORIZATION,
        created_at=now,
        updated_at=now,
    )
    db.add(store)
    db.flush()
    _svc().record_audit(
        db,
        tenant_id=tenant_id,
        action="store.created",
        resource_type="store",
        resource_id=store.id,
        actor_id=actor_id,
        summary=f"新建店铺：{name_value}（{channel_value}，待授权）",
        payload={"channel": channel_value, "store_code": code, "status": store.status},
        request_id=request_id,
        ip=ip,
    )
    db.commit()
    return store.id


def list_store_summaries(
    db: Session,
    tenant_id: int,
    *,
    store_ids: frozenset[int] | None = None,
    offset: int = 0,
    limit: int = 20,
) -> tuple[list[StoreSummary], int]:
    """店铺分页（凭据只返回状态与过期时间，不返回 Token）。"""
    stores = _svc().repo.list_stores(db, tenant_id, store_ids=store_ids, offset=offset, limit=limit)
    total = _svc().repo.count_stores(db, tenant_id, store_ids)
    credentials = _svc().repo.list_credentials(db, tenant_id, [store.id for store in stores])
    items = [
        StoreSummary(
            id=store.id,
            channel=store.channel,
            store_code=store.store_code,
            name=store.name,
            external_name=store.external_name,
            external_store_id=store.external_store_id,
            region=store.region,
            timezone=store.timezone,
            status=store.status,
            environment=store.environment,
            authorized_at=store.authorized_at,
            last_synced_at=store.last_synced_at,
            disconnected_at=store.disconnected_at,
            last_error=store.last_error,
            credential_status=(credentials[store.id].status if store.id in credentials else None),
            access_token_expires_at=(
                credentials[store.id].access_token_expires_at if store.id in credentials else None
            ),
            refresh_token_expires_at=(
                credentials[store.id].refresh_token_expires_at if store.id in credentials else None
            ),
            webhook_enabled=bool(store.webhook_enabled),
            webhook_last_event_at=store.webhook_last_event_at,
        )
        for store in stores
    ]
    return items, total


def default_callback_url(*, channel: str = CHANNEL_SHOPEE) -> str:
    """默认授权回调地址（平台应用未显式配置 redirect_url 时使用）。"""
    if channel == CHANNEL_TIKTOK:
        if settings.tiktok_auth_redirect_url:
            return settings.tiktok_auth_redirect_url
        origin = (settings.app_origin or "").rstrip("/")
        return f"{origin}{TIKTOK_CALLBACK_PATH}"
    if settings.shopee_auth_redirect_url:
        return settings.shopee_auth_redirect_url
    origin = (settings.app_origin or "").rstrip("/")
    return f"{origin}{DEFAULT_CALLBACK_PATH}"


def start_shopee_authorization(
    center: Session,
    db: Session,
    *,
    tenant_id: int,
    member_id: int,
    store_id: int | None = None,
    environment: str | None = None,
    redirect_path: str | None = None,
    actor_id: int | None = None,
    request_id: str = "",
    ip: str = "",
) -> dict[str, Any]:
    """发起 Shopee 店铺授权，返回一次性授权会话与 ``auth_url``。"""
    store = None
    if store_id is not None:
        store = _svc().get_store_or_raise(db, tenant_id, int(store_id))
        if store.channel != CHANNEL_SHOPEE:
            raise AppError(ErrorCode.VALIDATION_ERROR, "该店铺不是 Shopee 渠道")
        if store.status not in {
            STORE_STATUS_PENDING_AUTHORIZATION,
            STORE_STATUS_REAUTH_REQUIRED,
            STORE_STATUS_CONNECTED,
        }:
            raise AppError(ErrorCode.STORE_NOT_CONNECTED, "当前店铺状态不允许发起授权")
        env = normalize_environment(environment) or store.environment
    else:
        env = normalize_environment(environment) or resolve_environment(settings.app_env)
    config = _svc().require_channel_app(center, env)
    callback_url = config.redirect_url or default_callback_url()
    if not callback_url.startswith("http"):
        raise AppError(ErrorCode.CHANNEL_APP_NOT_CONFIGURED, "平台未配置可用的 OAuth 回调地址")
    session = oauth.create_authorization_session(
        tenant_id=tenant_id,
        member_id=member_id,
        environment=env,
        redirect_path=safe_redirect_path(redirect_path, "/stores"),
        auth_base=resolve_base_url(env),
        partner_id=int(config.partner_id or 0),
        partner_key=config.partner_key,
        redirect_url=callback_url,
        store_id=store.id if store is not None else None,
        store_code=store.store_code if store is not None else "",
    )
    from app.modules.channels.authorization import issue_link
    from app.modules.channels.state import parse_signed_state

    session = issue_link(center, channel=CHANNEL_SHOPEE, payload=parse_signed_state(session["state"]))
    _svc().record_audit(
        db,
        tenant_id=tenant_id,
        action="store.authorize.started",
        resource_type="store",
        actor_id=actor_id,
        summary=f"发起 Shopee 店铺授权（{env}）",
        payload={
            "channel": CHANNEL_SHOPEE,
            "environment": env,
            "store_id": session.get("store_id"),
            "store_code": session.get("store_code"),
        },
        request_id=request_id,
        ip=ip,
    )
    db.commit()
    return {
        "auth_url": session["auth_url"],
        "expires_at": session["expires_at"],
        "environment": session["environment"],
        "store_id": session.get("store_id"),
        "store_code": session.get("store_code"),
    }


def _channel_label(channel: str) -> str:
    return "TikTok Shop" if channel == CHANNEL_TIKTOK else "Shopee"


def upsert_store_from_authorization(
    db: Session,
    *,
    tenant_id: int,
    channel: str,
    environment: str,
    external_store_id: str,
    store_name: str,
    external_name: str,
    region: str | None,
    access_token: str,
    refresh_token: str,
    access_token_expires_at: datetime | None,
    refresh_token_expires_at: datetime | None,
    member_id: int | None = None,
    shop_cipher: str | None = None,
    warehouse_id: str | None = None,
    store_id: int | None = None,
) -> int:
    """授权成功后写入店铺与加密凭据。

    ``store_id`` 存在时更新「先建店铺」记录（待授权 → 已连接），否则按平台
    店铺 ID 查找/创建，以兼容历史授权链接。
    """
    now = utc_now()
    external_id = normalize_external_id(external_store_id)
    if not external_id:
        raise AppError(ErrorCode.CHANNEL_CALLBACK_UNKNOWN, "店铺ID为空")
    store: Store | None = None
    if store_id is not None:
        store = _svc().repo.get_store(db, tenant_id, int(store_id))
        if store is None or store.channel != channel:
            raise AppError(ErrorCode.CHANNEL_CALLBACK_UNKNOWN, "待授权店铺不存在或渠道不匹配")
        existing = _svc().repo.find_store_by_external(db, tenant_id, channel, external_id)
        if existing is not None and existing.id != store.id:
            raise AppError(ErrorCode.CHANNEL_CALLBACK_UNKNOWN, "该平台店铺已绑定其他 ERP 店铺")
        if store.status != STORE_STATUS_PENDING_AUTHORIZATION and store.external_store_id != external_id:
            raise AppError(ErrorCode.CONFLICT, "已连接店铺不能更换平台身份，请新建店铺")
        store.store_code = store.store_code or _generate_store_code(db, tenant_id, channel)
        store.external_store_id = external_id
        store.external_name = external_name or store.external_name
        store.environment = environment
        store.region = region or store.region
        store.status = STORE_STATUS_CONNECTED
        store.authorized_at = now
        store.disconnected_at = None
        store.last_error = None
        store.updated_at = now
    else:
        store = _svc().repo.find_store_by_external(db, tenant_id, channel, external_id)
        if store is None:
            from app.shared.quotas import ensure_tenant_capacity

            ensure_tenant_capacity(db, tenant_id, {"max_stores": 1})
            store = Store(
                tenant_id=tenant_id,
                channel=channel,
                environment=environment,
                store_code=_generate_store_code(db, tenant_id, channel),
                name=store_name or f"{_channel_label(channel)} 店铺 {external_id}",
                external_name=external_name or store_name,
                external_store_id=external_id,
                region=region,
                timezone="UTC",
                status=STORE_STATUS_CONNECTED,
                authorized_at=now,
                created_at=now,
                updated_at=now,
            )
            db.add(store)
            db.flush()
        else:
            store.store_code = store.store_code or _generate_store_code(db, tenant_id, channel)
            store.environment = environment
            store.name = store_name or store.name
            store.external_name = external_name or store.external_name
            store.region = region or store.region
            store.status = STORE_STATUS_CONNECTED
            store.authorized_at = now
            store.disconnected_at = None
            store.last_error = None
            store.updated_at = now
    if warehouse_id:
        store.warehouse_id = str(warehouse_id)[:64]
    credential = _svc().repo.get_credential(db, tenant_id, store.id)
    if credential is None:
        credential = StoreCredential(
            tenant_id=tenant_id,
            store_id=store.id,
            created_at=now,
            updated_at=now,
        )
        db.add(credential)
    credential.access_token_cipher = encrypt_secret(access_token or "")
    credential.refresh_token_cipher = encrypt_secret(refresh_token or "")
    credential.access_token_expires_at = access_token_expires_at
    credential.refresh_token_expires_at = refresh_token_expires_at
    credential.status = CREDENTIAL_STATUS_ACTIVE
    credential.refreshed_at = now
    credential.last_error = None
    credential.updated_at = now
    if shop_cipher is not None:
        credential.shop_cipher_cipher = encrypt_secret(shop_cipher or "")
    db.flush()
    logger.info(
        "店铺授权写入：tenant=%s store=%s channel=%s environment=%s operator=%s",
        tenant_id,
        store.id,
        channel,
        environment,
        member_id,
    )
    return store.id


def claim_store_registry(
    center: Session,
    *,
    channel: str,
    environment: str,
    external_account_id: str,
    tenant_id: int,
    store_id: int,
) -> int:
    """在中心库登记外部店铺归属；同一环境同一店铺已被其他租户占用时抛冲突。"""
    external_id = normalize_external_id(external_account_id)
    entry = center.execute(
        select(ChannelAccountRegistry)
        .where(
            ChannelAccountRegistry.channel == channel,
            ChannelAccountRegistry.environment == environment,
            ChannelAccountRegistry.external_account_id == external_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    now = utc_now()
    if entry is not None:
        if entry.status in {"bound", "reserved"} and entry.tenant_id not in (None, tenant_id):
            raise AppError(
                ErrorCode.STORE_ALREADY_BOUND,
                "该 Shopee 店铺已归属其他租户，请先在原租户断开授权",
            )
        entry.tenant_id = tenant_id
        entry.store_id = store_id
        entry.status = "bound"
        entry.bound_at = now
        entry.released_at = None
        entry.updated_at = now
        center.flush()
        return entry.id
    entry = ChannelAccountRegistry(
        channel=channel,
        environment=environment,
        external_account_id=external_id,
        tenant_id=tenant_id,
        store_id=store_id,
        status="bound",
        bound_at=now,
        created_at=now,
        updated_at=now,
    )
    center.add(entry)
    center.flush()
    return entry.id


def release_store_registry(
    center: Session, *, channel: str, tenant_id: int, store_id: int
) -> None:
    """断开授权时释放外部店铺归属（保留行用于追溯）。"""
    entry = _svc().repo.get_registry_for_store(center, channel, tenant_id, store_id)
    if entry is None:
        return
    entry.status = "released"
    entry.released_at = utc_now()
    entry.updated_at = utc_now()
    center.flush()


def disconnect_store(
    center: Session,
    db: Session,
    *,
    tenant_id: int,
    store_id: int,
    actor_id: int | None = None,
    request_id: str = "",
    ip: str = "",
) -> dict[str, Any]:
    """断开店铺授权：先在中心库登记待补偿操作，再提交租户库解绑，最后释放归属登记。"""
    from app.shared.cross_db_ops import (
        OP_RELEASE_STORE_REGISTRY,
        complete_cross_db_op,
        enqueue_cross_db_op,
    )

    store = _svc().get_store_or_raise(db, tenant_id, store_id)
    channel = store.channel
    external_store_id = store.external_store_id
    op = enqueue_cross_db_op(
        center,
        op_type=OP_RELEASE_STORE_REGISTRY,
        tenant_id=tenant_id,
        resource_key=f"disconnect:{tenant_id}:{store_id}",
        payload_json={
            "channel": channel,
            "store_id": int(store_id),
            "external_account_id": external_store_id or "",
        },
    )
    op_id = int(op.id)
    center.commit()

    now = utc_now()
    try:
        store.status = STORE_STATUS_DISCONNECTED
        store.disconnected_at = now
        store.last_error = None
        store.updated_at = now
        credential = _svc().repo.get_credential(db, tenant_id, store_id)
        if credential is not None:
            credential.access_token_cipher = ""
            credential.refresh_token_cipher = ""
            credential.access_token_expires_at = None
            credential.refresh_token_expires_at = None
            credential.status = CREDENTIAL_STATUS_REVOKED
            credential.last_error = None
            credential.updated_at = now
        store.webhook_enabled = False
        _svc().repo.disable_tiktok_webhook_subscriptions(
            db, tenant_id, store_id, last_error="store disconnected"
        )
        _svc().record_audit(
            db,
            tenant_id=tenant_id,
            action="store.disconnected",
            resource_type="store",
            resource_id=store.id,
            actor_id=actor_id,
            summary="断开店铺授权",
            payload={"channel": channel, "external_store_id": external_store_id},
            request_id=request_id,
            ip=ip,
        )
        db.commit()
    except Exception:
        db.rollback()
        complete_cross_db_op(center, op_id)
        center.commit()
        raise

    try:
        _svc().unregister_gateway_webhook_shop(store)
    except Exception:  # noqa: BLE001 - gateway cleanup must not block disconnect
        logger.warning("Gateway Webhook 店铺解绑失败：tenant=%s store=%s", tenant_id, store_id)

    try:
        release_store_registry(center, channel=channel, tenant_id=tenant_id, store_id=store_id)
        complete_cross_db_op(center, op_id)
        center.commit()
    except Exception:  # noqa: BLE001 - 租户库已断开，中心库归属释放由 5 分钟补偿器重试
        center.rollback()
        logger.warning(
            "断开店铺后释放中心库归属失败，已交由后台补偿重试：tenant=%s store=%s",
            tenant_id,
            store_id,
            exc_info=True,
        )
    return {"store_id": store.id, "status": store.status}


def allowed_store_ids(
    effective: Any, permission: str = "store.read"
) -> frozenset[int] | None:
    """从 ``EffectivePermissions`` 计算店铺范围：``None`` 表示全部，空集表示无授权。"""
    if effective is None or not hasattr(effective, "allowed_ids"):
        return frozenset()
    return effective.allowed_ids(permission, SCOPE_STORES)


def store_in_scope(store_id: int, allowed: frozenset[int] | None) -> bool:
    """判断店铺是否在数据范围内（``None`` 表示全部）。"""
    return allowed is None or int(store_id) in allowed
