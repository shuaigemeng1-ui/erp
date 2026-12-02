"""渠道平台应用配置、租户状态校验与审计记录。"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import AppError, ErrorCode
from app.core.security import decrypt_secret, encrypt_secret, utc_now
from app.modules.channels.constants import (
    CHANNEL_SHOPEE,
    CHANNEL_TIKTOK,
    SUPPORTED_CHANNELS,
    normalize_environment,
)
from app.modules.channels.models_center import PlatformChannelApp

logger = logging.getLogger("ventasync.channels")


def _svc():
    from app.modules.channels import service

    return service


@dataclass(frozen=True, slots=True)
class ChannelAppConfig:
    """平台渠道应用配置（含解密后的密钥，仅服务端内部使用）。"""

    channel: str
    environment: str
    partner_id: int | None
    partner_key: str
    partner_secret: str
    redirect_url: str
    status: str
    updated_at: datetime | None = None
    # TikTok Shop 使用 App Key / App Secret；Shopee 使用 partner_* 字段
    app_id: str = ""
    region: str = "ROW"
    app_key: str = ""
    app_secret: str = ""

    @property
    def configured(self) -> bool:
        if self.status != "active":
            return False
        if self.channel == CHANNEL_TIKTOK:
            return bool(self.app_id and self.app_key and self.app_secret)
        return bool(self.partner_id and self.partner_key)


def record_audit(
    db: Session,
    *,
    tenant_id: int,
    action: str,
    resource_type: str,
    resource_id: int | None = None,
    actor_id: int | None = None,
    summary: str = "",
    payload: dict[str, Any] | None = None,
    request_id: str = "",
    ip: str = "",
) -> None:
    """写租户审计（延迟 import，identity 未实现时只记录日志，不阻断业务）。"""
    try:
        from app.modules.audit.service import record as audit_record
    except ImportError:  # pragma: no cover - 模块按计划一定存在
        logger.warning("audit 模块未就绪，跳过审计：%s", action)
        return
    try:
        audit_record(
            db,
            tenant_id=tenant_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            actor_id=actor_id,
            summary=summary,
            payload=payload,
            request_id=request_id,
            ip=ip,
        )
    except NotImplementedError:
        logger.warning("audit.service.record 尚未实现，跳过审计：%s", action)
    except ImportError:  # pragma: no cover
        logger.warning("audit 模块不可导入，跳过审计：%s", action)


def load_tenant_status(center: Session, tenant_id: int) -> str | None:
    """读取中心库租户状态（授权回调 / 推送不依赖用户会话，需自行核对租户状态）。"""
    try:
        row = center.execute(
            text("SELECT status FROM tenants WHERE id = :tenant_id"),
            {"tenant_id": tenant_id},
        ).first()
    except SQLAlchemyError:  # pragma: no cover - 中心库表未就绪
        logger.warning("读取租户状态失败：tenant=%s", tenant_id)
        return None
    return str(row[0]) if row is not None else None


def ensure_tenant_active(center: Session, tenant_id: int) -> None:
    """回调 / 任务入口校验租户可用状态（暂停或未激活直接拒绝）。"""
    status = _svc().load_tenant_status(center, tenant_id)
    if status is None:
        raise AppError(ErrorCode.TENANT_NOT_FOUND)
    if status == "suspended":
        raise AppError(ErrorCode.TENANT_SUSPENDED)
    if status != "active":
        raise AppError(ErrorCode.TENANT_NOT_ACTIVE)


def _require_channel_environment(channel: str, environment: str) -> tuple[str, str]:
    channel_value = (channel or "").strip().lower()
    environment_value = normalize_environment(environment)
    if channel_value not in SUPPORTED_CHANNELS:
        raise AppError(ErrorCode.VALIDATION_ERROR, f"不支持的渠道：{channel}")
    if environment_value is None:
        raise AppError(ErrorCode.VALIDATION_ERROR, "环境必须是 production 或 test")
    return channel_value, environment_value


def _config_from_row(row: PlatformChannelApp) -> ChannelAppConfig:
    """把密文行还原为内部配置对象（解密失败按未配置处理，避免 500）。"""
    partner_key = ""
    partner_secret = ""
    if row.partner_key_cipher:
        try:
            partner_key = decrypt_secret(row.partner_key_cipher)
        except Exception:  # noqa: BLE001 - 密钥轮换 / 数据损坏时按未配置处理
            logger.warning("渠道应用 partner_key 解密失败：%s/%s", row.channel, row.environment)
    if row.partner_secret_cipher:
        try:
            partner_secret = decrypt_secret(row.partner_secret_cipher)
        except Exception:  # noqa: BLE001
            logger.warning("渠道应用 partner_secret 解密失败：%s/%s", row.channel, row.environment)
    app_secret = ""
    if row.app_secret_cipher:
        try:
            app_secret = decrypt_secret(row.app_secret_cipher)
        except Exception:  # noqa: BLE001
            logger.warning("渠道应用 app_secret 解密失败：%s/%s", row.channel, row.environment)
    return ChannelAppConfig(
        channel=row.channel,
        environment=row.environment,
        partner_id=int(row.partner_id) if row.partner_id is not None else None,
        partner_key=partner_key,
        partner_secret=partner_secret,
        redirect_url=row.redirect_url or "",
        status=row.status or "active",
        updated_at=row.updated_at,
        app_id=row.app_id or "",
        region=(row.region or "ROW").upper(),
        app_key=row.app_key or "",
        app_secret=app_secret,
    )


def _load_gateway_channel_app(channel: str, environment: str) -> ChannelAppConfig | None:
    """从独立集成网关拉取渠道应用配置（租户实例可选来源）。

    新链优先使用本实例令牌（``GATEWAY_INSTANCE_ID`` / ``GATEWAY_INSTANCE_TOKEN``）；
    迁移期若新链失败且 ``GATEWAY_LEGACY_ADMIN_ENABLED=true``，回退旧 admin token
    （网关侧仍受 legacy 开关控制）。两者都不可用或网关异常时返回 ``None``，
    由 :func:`load_channel_app` 回退中心库本地配置。
    """
    from app.shared.gateway_client import GatewayCallError, GatewayClient

    if not settings.gateway_channel_config or not settings.gateway_base_url:
        return None
    client = GatewayClient(
        settings.gateway_base_url, timeout=settings.gateway_timeout_seconds
    )
    payload: dict[str, Any] | None = None
    used_mode = ""
    try:
        attempts: list[tuple[str, Any]] = []
        if settings.gateway_instance_id and settings.gateway_instance_token:
            attempts.append(
                (
                    "instance",
                    lambda: client.fetch_instance_channel_app(
                        instance_id=settings.gateway_instance_id,
                        instance_token=settings.gateway_instance_token,
                        channel=channel,
                        environment=environment,
                    ),
                )
            )
        if settings.gateway_legacy_admin_enabled and settings.gateway_admin_token:
            attempts.append(
                (
                    "legacy_admin",
                    lambda: client.fetch_legacy_channel_app(
                        admin_token=settings.gateway_admin_token,
                        channel=channel,
                        environment=environment,
                    ),
                )
            )
        if not attempts:
            logger.info("网关渠道配置未启用：未配置实例令牌且 legacy 回退已关闭")
            return None
        for mode, fetch in attempts:
            try:
                payload = fetch()
                used_mode = mode
                break
            except GatewayCallError as exc:
                logger.warning(
                    "读取网关渠道配置失败（尝试回退）：mode=%s status=%s code=%s message=%s",
                    mode,
                    exc.status_code,
                    exc.code,
                    exc,
                )
    finally:
        client.close()
    if payload is None:
        logger.warning("网关渠道配置不可用：channel=%s environment=%s", channel, environment)
        return None
    logger.debug(
        "网关渠道配置来源 mode=%s channel=%s environment=%s",
        used_mode,
        channel,
        environment,
    )
    extra = payload.get("extra") or {}
    if isinstance(extra, str):
        try:
            extra = json.loads(extra)
        except ValueError:
            extra = {}
    status = str(extra.get("status") or "active")
    redirect_url = str(extra.get("redirect_url") or "")
    app_key = str(payload.get("app_key") or "")
    app_secret = str(payload.get("app_secret") or "")
    region = str(payload.get("region") or "ROW")
    updated_at = None
    if payload.get("updated_at"):
        try:
            updated_at = datetime.fromisoformat(str(payload["updated_at"]).replace("Z", "+00:00"))
        except ValueError:
            updated_at = None
    if channel == CHANNEL_TIKTOK:
        return ChannelAppConfig(
            channel=channel,
            environment=environment,
            partner_id=None,
            partner_key="",
            partner_secret="",
            redirect_url=redirect_url,
            status=status,
            updated_at=updated_at,
            app_id=str(extra.get("app_id") or ""),
            region=region,
            app_key=app_key,
            app_secret=app_secret,
        )
    return ChannelAppConfig(
        channel=channel,
        environment=environment,
        partner_id=int(extra.get("partner_id") or 0) or None,
        partner_key=app_key,
        partner_secret=app_secret,
        redirect_url=redirect_url,
        status=status,
        updated_at=updated_at,
        region=region,
    )


def load_channel_app(
    center: Session, channel: str, environment: str
) -> ChannelAppConfig | None:
    """读取平台渠道应用配置（含解密密钥，仅供服务端内部使用）。

    平台 GET 接口必须使用 :func:`channel_app_public_view`，不得回显密钥。
    """
    if settings.gateway_channel_config:
        gateway_config = _svc()._load_gateway_channel_app(channel, environment)
        if gateway_config is not None:
            return gateway_config
    row = _svc().repo.get_channel_app(center, channel, environment)
    if row is None:
        return None
    return _config_from_row(row)


def channel_app_public_view(
    config: ChannelAppConfig | None, *, channel: str = CHANNEL_SHOPEE
) -> dict[str, Any]:
    """平台管理页展示用结构：只说明密钥是否已配置，绝不回显明文。"""
    if config is None:
        return {
            "channel": channel,
            "environment": "",
            "partner_id": None,
            "app_id": "",
            "region": "ROW",
            "app_key": "",
            "has_partner_key": False,
            "has_partner_secret": False,
            "has_app_secret": False,
            "redirect_url": "",
            "status": "unconfigured",
            "configured": False,
            "updated_at": None,
        }
    return {
        "channel": config.channel,
        "environment": config.environment,
        "partner_id": str(config.partner_id) if config.partner_id is not None else None,
        "app_id": config.app_id,
        "region": config.region,
        "app_key": config.app_key,
        "has_partner_key": bool(config.partner_key),
        "has_partner_secret": bool(config.partner_secret),
        "has_app_secret": bool(config.app_secret),
        "redirect_url": config.redirect_url,
        "status": config.status,
        "configured": config.configured,
        "updated_at": config.updated_at.isoformat() if config.updated_at else None,
    }


def save_channel_app(
    center: Session,
    channel: str,
    environment: str,
    *,
    partner_id: int | None = None,
    partner_key: str | None = None,
    partner_secret: str | None = None,
    app_id: str | None = None,
    region: str | None = None,
    app_key: str | None = None,
    app_secret: str | None = None,
    redirect_url: str | None = None,
    actor_id: int | None = None,
) -> ChannelAppConfig:
    """保存平台渠道应用配置（密钥 AES 加密；``None`` 表示不修改，空串表示清空）。

    Shopee 使用 partner_id/partner_key/partner_secret；TikTok Shop 使用
    app_key/app_secret（App Secret 加密入库）。不提交事务，由调用方 commit。
    """
    channel_value, environment_value = _require_channel_environment(channel, environment)
    row = _svc().repo.get_channel_app(center, channel_value, environment_value)
    now = utc_now()
    if row is None:
        row = PlatformChannelApp(
            channel=channel_value,
            environment=environment_value,
            status="active",
            created_at=now,
            updated_at=now,
        )
        center.add(row)

    if channel_value == CHANNEL_TIKTOK:
        if app_id is not None:
            row.app_id = app_id.strip() or None
        if region is not None:
            normalized_region = region.strip().upper()
            if normalized_region not in {"ROW", "US"}:
                raise AppError(ErrorCode.VALIDATION_ERROR, "TikTok 授权市场只能是 ROW 或 US")
            row.region = normalized_region
        next_app_key = (app_key if app_key is not None else (row.app_key or "")).strip()
        if not next_app_key:
            raise AppError(ErrorCode.VALIDATION_ERROR, "TikTok App Key 不能为空")
        next_secret_set = bool(app_secret is not None and app_secret.strip()) or bool(
            row.app_secret_cipher
        )
        if not next_secret_set:
            raise AppError(ErrorCode.VALIDATION_ERROR, "TikTok App Secret 不能为空")
        row.app_key = next_app_key
        if app_secret is not None:
            row.app_secret_cipher = (
                encrypt_secret(app_secret.strip()) if app_secret.strip() else ""
            )
    else:
        if partner_id is None or int(partner_id) <= 0:
            raise AppError(ErrorCode.VALIDATION_ERROR, "partner_id 必须为正整数")
        row.partner_id = int(partner_id)
        if partner_key is not None:
            row.partner_key_cipher = (
                encrypt_secret(partner_key.strip()) if partner_key.strip() else ""
            )
        if partner_secret is not None:
            row.partner_secret_cipher = (
                encrypt_secret(partner_secret.strip()) if partner_secret.strip() else ""
            )

    row.status = "active"
    row.updated_at = now
    if redirect_url is not None:
        row.redirect_url = redirect_url.strip() or None
    center.flush()
    logger.info(
        "平台渠道应用已保存：channel=%s environment=%s app_key=%s operator=%s",
        channel_value,
        environment_value,
        row.app_key or row.partner_id,
        actor_id,
    )
    return _config_from_row(row)


def require_channel_app(
    center: Session, environment: str, *, channel: str = CHANNEL_SHOPEE
) -> ChannelAppConfig:
    """读取并校验渠道应用可用；未配置抛 ``CHANNEL_APP_NOT_CONFIGURED``。"""
    channel_value = (channel or "").strip().lower()
    config = _svc().load_channel_app(center, channel_value, environment)
    if config is None or not config.configured:
        label = "TikTok Shop" if channel_value == CHANNEL_TIKTOK else "Shopee"
        raise AppError(ErrorCode.CHANNEL_APP_NOT_CONFIGURED, f"平台 {label} 应用未配置")
    return config
