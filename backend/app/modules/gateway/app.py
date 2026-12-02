"""独立集成网关 FastAPI 应用（实例身份 / OAuth state / 锁 / 限流 / 幂等交付）。

路由与职责拆分：

* 请求模型与上下文：:mod:`app.modules.gateway.schemas`
* SSRF 防护、出站 HTTP 与工具函数：:mod:`app.modules.gateway.network`
* Webhook 并发分发与后台清理：:mod:`app.modules.gateway.webhook_dispatcher`
* 受信实例接口：:mod:`app.modules.gateway.routes_instance`
* 平台管理接口：:mod:`app.modules.gateway.routes_admin`

网关只依赖本地 SQLite/PostgreSQL 与主密钥，不依赖中心库、Redis、Celery 或 ``app.core``。
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
import uuid
from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qsl

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response

from app.modules.gateway.config import GatewayConfig
from app.modules.gateway.metrics import (
    GatewayMetricsError,
    GatewayMetricsRegistry,
    verify_gateway_metrics_access,
)
from app.modules.gateway.network import (
    ADMIN_TOKEN_HEADER,
    _append_query,
    _client_ip,
    _extract_instance_token,
    _json_response_error,
    _safe_callback_url,
)
from app.modules.gateway.network import (
    _NoRedirectHandler as _NoRedirectHandler,
)
from app.modules.gateway.network import (
    _resolve_host_ips as _resolve_host_ips,
)
from app.modules.gateway.network import (
    urlopen as urlopen,
)
from app.modules.gateway.routes_admin import register_admin_routes
from app.modules.gateway.routes_instance import register_instance_routes
from app.modules.gateway.schemas import (
    GatewayAppContext,
    GatewayError,
    _error,
)
from app.modules.gateway.security import (
    constant_time_equals,
    decrypt_secret,
    encrypt_secret,
    instance_token_hash,
    oauth_state_hash,
)
from app.modules.gateway.store import GatewayStore, utc_now
from app.modules.gateway.webhook import (
    WEBHOOK_PATH,
    WebhookPayloadError,
    parse_notification,
    verify_tiktok_signature,
)
from app.modules.gateway.webhook_dispatcher import register_dispatcher_lifecycle

logger = logging.getLogger("ventasync.gateway")


def create_app(config: GatewayConfig | None = None) -> FastAPI:
    cfg = config or GatewayConfig.from_env()
    cfg.validate()
    store = GatewayStore(cfg)
    store.init()

    application = FastAPI(
        title="ERP 集成网关",
        version="1.0.0",
        docs_url=None,
        redoc_url=None,
    )
    metrics = GatewayMetricsRegistry()
    application.state.gateway_config = cfg
    application.state.gateway_store = store
    application.state.gateway_metrics = metrics
    seen_lock = threading.Lock()
    seen_cache: dict[int, float] = {}

    @application.middleware("http")
    async def _request_id_middleware(request: Request, call_next):
        rid = (request.headers.get("x-request-id") or "").strip()[:64] or uuid.uuid4().hex[:16]
        request.state.request_id = rid
        started = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = int(response.status_code)
            response.headers.setdefault("x-request-id", rid)
            return response
        finally:
            elapsed_seconds = max(0.0, time.perf_counter() - started)
            path = request.url.path
            route_obj = request.scope.get("route")
            route_path = getattr(route_obj, "path", None) or path
            if path != "/metrics":
                metrics.record(
                    method=request.method,
                    route=route_path,
                    status_code=status_code,
                    duration_seconds=elapsed_seconds,
                )
            if not (status_code < 400 and path in {"/healthz", "/metrics"}):
                logger.info(
                    "gateway http request completed",
                    extra={
                        "event": "gateway.http.request",
                        "request_id": rid,
                        "method": request.method,
                        "path": path,
                        "status_code": status_code,
                        "duration_ms": round(elapsed_seconds * 1000.0, 2),
                    },
                )

    @application.exception_handler(GatewayMetricsError)
    async def _gateway_metrics_error_handler(request: Request, exc: GatewayMetricsError) -> JSONResponse:
        rid = str(getattr(request.state, "request_id", "") or "")
        return _json_response_error(exc.status_code, exc.code, exc.message, details=None, request_id=rid)

    @application.exception_handler(GatewayError)
    async def _gateway_error_handler(request: Request, exc: GatewayError) -> JSONResponse:
        headers = dict(exc.headers or {})
        rid = str(getattr(request.state, "request_id", "") or "")
        response = _json_response_error(
            exc.status_code, exc.code, exc.message, details=None, request_id=rid
        )
        for key, value in headers.items():
            response.headers[key] = value
        return response

    @application.exception_handler(RequestValidationError)
    async def _gateway_validation_error_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        rid = str(getattr(request.state, "request_id", "") or "")
        details = [
            {
                "loc": ".".join(str(item) for item in error.get("loc", ())),
                "msg": str(error.get("msg", "")),
                "type": str(error.get("type", "")),
            }
            for error in exc.errors()
        ]
        return _json_response_error(
            422,
            "validation_error",
            "参数校验失败",
            details=details,
            request_id=rid,
        )

    # ------------------------------------------------------------------ 鉴权
    def require_admin(request: Request) -> str:
        configured = (cfg.admin_token or "").strip()
        if not configured:
            raise _error(503, "gateway_admin_token_missing", "网关管理令牌未配置")
        provided = (request.headers.get(ADMIN_TOKEN_HEADER) or "").strip()
        if not provided:
            authorization = (request.headers.get("authorization") or "").strip()
            if authorization.lower().startswith("bearer "):
                provided = authorization[7:].strip()
        if not provided or not constant_time_equals(provided, configured):
            raise _error(401, "gateway_admin_unauthorized", "无权访问网关管理接口")
        return "gateway-admin"

    def require_instance(request: Request) -> dict[str, Any]:
        if not store.instance_auth_enabled():
            raise _error(403, "gateway_instance_auth_disabled", "网关实例身份认证已关闭")
        token = _extract_instance_token(request)
        if not token:
            raise _error(401, "gateway_instance_token_required", "缺少实例令牌")
        token_hash = instance_token_hash(cfg, token)
        instance, _row = store.get_instance_by_token_hash(token_hash)
        if instance is None:
            raise _error(401, "gateway_instance_invalid", "实例令牌无效")
        if instance.get("status") != "active":
            raise _error(403, "gateway_instance_disabled", "实例已停用")
        inst_id = int(instance["id"])
        now_mono = time.monotonic()
        should_mark = instance.get("last_seen_at") is None
        if not should_mark:
            with seen_lock:
                last_mono = seen_cache.get(inst_id)
                if last_mono is None or (now_mono - last_mono) >= 60.0:
                    should_mark = True
        if should_mark:
            store.mark_instance_seen(inst_id)
            with seen_lock:
                seen_cache[inst_id] = now_mono
        return instance

    def limit_instance(instance: Mapping[str, Any], request: Request) -> dict[str, Any]:
        route = request.scope.get("route")
        route_path = getattr(route, "path", None) or request.url.path
        scope = f"{instance['id']}:{route_path}"
        result = store.hit_rate_limit(scope=scope, limit=cfg.rate_limit_per_minute)
        if not result["allowed"]:
            raise _error(
                429,
                "gateway_rate_limited",
                "请求过于频繁，请稍后重试",
                headers={"Retry-After": str(result["retry_after"])},
            )
        return result

    def scope_check(instance: Mapping[str, Any], *, channel: str, environment: str) -> None:
        if channel not in instance.get("channels", []):
            raise _error(403, "gateway_instance_channel_denied", "实例无权访问该渠道")
        if environment not in instance.get("environments", []):
            raise _error(403, "gateway_instance_environment_denied", "实例无权访问该环境")

    def store_check(instance: Mapping[str, Any], store_id: int) -> None:
        if str(store_id) not in (instance.get("store_ids") or []):
            raise _error(403, "gateway_instance_store_denied", "实例无权操作该店铺")

    def channel_app_payload(row: Mapping[str, Any], *, include_secret: bool) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "channel": row.get("channel"),
            "environment": row.get("environment"),
            "app_key": row.get("app_key") or "",
            "region": row.get("region") or "",
            "has_secret": bool(row.get("secret_cipher")),
            "extra": row.get("extra_json") or "{}",
            "updated_at": row.get("updated_at"),
        }
        if include_secret:
            payload["app_secret"] = decrypt_secret(cfg, str(row.get("secret_cipher") or ""))
        else:
            payload["secret_masked"] = "********" if row.get("secret_cipher") else ""
        return payload

    def require_channel_app_access(
        request: Request, channel: str, environment: str
    ) -> dict[str, Any]:
        """旧 internal 接口兼容：实例令牌（新链）或 admin token（legacy，受开关限制）。"""
        token = _extract_instance_token(request)
        if token:
            instance = require_instance(request)
            limit_instance(instance, request)
            scope_check(instance, channel=channel, environment=environment)
            return {"mode": "instance", "instance": instance}
        admin_header = (request.headers.get(ADMIN_TOKEN_HEADER) or "").strip()
        if admin_header or (request.headers.get("authorization") or "").lower().startswith("bearer "):
            if not store.legacy_tenant_admin_enabled():
                raise _error(403, "gateway_legacy_admin_disabled", "legacy 管理员令牌已停用")
            require_admin(request)
            return {"mode": "legacy_admin"}
        raise _error(401, "gateway_token_required", "缺少实例令牌或管理令牌")

    register_dispatcher_lifecycle(application, cfg, store)

    # ------------------------------------------------------------------ 公共入口与健康检查
    @application.post(WEBHOOK_PATH)
    async def receive_tiktok_webhook(request: Request) -> Response:
        """Public TikTok callback: verify raw body, persist, ACK, then dispatch."""
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                if int(content_length) > int(cfg.webhook_max_body_bytes):
                    return Response(status_code=413)
            except ValueError:
                return Response(status_code=400)
        raw_body = await request.body()
        if len(raw_body) > int(cfg.webhook_max_body_bytes):
            return Response(status_code=413)
        channel_app = store.get_channel_app("tiktok", "production")
        if channel_app is None or not channel_app.get("app_key") or not channel_app.get("secret_cipher"):
            return Response(status_code=503)
        signature = (
            request.headers.get("authorization") or request.headers.get("x-tiktok-signature") or ""
        ).strip()
        if signature.lower().startswith("bearer "):
            signature = signature[7:].strip()
        app_secret = decrypt_secret(cfg, str(channel_app.get("secret_cipher") or ""))
        if not verify_tiktok_signature(
            app_key=str(channel_app.get("app_key") or ""),
            app_secret=app_secret,
            raw_body=raw_body,
            received_signature=signature,
        ):
            return Response(status_code=401)
        try:
            notification = parse_notification(raw_body)
        except WebhookPayloadError:
            return Response(status_code=400)
        shop = store.get_webhook_shop("tiktok", notification.platform_shop_id)
        try:
            payload_cipher = encrypt_secret(
                cfg,
                json.dumps(notification.payload, ensure_ascii=False, separators=(",", ":")),
            )
            payload_sha256 = hashlib.sha256(raw_body).hexdigest()
            store.create_webhook_event(
                channel="tiktok",
                notification_id=notification.notification_id,
                event_type_code=notification.event_type_code,
                event_type_name=notification.event_type_name,
                platform_shop_id=notification.platform_shop_id,
                instance_id=int(shop["instance_id"]) if shop else None,
                tenant_id=int(shop["tenant_id"]) if shop else None,
                store_id=int(shop["store_id"]) if shop else None,
                payload_cipher=payload_cipher,
                payload_sha256=payload_sha256,
                status="pending" if shop else "unroutable",
                next_attempt_at=0,
            )
        except Exception:  # noqa: BLE001 - persistence failure must trigger platform retry
            return Response(status_code=503)
        if not shop:
            store.audit(
                action="webhook.unroutable",
                actor="tiktok",
                summary=f"未知 TikTok 店铺 {notification.platform_shop_id}",
                payload={"notification_id": notification.notification_id},
            )
        return Response(status_code=200)

    @application.get("/api/v1/gateway/oauth/{channel}/callback")
    def oauth_callback(channel: str, request: Request, state: str = Query(default="")) -> RedirectResponse:
        channel_value = (channel or "").strip().lower()
        if not cfg.channel_supported(channel_value):
            raise _error(400, "gateway_channel_unsupported", "不支持的渠道")
        if state:
            state_hash = oauth_state_hash(cfg, state)
            record, reason = store.consume_oauth_state(
                state_hash, channel=channel_value, used_ip=_client_ip(request)
            )
            if record is None:
                status = 410 if reason in {"used", "expired"} else 400
                raise _error(
                    status,
                    f"gateway_oauth_state_{reason}",
                    {
                        "used": "授权 state 已被使用（重放被拒绝）",
                        "expired": "授权 state 已过期，请重新发起授权",
                        "channel_mismatch": "授权 state 与回调渠道不一致",
                        "not_found": "授权 state 无效",
                    }.get(reason, "授权 state 无效"),
                )
            instance = store.get_instance(int(record["instance_id"]))
            if instance is None or instance.get("status") != "active":
                raise _error(403, "gateway_instance_disabled", "实例已停用，不能完成授权")
            target = _safe_callback_url(str(instance.get("callback_url") or ""))
            if not target:
                target = _safe_callback_url(cfg.legacy_default_callback)
            if not target:
                raise _error(503, "gateway_callback_missing", "实例未配置回调地址")
            extra = {
                "gateway_instance_id": str(instance["id"]),
                "gateway_state": state,
                "gateway_channel": channel_value,
            }
            location = _append_query(target, {**dict(parse_qsl(request.url.query)), **extra})
            return RedirectResponse(url=location, status_code=302)
        if store.legacy_oauth_fallback_enabled() and cfg.legacy_default_callback:
            location = (
                f"{cfg.legacy_default_callback}?{request.url.query}"
                if request.url.query
                else cfg.legacy_default_callback
            )
            return RedirectResponse(url=location, status_code=307)
        raise _error(400, "gateway_oauth_state_required", "缺少一次性授权 state")

    def health_payload() -> dict[str, Any]:
        if cfg.purge_expired_on_health:
            store.purge_expired()
        return {
            "ok": True,
            "service": "erp-gateway",
            "version": "1.0.0",
            "time": utc_now(),
            "channel_apps": store.channel_app_count(),
            "instances": store.instance_counts(),
            "webhook": store.webhook_stats(),
            "storage": store.backend.describe(),
            "webhook_dispatch": {
                "enabled": cfg.webhook_dispatch_enabled,
                "global_concurrency": cfg.webhook_dispatch_global_concurrency,
                "tenant_concurrency": cfg.webhook_dispatch_tenant_concurrency,
                "store_concurrency": cfg.webhook_dispatch_store_concurrency,
                "lease_seconds": cfg.webhook_lease_seconds,
                "retry_max_seconds": cfg.webhook_retry_max_seconds,
            },
            "flags": {
                "instance_auth_enabled": store.instance_auth_enabled(),
                "legacy_tenant_admin_enabled": store.legacy_tenant_admin_enabled(),
                "legacy_oauth_fallback_enabled": store.legacy_oauth_fallback_enabled(),
            },
        }

    @application.get("/healthz")
    def healthz() -> dict[str, Any]:
        return health_payload()

    @application.get("/api/v1/gateway/health")
    def gateway_health() -> dict[str, Any]:
        return health_payload()

    @application.get("/metrics", include_in_schema=False)
    def gateway_metrics(request: Request) -> Response:
        verify_gateway_metrics_access(cfg, request)
        return Response(
            content=metrics.render(store, version=application.version),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    ctx = GatewayAppContext(
        cfg=cfg,
        store=store,
        require_admin=require_admin,
        require_instance=require_instance,
        limit_instance=limit_instance,
        scope_check=scope_check,
        store_check=store_check,
        channel_app_payload=channel_app_payload,
        require_channel_app_access=require_channel_app_access,
    )
    register_instance_routes(application, ctx)
    register_admin_routes(application, ctx)

    return application


__all__ = ["GatewayError", "_resolve_host_ips", "create_app", "urlopen"]
