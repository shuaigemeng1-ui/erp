"""独立集成网关错误类型、Pydantic 请求模型、范围校验与路由上下文。"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.modules.gateway.config import GatewayConfig

if TYPE_CHECKING:
    from app.modules.gateway.store import GatewayStore


class GatewayError(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        self.status_code = int(status_code)
        self.code = code
        self.message = message
        self.headers = dict(headers or {})
        super().__init__(message)


def _error(status_code: int, code: str, message: str, **kwargs: Any) -> GatewayError:
    return GatewayError(status_code, code, message, **kwargs)


# --------------------------------------------------------------------------- 请求模型
class ChannelAppInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    app_key: str = Field(min_length=1, max_length=255)
    app_secret: str = Field(default="", max_length=1024)
    region: str = Field(default="", max_length=64)
    extra: dict[str, Any] = Field(default_factory=dict)
    updated_by: str = Field(default="", max_length=100)

    @field_validator("app_secret")
    @classmethod
    def _strip_secret(cls, value: str) -> str:
        return value.strip()


class InstanceCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: int = Field(gt=0)
    name: str = Field(default="", max_length=100)
    instance_uuid: str = Field(default="", max_length=64)
    channels: list[str] = Field(default_factory=list)
    environments: list[str] = Field(default_factory=list)
    store_ids: list[int] = Field(default_factory=list)
    callback_url: str = Field(default="", max_length=1000)
    notes: str = Field(default="", max_length=500)


class InstanceUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, max_length=100)
    status: str | None = Field(default=None, pattern="^(active|disabled)$")
    channels: list[str] | None = None
    environments: list[str] | None = None
    store_ids: list[int] | None = None
    callback_url: str | None = Field(default=None, max_length=1000)
    notes: str | None = Field(default=None, max_length=500)


class InstanceVerifyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    force: bool = False


class OAuthStateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channel: str = Field(min_length=1, max_length=32)
    environment: str = Field(min_length=1, max_length=16)
    # 0 表示“新建店铺”授权（租户侧稍后落库），>0 时校验实例店铺白名单
    store_id: int = Field(default=0, ge=0)
    redirect_path: str = Field(default="", max_length=500)
    # 租户授权上下文（authorization_link_id/member_id 等），网关只做不透明存储与一次性回传
    context: dict[str, Any] = Field(default_factory=dict)


class OAuthResolveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    state: str = Field(min_length=1, max_length=256)


class RefreshLockIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lock_key: str = Field(min_length=1, max_length=128)
    owner: str = Field(min_length=1, max_length=128)
    ttl_seconds: int | None = Field(default=None, ge=10, le=3600)


class RefreshLockOwnerIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    owner: str = Field(min_length=1, max_length=128)


class DeliveryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str = Field(default="", max_length=64)
    target: str = Field(default="", max_length=500)
    payload: dict[str, Any] = Field(default_factory=dict)


class DeliveryRetryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    error: str = Field(default="", max_length=500)


class WebhookShopIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    store_id: int = Field(gt=0)
    platform_shop_id: str = Field(min_length=1, max_length=64)


class WebhookReplayIn(BaseModel):
    """按事件/店铺/时间段重放（复用原 notification ID 与幂等键）。"""

    model_config = ConfigDict(extra="forbid")
    event_ids: list[int] = Field(default_factory=list)
    event_id: int | None = Field(default=None, gt=0)
    notification_ids: list[str] = Field(default_factory=list)
    notification_id: str = Field(default="", max_length=128)
    platform_shop_id: str = Field(default="", max_length=64)
    shop_id: str = Field(default="", max_length=64)
    tenant_id: int | None = Field(default=None, gt=0)
    created_from: str = Field(default="", max_length=64)
    created_after: str = Field(default="", max_length=64)
    created_to: str = Field(default="", max_length=64)
    created_before: str = Field(default="", max_length=64)
    statuses: list[str] = Field(default_factory=lambda: ["dead"])
    operator: str = Field(min_length=1, max_length=100, description="操作人（写入审计）")
    limit: int = Field(default=500, ge=1, le=1000)


class MigrationSwitchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instance_auth_enabled: bool | None = None
    legacy_tenant_admin_enabled: bool | None = None
    legacy_oauth_fallback_enabled: bool | None = None
    revoke_legacy: bool = False
    force: bool = False


# --------------------------------------------------------------------------- 校验与路由上下文
def _validate_channel_env(cfg: GatewayConfig, channel: str, environment: str) -> None:
    if not cfg.channel_supported(channel):
        raise _error(400, "gateway_channel_unsupported", "不支持的渠道")
    if not cfg.environment_supported(environment):
        raise _error(400, "gateway_environment_unsupported", "不支持的环境")


def _validate_scopes(
    cfg: GatewayConfig, channels: list[str], environments: list[str]
) -> None:
    if not channels or not environments:
        raise _error(422, "gateway_instance_scope_empty", "渠道与环境白名单不能为空")
    for channel in channels:
        if not cfg.channel_supported(channel):
            raise _error(422, "gateway_channel_unsupported", f"不支持的渠道：{channel}")
    for environment in environments:
        if not cfg.environment_supported(environment):
            raise _error(422, "gateway_environment_unsupported", f"不支持的环境：{environment}")


@dataclass(frozen=True, slots=True)
class GatewayAppContext:
    """共享的网关运行时配置、持久化存储与鉴权依赖回调。"""

    cfg: GatewayConfig
    store: GatewayStore
    require_admin: Callable[[Request], str]
    require_instance: Callable[[Request], dict[str, Any]]
    limit_instance: Callable[[Mapping[str, Any], Request], dict[str, Any]]
    scope_check: Callable[..., None]
    store_check: Callable[[Mapping[str, Any], int], None]
    channel_app_payload: Callable[..., dict[str, Any]]
    require_channel_app_access: Callable[[Request, str, str], dict[str, Any]]
