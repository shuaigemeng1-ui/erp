"""独立集成网关平台管理接口（渠道应用、实例登记/轮换/验证、迁移开关、Webhook 统计/重放、审计）。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from fastapi import FastAPI, Query, Request

from app.modules.gateway.network import _normalize_time_filter, _safe_callback_url
from app.modules.gateway.schemas import (
    ChannelAppInput,
    GatewayAppContext,
    InstanceCreateIn,
    InstanceUpdateIn,
    InstanceVerifyIn,
    MigrationSwitchIn,
    WebhookReplayIn,
    _error,
    _validate_channel_env,
    _validate_scopes,
)
from app.modules.gateway.security import (
    encrypt_secret,
    instance_token_hash,
    new_instance_token,
)
from app.modules.gateway.store import epoch_now, utc_now


def register_admin_routes(application: FastAPI, ctx: GatewayAppContext) -> None:
    """挂载 `/api/v1/gateway/channel-apps*` 与 `/api/v1/gateway/admin/*` 路由。"""
    cfg = ctx.cfg
    store = ctx.store

    # ------------------------------------------------------------------ 渠道应用（平台管理）
    @application.get("/api/v1/gateway/channel-apps")
    def list_channel_apps(request: Request) -> dict[str, Any]:
        ctx.require_admin(request)
        return {
            "items": [ctx.channel_app_payload(row, include_secret=False) for row in store.list_channel_apps()]
        }

    @application.get("/api/v1/gateway/channel-apps/{channel}/{environment}")
    def get_channel_app(channel: str, environment: str, request: Request) -> dict[str, Any]:
        ctx.require_admin(request)
        _validate_channel_env(cfg, channel, environment)
        row = store.get_channel_app(channel, environment)
        if row is None:
            raise _error(404, "gateway_channel_app_not_found", "渠道应用配置不存在")
        return ctx.channel_app_payload(row, include_secret=False)

    @application.get("/api/v1/gateway/channel-apps/{channel}/{environment}/internal")
    def legacy_internal_channel_app(channel: str, environment: str, request: Request) -> dict[str, Any]:
        _validate_channel_env(cfg, channel, environment)
        access = ctx.require_channel_app_access(request, channel, environment)
        row = store.get_channel_app(channel, environment)
        if row is None:
            raise _error(404, "gateway_channel_app_not_found", "渠道应用配置不存在")
        payload = ctx.channel_app_payload(row, include_secret=True)
        payload["auth_mode"] = access["mode"]
        return payload

    @application.put("/api/v1/gateway/channel-apps/{channel}/{environment}")
    def put_channel_app(
        channel: str, environment: str, body: ChannelAppInput, request: Request
    ) -> dict[str, Any]:
        admin = ctx.require_admin(request)
        _validate_channel_env(cfg, channel, environment)
        existing = store.get_channel_app(channel, environment) or {}
        secret_cipher = str(existing.get("secret_cipher") or "")
        if body.app_secret:
            secret_cipher = encrypt_secret(cfg, body.app_secret)
        store.upsert_channel_app(
            channel=channel,
            environment=environment,
            app_key=body.app_key,
            secret_cipher=secret_cipher,
            region=body.region,
            extra=body.extra,
            updated_by=body.updated_by or admin,
        )
        store.audit(
            action="channel_app.update",
            actor=admin,
            summary=f"更新渠道应用 {channel}/{environment}",
            payload={"channel": channel, "environment": environment},
        )
        return {"ok": True, "channel": channel, "environment": environment}

    # ------------------------------------------------------------------ Webhook 运维
    @application.get("/api/v1/gateway/admin/webhook-stats")
    def admin_webhook_stats(request: Request) -> dict[str, Any]:
        ctx.require_admin(request)
        return {
            "webhook": store.webhook_stats(),
            "storage": store.backend.describe(),
            "dispatch": {
                "enabled": cfg.webhook_dispatch_enabled,
                "global_concurrency": cfg.webhook_dispatch_global_concurrency,
                "tenant_concurrency": cfg.webhook_dispatch_tenant_concurrency,
                "store_concurrency": cfg.webhook_dispatch_store_concurrency,
                "lease_seconds": cfg.webhook_lease_seconds,
                "retry_base_seconds": cfg.webhook_retry_base_seconds,
                "retry_max_seconds": cfg.webhook_retry_max_seconds,
                "retry_jitter_percent": cfg.webhook_retry_jitter_percent,
                "delivery_timeout_seconds": cfg.webhook_delivery_timeout_seconds,
            },
        }

    @application.post("/api/v1/gateway/admin/webhook-events/replay")
    def admin_replay_webhook_events(body: WebhookReplayIn, request: Request) -> dict[str, Any]:
        """按事件/店铺/时间段重放；复用原 notification ID 与幂等键，记录操作人。"""
        admin = ctx.require_admin(request)
        operator = (body.operator or "").strip()
        if not operator:
            raise _error(400, "gateway_replay_operator_required", "重放必须提供操作人 operator")
        allowed_statuses = {"pending", "delivered", "dead", "unroutable"}
        statuses = [item.strip().lower() for item in body.statuses if item.strip()]
        if not statuses or any(item not in allowed_statuses for item in statuses):
            raise _error(400, "gateway_replay_status_invalid", "statuses 只能是 pending/delivered/dead/unroutable")
        created_from = _normalize_time_filter(body.created_from or body.created_after)
        created_to = _normalize_time_filter(body.created_to or body.created_before, end=True)
        event_ids = list(body.event_ids) + ([int(body.event_id)] if body.event_id else [])
        notification_ids = list(body.notification_ids) + (
            [body.notification_id] if body.notification_id else []
        )
        platform_shop_id = body.platform_shop_id or body.shop_id
        if not (event_ids or notification_ids or platform_shop_id or body.tenant_id or created_from or created_to):
            # 仅按 statuses 全量重放风险过高；必须至少给出事件/店铺/租户/时间段之一。
            raise _error(
                400,
                "gateway_replay_filter_required",
                "重放至少需要 event_ids/notification_ids/店铺/租户/时间段之一",
            )
        replayed = store.replay_webhook_events(
            event_ids=event_ids,
            notification_ids=notification_ids,
            platform_shop_id=platform_shop_id,
            tenant_id=body.tenant_id,
            created_from=created_from,
            created_to=created_to,
            statuses=statuses,
            limit=body.limit,
        )
        store.audit(
            action="webhook.replay",
            actor=operator,
            summary=f"重放 Webhook 事件 {len(replayed)} 条",
            payload={
                "operator": operator,
                "admin": admin,
                "filters": {
                    "event_ids": event_ids,
                    "notification_ids": notification_ids,
                    "platform_shop_id": platform_shop_id,
                    "tenant_id": body.tenant_id,
                    "created_from": created_from,
                    "created_to": created_to,
                    "statuses": statuses,
                },
                "replayed": len(replayed),
                "event_ids": [int(row["id"]) for row in replayed],
            },
        )
        return {
            "replayed": len(replayed),
            "operator": operator,
            "events": [
                {
                    "id": str(row["id"]),
                    "notification_id": row["notification_id"],
                    "tenant_id": str(row["tenant_id"]) if row["tenant_id"] is not None else None,
                    "platform_shop_id": row["platform_shop_id"],
                    "status": row["status"],
                    "replay_count": int(row.get("replay_count") or 0),
                }
                for row in replayed
            ],
        }

    # ------------------------------------------------------------------ 平台实例管理
    @application.get("/api/v1/gateway/admin/instances")
    def admin_list_instances(request: Request) -> dict[str, Any]:
        ctx.require_admin(request)
        return {"items": store.list_instances()}

    @application.post("/api/v1/gateway/admin/instances")
    def admin_create_instance(body: InstanceCreateIn, request: Request) -> dict[str, Any]:
        admin = ctx.require_admin(request)
        channels = [item.strip().lower() for item in (body.channels or list(cfg.channels))]
        environments = [
            item.strip().lower() for item in (body.environments or list(cfg.environments))
        ]
        _validate_scopes(cfg, channels, environments)
        token = new_instance_token()
        instance_uuid = (body.instance_uuid or "").strip() or str(uuid.uuid4())
        instance = store.create_instance(
            instance_uuid=instance_uuid,
            tenant_id=body.tenant_id,
            name=body.name or f"tenant-{body.tenant_id}",
            channels=channels,
            environments=environments,
            store_ids=[int(item) for item in body.store_ids],
            callback_url=_safe_callback_url(body.callback_url),
            token_hash=instance_token_hash(cfg, token),
            notes=body.notes,
        )
        store.audit(
            action="instance.create",
            actor=admin,
            instance_id=int(instance["id"]),
            summary=f"登记实例 {instance_uuid} tenant={body.tenant_id}",
            payload={"channels": channels, "environments": environments},
        )
        return {"instance": instance, "instance_token": token, "token_returned_once": True}

    @application.get("/api/v1/gateway/admin/instances/{instance_id}")
    def admin_get_instance(instance_id: int, request: Request) -> dict[str, Any]:
        ctx.require_admin(request)
        instance = store.get_instance(instance_id)
        if instance is None:
            raise _error(404, "gateway_instance_not_found", "实例不存在")
        return {"instance": instance}

    @application.patch("/api/v1/gateway/admin/instances/{instance_id}")
    def admin_update_instance(
        instance_id: int, body: InstanceUpdateIn, request: Request
    ) -> dict[str, Any]:
        admin = ctx.require_admin(request)
        if body.channels is not None or body.environments is not None:
            instance = store.get_instance(instance_id) or {}
            channels = [item.strip().lower() for item in (body.channels or instance.get("channels") or [])]
            environments = [
                item.strip().lower()
                for item in (body.environments or instance.get("environments") or [])
            ]
            _validate_scopes(cfg, channels, environments)
        updated = store.update_instance(
            instance_id,
            name=body.name,
            status=body.status,
            channels=body.channels,
            environments=body.environments,
            store_ids=body.store_ids,
            callback_url=_safe_callback_url(body.callback_url) if body.callback_url is not None else None,
            notes=body.notes,
        )
        if updated is None:
            raise _error(404, "gateway_instance_not_found", "实例不存在")
        store.audit(
            action="instance.update",
            actor=admin,
            instance_id=instance_id,
            summary=f"更新实例 {instance_id}",
            payload=body.model_dump(exclude_none=True),
        )
        return {"instance": updated}

    @application.post("/api/v1/gateway/admin/instances/{instance_id}/rotate-token")
    def admin_rotate_instance_token(instance_id: int, request: Request) -> dict[str, Any]:
        admin = ctx.require_admin(request)
        instance = store.get_instance(instance_id)
        if instance is None:
            raise _error(404, "gateway_instance_not_found", "实例不存在")
        token = new_instance_token()
        updated = store.rotate_instance_token(instance_id, instance_token_hash(cfg, token))
        store.audit(
            action="instance.rotate_token",
            actor=admin,
            instance_id=instance_id,
            summary="轮换实例令牌（旧令牌立即失效）",
        )
        return {"instance": updated, "instance_token": token, "token_returned_once": True}

    @application.post("/api/v1/gateway/admin/instances/{instance_id}/verify")
    def admin_verify_instance(
        instance_id: int, body: InstanceVerifyIn, request: Request
    ) -> dict[str, Any]:
        admin = ctx.require_admin(request)
        instance = store.get_instance(instance_id)
        if instance is None:
            raise _error(404, "gateway_instance_not_found", "实例不存在")
        if instance.get("status") != "active":
            raise _error(409, "gateway_instance_not_active", "实例未启用，不能验证")
        if not instance.get("has_token"):
            raise _error(409, "gateway_instance_token_missing", "实例未发放令牌")
        if not instance.get("channels") or not instance.get("environments"):
            raise _error(409, "gateway_instance_scope_empty", "实例渠道/环境白名单为空")
        if not body.force:
            last_seen = instance.get("last_seen_at")
            if not last_seen:
                raise _error(409, "gateway_instance_not_seen", "实例尚未通过新链调用网关")
            try:
                seen_epoch = datetime.fromisoformat(str(last_seen).replace("Z", "+00:00")).timestamp()
            except ValueError as exc:
                raise _error(409, "gateway_instance_not_seen", "实例最近调用时间无效") from exc
            if epoch_now() - seen_epoch > cfg.verify_window_seconds:
                raise _error(409, "gateway_instance_not_seen", "实例最近调用已超过验证窗口")
        updated = store.mark_instance_verified(instance_id)
        store.audit(
            action="instance.verify",
            actor=admin,
            instance_id=instance_id,
            summary="实例新调用链验证通过",
            payload={"force": body.force},
        )
        return {"instance": updated, "verified": True}

    # ------------------------------------------------------------------ 迁移/回滚与审计
    def migration_payload() -> dict[str, Any]:
        counts = store.instance_counts()
        all_verified = counts["active"] > 0 and counts["verified"] >= counts["active"]
        return {
            "instance_auth_enabled": store.instance_auth_enabled(),
            "legacy_tenant_admin_enabled": store.legacy_tenant_admin_enabled(),
            "legacy_oauth_fallback_enabled": store.legacy_oauth_fallback_enabled(),
            "instances": {
                "total": counts["total"],
                "active": counts["active"],
                "verified": counts["verified"],
                "all_active_verified": all_verified,
            },
            "legacy_revoked_at": store.get_setting("legacy_revoked_at", ""),
            "migration_switched_at": store.get_setting("migration_switched_at", ""),
            "rollback_hint": (
                "全部 active 实例已验证；可 POST /admin/migration/switch {revoke_legacy:true}"
                if all_verified and store.legacy_tenant_admin_enabled()
                else "先让实例走 /instance/* 新链并 verify，再撤销 legacy"
            ),
        }

    @application.get("/api/v1/gateway/admin/migration")
    def admin_migration(request: Request) -> dict[str, Any]:
        ctx.require_admin(request)
        return migration_payload()

    @application.post("/api/v1/gateway/admin/migration/switch")
    def admin_migration_switch(body: MigrationSwitchIn, request: Request) -> dict[str, Any]:
        admin = ctx.require_admin(request)
        counts = store.instance_counts()
        all_verified = counts["active"] > 0 and counts["verified"] >= counts["active"]
        if body.revoke_legacy:
            if not body.force and not all_verified:
                raise _error(
                    409,
                    "gateway_migration_not_verified",
                    "仍有 active 实例未通过新链验证，不能撤销 legacy（可 force 仅用于离线演练）",
                )
            store.set_setting("legacy_tenant_admin_enabled", "false")
            store.set_setting("legacy_oauth_fallback_enabled", "false")
            store.set_setting("legacy_revoked_at", utc_now())
            store.audit(
                action="migration.revoke_legacy",
                actor=admin,
                summary="撤销 legacy 租户管理员令牌访问",
                payload={"force": body.force, "active": counts["active"], "verified": counts["verified"]},
            )
        if body.instance_auth_enabled is not None:
            store.set_setting("instance_auth_enabled", "true" if body.instance_auth_enabled else "false")
        if body.legacy_tenant_admin_enabled is not None:
            store.set_setting(
                "legacy_tenant_admin_enabled",
                "true" if body.legacy_tenant_admin_enabled else "false",
            )
            if body.legacy_tenant_admin_enabled:
                store.set_setting("legacy_revoked_at", "")
        if body.legacy_oauth_fallback_enabled is not None:
            store.set_setting(
                "legacy_oauth_fallback_enabled",
                "true" if body.legacy_oauth_fallback_enabled else "false",
            )
        store.set_setting("migration_switched_at", utc_now())
        store.audit(
            action="migration.switch",
            actor=admin,
            summary="调整网关迁移/回滚开关",
            payload=body.model_dump(),
        )
        return migration_payload()

    @application.get("/api/v1/gateway/admin/audit-logs")
    def admin_audit_logs(
        request: Request, limit: int = Query(default=100, ge=1, le=500)
    ) -> dict[str, Any]:
        ctx.require_admin(request)
        return {"items": store.list_audit(limit=limit)}
