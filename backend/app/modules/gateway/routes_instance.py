"""独立集成网关受信实例接口（OAuth state / 刷新锁 / 幂等交付 / Webhook 店铺注册）。"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from fastapi import FastAPI, Header, Request

from app.modules.gateway.network import _iso_from_epoch, _request_hash
from app.modules.gateway.schemas import (
    DeliveryIn,
    DeliveryRetryIn,
    GatewayAppContext,
    OAuthResolveIn,
    OAuthStateIn,
    RefreshLockIn,
    RefreshLockOwnerIn,
    WebhookShopIn,
    _error,
    _validate_channel_env,
)
from app.modules.gateway.security import new_oauth_state, oauth_state_hash
from app.modules.gateway.store import epoch_now


def register_instance_routes(application: FastAPI, ctx: GatewayAppContext) -> None:
    """挂载 `/api/v1/gateway/instance/*` 路由。"""
    cfg = ctx.cfg
    store = ctx.store

    @application.get("/api/v1/gateway/instance/me")
    def instance_me(request: Request) -> dict[str, Any]:
        instance = ctx.require_instance(request)
        rate = ctx.limit_instance(instance, request)
        return {
            "instance": instance,
            "auth_mode": "instance_token",
            "rate_limit": {"limit": rate["limit"], "remaining": rate["remaining"]},
            "flags": {
                "instance_auth_enabled": store.instance_auth_enabled(),
                "legacy_tenant_admin_enabled": store.legacy_tenant_admin_enabled(),
            },
        }

    @application.get("/api/v1/gateway/instance/channel-apps/{channel}/{environment}")
    def instance_channel_app(channel: str, environment: str, request: Request) -> dict[str, Any]:
        instance = ctx.require_instance(request)
        ctx.limit_instance(instance, request)
        _validate_channel_env(cfg, channel, environment)
        ctx.scope_check(instance, channel=channel, environment=environment)
        row = store.get_channel_app(channel, environment)
        if row is None:
            raise _error(404, "gateway_channel_app_not_found", "渠道应用配置不存在")
        payload = ctx.channel_app_payload(row, include_secret=True)
        payload["auth_mode"] = "instance"
        payload["instance_id"] = instance["id"]
        return payload

    @application.post("/api/v1/gateway/instance/oauth/states")
    def create_oauth_state(body: OAuthStateIn, request: Request) -> dict[str, Any]:
        instance = ctx.require_instance(request)
        ctx.limit_instance(instance, request)
        channel = body.channel.strip().lower()
        environment = body.environment.strip().lower()
        _validate_channel_env(cfg, channel, environment)
        ctx.scope_check(instance, channel=channel, environment=environment)
        if body.store_id > 0:
            ctx.store_check(instance, body.store_id)
        context = dict(body.context or {})
        encoded_context = json.dumps(context, ensure_ascii=False, separators=(",", ":"))
        if len(encoded_context.encode("utf-8")) > 4096:
            raise _error(422, "gateway_oauth_context_too_large", "授权上下文超过 4KB")
        state = new_oauth_state()
        state_hash = oauth_state_hash(cfg, state)
        record = store.create_oauth_state(
            state_hash=state_hash,
            instance_id=int(instance["id"]),
            tenant_id=int(instance["tenant_id"]),
            store_id=int(body.store_id),
            channel=channel,
            environment=environment,
            redirect_path=body.redirect_path,
            ttl_seconds=cfg.oauth_state_ttl_seconds,
            context=context,
        )
        return {
            "state": state,
            "instance_id": instance["id"],
            "tenant_id": instance["tenant_id"],
            "store_id": str(body.store_id),
            "channel": channel,
            "environment": environment,
            "expires_at": record["expires_at"],
            "expires_at_iso": _iso_from_epoch(int(record["expires_at"])),
            "callback_url": instance.get("callback_url") or cfg.legacy_default_callback,
        }

    @application.post("/api/v1/gateway/instance/oauth/resolve")
    def resolve_oauth_state(body: OAuthResolveIn, request: Request) -> dict[str, Any]:
        """租户回调凭网关 state 一次性换取绑定上下文（回调完成后，state 已消费）。"""
        instance = ctx.require_instance(request)
        ctx.limit_instance(instance, request)
        payload, reason = store.resolve_oauth_state(
            oauth_state_hash(cfg, body.state), instance_id=int(instance["id"])
        )
        if payload is None:
            status = 403 if reason == "instance_mismatch" else 410
            if reason == "not_found":
                status = 404
            elif reason == "not_used":
                status = 409
            raise _error(
                status,
                f"gateway_oauth_state_{reason}",
                {
                    "not_found": "授权 state 不存在",
                    "instance_mismatch": "授权 state 不属于本实例",
                    "not_used": "授权回调尚未完成，不能解析 state",
                    "expired": "授权 state 已过期",
                    "replayed": "授权 state 已被解析（重放被拒绝）",
                }.get(reason, "授权 state 无效"),
            )
        payload["auth_mode"] = "instance"
        return payload

    # ------------------------------------------------------------------ 刷新锁
    def _lock_key(instance: Mapping[str, Any], key: str) -> str:
        return f"{instance['id']}:{key}"

    @application.post("/api/v1/gateway/instance/refresh-locks")
    def acquire_refresh_lock(body: RefreshLockIn, request: Request) -> dict[str, Any]:
        instance = ctx.require_instance(request)
        ctx.limit_instance(instance, request)
        ttl = int(body.ttl_seconds or cfg.refresh_lock_ttl_seconds)
        acquired, existing = store.acquire_refresh_lock(
            lock_key=_lock_key(instance, body.lock_key),
            instance_id=int(instance["id"]),
            owner=body.owner,
            ttl_seconds=ttl,
        )
        if acquired is None:
            raise _error(
                409,
                "gateway_refresh_lock_conflict",
                "同一凭据正在刷新，请稍后重试",
                headers={"Retry-After": str(max(1, int(existing["expires_at"] or 0) - epoch_now()))}
                if existing
                else None,
            )
        return {"ok": True, "lock": acquired}

    @application.post("/api/v1/gateway/instance/refresh-locks/{lock_key}/renew")
    def renew_refresh_lock(
        lock_key: str, body: RefreshLockOwnerIn, request: Request
    ) -> dict[str, Any]:
        instance = ctx.require_instance(request)
        ctx.limit_instance(instance, request)
        renewed, reason = store.renew_refresh_lock(
            lock_key=_lock_key(instance, lock_key),
            owner=body.owner,
            ttl_seconds=cfg.refresh_lock_ttl_seconds,
        )
        if renewed is None:
            status = 404 if reason == "not_found" else 409
            raise _error(status, f"gateway_refresh_lock_{reason}", "刷新锁续约失败")
        return {"ok": True, "lock": renewed}

    @application.post("/api/v1/gateway/instance/refresh-locks/{lock_key}/release")
    def release_refresh_lock(
        lock_key: str, body: RefreshLockOwnerIn, request: Request
    ) -> dict[str, Any]:
        instance = ctx.require_instance(request)
        ctx.limit_instance(instance, request)
        released = store.release_refresh_lock(
            lock_key=_lock_key(instance, lock_key), owner=body.owner
        )
        return {"ok": True, "released": released}

    # ------------------------------------------------------------------ 幂等交付
    @application.post("/api/v1/gateway/instance/deliveries")
    def create_delivery(
        body: DeliveryIn,
        request: Request,
        idempotency_key: str = Header(default="", alias="Idempotency-Key"),
    ) -> dict[str, Any]:
        instance = ctx.require_instance(request)
        ctx.limit_instance(instance, request)
        key = (idempotency_key or "").strip()
        if not key or len(key) > 128:
            raise _error(422, "gateway_idempotency_key_required", "必须提供 1~128 字符的 Idempotency-Key")
        try:
            delivery, replayed = store.create_or_get_delivery(
                instance_id=int(instance["id"]),
                idempotency_key=key,
                request_hash=_request_hash({"kind": body.kind, "target": body.target, "payload": body.payload}),
                kind=body.kind,
                target=body.target,
                payload=body.payload,
                max_attempts=cfg.delivery_max_attempts,
            )
        except ValueError as exc:
            raise _error(409, "gateway_idempotency_conflict", "同一 Idempotency-Key 的请求体不一致") from exc
        return {"delivery": delivery, "replayed": replayed}

    @application.get("/api/v1/gateway/instance/deliveries/{delivery_id}")
    def get_delivery(delivery_id: int, request: Request) -> dict[str, Any]:
        instance = ctx.require_instance(request)
        ctx.limit_instance(instance, request)
        delivery = store.get_delivery(int(instance["id"]), delivery_id)
        if delivery is None:
            raise _error(404, "gateway_delivery_not_found", "交付记录不存在")
        return {"delivery": delivery}

    @application.post("/api/v1/gateway/instance/deliveries/{delivery_id}/retry")
    def retry_delivery(
        delivery_id: int, body: DeliveryRetryIn, request: Request
    ) -> dict[str, Any]:
        instance = ctx.require_instance(request)
        ctx.limit_instance(instance, request)
        delivery = store.retry_delivery(
            int(instance["id"]),
            delivery_id,
            error=body.error,
            backoff_seconds=cfg.delivery_retry_backoff_seconds,
        )
        if delivery is None:
            raise _error(404, "gateway_delivery_not_found", "交付记录不存在")
        return {"delivery": delivery}

    # ------------------------------------------------------------------ Webhook 店铺映射
    @application.post("/api/v1/gateway/instance/webhook-shops")
    def register_webhook_shop(body: WebhookShopIn, request: Request) -> dict[str, Any]:
        instance = ctx.require_instance(request)
        ctx.limit_instance(instance, request)
        if "tiktok" not in (instance.get("channels") or []):
            raise _error(403, "gateway_instance_channel_denied", "实例无权访问 TikTok 渠道")
        ctx.store_check(instance, int(body.store_id))
        existing = store.get_webhook_shop("tiktok", body.platform_shop_id)
        if existing is not None and int(existing["instance_id"]) != int(instance["id"]):
            raise _error(409, "gateway_webhook_shop_conflict", "该平台店铺已绑定其他实例")
        row = store.upsert_webhook_shop(
            channel="tiktok",
            platform_shop_id=body.platform_shop_id,
            instance_id=int(instance["id"]),
            tenant_id=int(instance["tenant_id"]),
            store_id=int(body.store_id),
        )
        store.audit(
            action="webhook.shop.register",
            actor="instance",
            instance_id=int(instance["id"]),
            summary=f"注册 TikTok Webhook 店铺 {body.platform_shop_id}",
            payload={"store_id": body.store_id},
        )
        return {"shop": row}

    @application.delete("/api/v1/gateway/instance/webhook-shops/{platform_shop_id}")
    def unregister_webhook_shop(platform_shop_id: str, request: Request) -> dict[str, Any]:
        instance = ctx.require_instance(request)
        ctx.limit_instance(instance, request)
        existing = store.get_webhook_shop("tiktok", platform_shop_id)
        if existing is not None and int(existing["instance_id"]) != int(instance["id"]):
            raise _error(404, "gateway_webhook_shop_not_found", "店铺映射不存在")
        store.deactivate_webhook_shop("tiktok", platform_shop_id)
        store.audit(
            action="webhook.shop.unregister",
            actor="instance",
            instance_id=int(instance["id"]),
            summary=f"停用 TikTok Webhook 店铺 {platform_shop_id}",
        )
        return {"deactivated": True}
