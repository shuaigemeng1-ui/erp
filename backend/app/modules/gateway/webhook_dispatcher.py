"""独立集成网关 TikTok Webhook 并发分发与后台清理协程。"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Mapping
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request as UrlRequest

from fastapi import FastAPI

from app.modules.gateway.config import GatewayConfig
from app.modules.gateway.network import (
    _gw_app,
    _parse_webhook_receipt,
    _receipt_error,
    _retry_after_seconds,
    _safe_callback_url,
    _webhook_retry_delay,
)
from app.modules.gateway.schemas import GatewayError
from app.modules.gateway.security import decrypt_secret
from app.modules.gateway.store import GatewayStore, epoch_now
from app.modules.gateway.webhook import (
    relay_signature,
    tenant_relay_url,
    webhook_idempotency_key,
)

logger = logging.getLogger("ventasync.gateway")


def deliver_webhook_event(
    cfg: GatewayConfig,
    store: GatewayStore,
    event: Mapping[str, Any],
    lease_token: str,
) -> None:
    """单次投递：保留真实 HTTP 状态码/Retry-After，按租约回写结果。"""
    event_id = int(event["id"])
    attempts = max(1, int(event.get("attempts") or 1))
    started = time.perf_counter()

    def _elapsed_ms() -> int:
        return max(0, int((time.perf_counter() - started) * 1000))

    def _retry(status_code: int, failure_class: str, error: str, retry_after: int | None) -> None:
        delay = _webhook_retry_delay(cfg, attempts, retry_after)
        if failure_class in {"mapping_missing", "persist_failed"}:
            logger.warning(
                "webhook delivery alert event_id=%s class=%s status=%s delay=%ss error=%s",
                event_id,
                failure_class,
                status_code,
                delay,
                error[:300],
            )
        store.complete_webhook_event(
            event_id,
            lease_token,
            status="pending",
            status_code=status_code,
            latency_ms=_elapsed_ms(),
            next_attempt_at=epoch_now() + delay,
            last_error=error,
            failure_class=failure_class,
        )

    def _dead(status_code: int, failure_class: str, error: str) -> None:
        store.complete_webhook_event(
            event_id,
            lease_token,
            status="dead",
            status_code=status_code,
            latency_ms=_elapsed_ms(),
            last_error=error,
            failure_class=failure_class,
        )

    if not cfg.webhook_relay_secret:
        _retry(0, "config", "GATEWAY_WEBHOOK_RELAY_SECRET is not configured", None)
        return
    instance_id = event.get("instance_id")
    instance = store.get_instance(int(instance_id)) if instance_id else None
    if instance is None:
        _dead(0, "mapping", "instance not found")
        return
    relay_url = tenant_relay_url(str(instance.get("callback_url") or ""))
    if not relay_url:
        _dead(0, "mapping", "tenant relay url missing")
        return
    try:
        relay_url = _safe_callback_url(relay_url)
    except GatewayError as exc:
        _dead(0, "mapping", f"unsafe tenant relay url: {exc.message}")
        return
    try:
        raw_body = decrypt_secret(cfg, str(event.get("payload_cipher") or "")).encode("utf-8")
    except Exception:  # noqa: BLE001 - 密钥/密文损坏属于永久坏报文
        _dead(0, "payload_permanent", "payload decrypt failed")
        return
    timestamp = str(epoch_now())
    signature = relay_signature(
        relay_secret=cfg.webhook_relay_secret,
        timestamp=timestamp,
        raw_body=raw_body,
    )
    notification_id = str(event.get("notification_id") or event_id)
    request = UrlRequest(
        relay_url,
        data=raw_body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Idempotency-Key": webhook_idempotency_key(
                channel=str(event.get("channel") or "tiktok"),
                notification_id=notification_id,
            ),
            "X-Gateway-Notification-Id": notification_id,
            "X-Gateway-Instance-Id": str(instance.get("id") or ""),
            "X-Gateway-Tenant-Id": str(instance.get("tenant_id") or ""),
            "X-Gateway-Event-Id": notification_id,
            "X-Gateway-Timestamp": timestamp,
            "X-Gateway-Signature": signature,
        },
    )
    status_code = 0
    failure_class = ""
    last_error = ""
    retry_after: int | None = None
    response_body = b""
    try:
        with _gw_app().urlopen(request, timeout=cfg.webhook_delivery_timeout_seconds) as response:
            status_code = int(response.status)
            response_body = response.read(65536)
    except HTTPError as exc:  # 关键：urllib 把 4xx/5xx 抛成 HTTPError，不能归为 0
        status_code = int(exc.code or 0)
        headers = exc.headers
        retry_after = _retry_after_seconds(
            headers.get("Retry-After") if headers is not None else None
        )
        try:
            response_body = exc.read(65536)
            body_text = response_body.decode("utf-8", "replace").strip()
        except Exception:  # noqa: BLE001
            body_text = ""
        last_error = f"tenant relay HTTP {status_code}" + (
            f": {body_text[:500]}" if body_text else ""
        )
    except (URLError, TimeoutError, OSError) as exc:
        status_code = 0
        failure_class = "network"
        last_error = f"tenant relay network error: {exc}"
    except Exception as exc:  # noqa: BLE001 - 单个事件异常不能杀死 dispatcher
        status_code = 0
        failure_class = "network"
        last_error = f"tenant relay error: {exc}"

    # 租户 relay 严格回执：只有 received=true 或 duplicate=true 才算已交付；
    # 200 也可能是 mapping_missing/persist_failed，不能只看 HTTP 2xx。
    receipt = _parse_webhook_receipt(response_body)
    if receipt is not None and (
        receipt.get("received") is True or receipt.get("duplicate") is True
    ):
        store.complete_webhook_event(
            event_id,
            lease_token,
            status="delivered",
            status_code=status_code,
            latency_ms=_elapsed_ms(),
            delivered=True,
        )
        return
    if receipt is not None and receipt.get("mapping_missing") is True:
        _retry(status_code, "mapping_missing", _receipt_error(receipt), retry_after)
        return
    if receipt is not None and str(receipt.get("reason") or "") == "persist_failed":
        _retry(status_code, "persist_failed", _receipt_error(receipt), retry_after)
        return
    if 200 <= status_code < 300 or status_code == 409:
        _retry(status_code, "invalid_receipt", _receipt_error(receipt), retry_after)
        return
    if not failure_class:
        if status_code in {400, 404, 410, 413, 422}:
            failure_class = "payload_permanent" if status_code in {400, 413, 422} else "mapping"
        elif status_code in {401, 403}:
            failure_class = "auth"
        elif status_code == 429:
            failure_class = "rate_limit"
        elif status_code >= 500:
            failure_class = "server"
        else:
            failure_class = "unknown"
    if receipt is not None:
        last_error = _receipt_error(receipt)
    last_error = last_error or f"tenant relay HTTP {status_code}"
    if failure_class in {"payload_permanent", "mapping"}:
        _dead(status_code, failure_class, last_error)
        return
    _retry(status_code, failure_class, last_error, retry_after)


def register_dispatcher_lifecycle(
    application: FastAPI, cfg: GatewayConfig, store: GatewayStore
) -> None:
    """绑定独立网关启动/停机后台协程（并发 Webhook 分发与定期清理）。"""

    def _deliver(event: Mapping[str, Any], lease_token: str) -> None:
        deliver_webhook_event(cfg, store, event, lease_token)

    async def _webhook_dispatcher_loop() -> None:
        interval = max(1, int(cfg.webhook_dispatch_interval_seconds or 2))
        global_limit = max(1, int(cfg.webhook_dispatch_global_concurrency))
        tenant_limit = max(1, int(cfg.webhook_dispatch_tenant_concurrency))
        store_limit = max(1, int(cfg.webhook_dispatch_store_concurrency))
        tasks: set[asyncio.Task[Any]] = set()
        application.state.webhook_dispatch_tasks = tasks
        task_meta: dict[asyncio.Task[Any], tuple[int, str]] = {}
        tenant_in_flight: dict[int, int] = {}
        store_in_flight: dict[str, int] = {}

        def _done(task: asyncio.Task[Any]) -> None:
            tasks.discard(task)
            meta = task_meta.pop(task, None)
            if meta is not None:
                tenant_id, store_key = meta
                tenant_in_flight[tenant_id] = max(0, tenant_in_flight.get(tenant_id, 0) - 1)
                store_in_flight[store_key] = max(0, store_in_flight.get(store_key, 0) - 1)
            try:
                task.exception()
            except Exception:  # noqa: BLE001 - 已由单事件投递捕获，这里只消费异常
                pass

        while True:
            try:
                if cfg.webhook_dispatch_enabled:
                    while len(tasks) < global_limit:
                        capacity = global_limit - len(tasks)
                        claimed = await asyncio.to_thread(
                            store.claim_webhook_events,
                            limit=min(capacity, cfg.webhook_claim_batch_size),
                            lease_seconds=cfg.webhook_lease_seconds,
                            tenant_limit=tenant_limit,
                            store_limit=store_limit,
                            tenant_in_flight=dict(tenant_in_flight),
                            store_in_flight=dict(store_in_flight),
                        )
                        if not claimed:
                            break
                        for event in claimed:
                            tenant_id = int(event.get("tenant_id") or 0)
                            store_key = (
                                f"{event.get('channel') or ''}:{event.get('platform_shop_id') or ''}"
                            )
                            tenant_in_flight[tenant_id] = tenant_in_flight.get(tenant_id, 0) + 1
                            store_in_flight[store_key] = store_in_flight.get(store_key, 0) + 1
                            task = asyncio.create_task(
                                asyncio.to_thread(
                                    _deliver,
                                    event,
                                    str(event.get("lease_token") or ""),
                                )
                            )
                            tasks.add(task)
                            task_meta[task] = (tenant_id, store_key)
                            task.add_done_callback(_done)
                        if len(tasks) >= global_limit:
                            break
                if len(tasks) >= global_limit:
                    await asyncio.sleep(0.05)
                elif tasks:
                    await asyncio.sleep(0.05 if not cfg.webhook_dispatch_enabled else min(0.2, interval))
                else:
                    await asyncio.sleep(interval)
            except Exception:  # noqa: BLE001 - dispatcher 必须持续运行
                await asyncio.sleep(interval)

    async def _purge_loop() -> None:
        while True:
            try:
                await asyncio.sleep(60)
                await asyncio.to_thread(store.purge_expired)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 定时清理不中断网关运行
                logger.warning("网关定时清理过期锁/限流失败", exc_info=True)

    @application.on_event("startup")
    async def _start_webhook_dispatcher() -> None:
        application.state.webhook_deliver_event = _deliver
        application.state.webhook_dispatch_config = {
            "enabled": cfg.webhook_dispatch_enabled,
            "global_concurrency": cfg.webhook_dispatch_global_concurrency,
            "tenant_concurrency": cfg.webhook_dispatch_tenant_concurrency,
            "store_concurrency": cfg.webhook_dispatch_store_concurrency,
            "lease_seconds": cfg.webhook_lease_seconds,
            "retry_max_seconds": cfg.webhook_retry_max_seconds,
        }
        application.state.purge_task = asyncio.create_task(_purge_loop())
        if not cfg.webhook_dispatch_enabled:
            return
        task = asyncio.create_task(_webhook_dispatcher_loop())
        application.state.webhook_dispatcher_task = task

    @application.on_event("shutdown")
    async def _stop_webhook_dispatcher() -> None:
        for attr in ("purge_task", "webhook_dispatcher_task"):
            task = getattr(application.state, attr, None)
            if task is not None:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001 - shutdown best effort
                    pass
        # 优雅停机：取消在途协程；已领取但未完成的 DB lease 到期后由另一实例回收。
        children = list(getattr(application.state, "webhook_dispatch_tasks", set()))
        for child in children:
            child.cancel()
        if children:
            await asyncio.wait(children, timeout=min(10, max(1, cfg.webhook_lease_seconds - 1)))
