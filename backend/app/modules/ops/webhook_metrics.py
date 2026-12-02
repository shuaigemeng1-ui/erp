"""TikTok Webhook 平台侧可观测性聚合与告警（task-42）。

采集实现与告警逻辑已拆分至：
* :mod:`app.modules.ops.webhook_collectors`：Gateway / Redis / 租户队列采集
* :mod:`app.modules.ops.webhook_alerts`：告警阈值判定与持续时长检查
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from app.core import request_metrics as core_metrics
from app.core.config import settings as settings
from app.modules.ops.webhook_alerts import (
    ALERT_CHECK_INTERVAL_SECONDS as ALERT_CHECK_INTERVAL_SECONDS,
)
from app.modules.ops.webhook_alerts import (
    ALERT_WEBHOOK_DEAD,
    ALERT_WEBHOOK_E2E_P95,
    ALERT_WEBHOOK_PENDING_STALE,
    ALERT_WEBHOOK_REDIS,
    ALERT_WEBHOOK_UNROUTABLE,
    E2E_MIN_SAMPLES,
    E2E_P95_THRESHOLD_MS,
    E2E_SUSTAIN_SECONDS,
    LOW_TRAFFIC_MAX_EVENTS,
    PENDING_STALE_SECONDS,
    WEBHOOK_ALERT_TYPES,
    check_webhook_alerts,
    evaluate_alert_conditions,
)
from app.modules.ops.webhook_alerts import (
    SUSTAIN_KEY_PREFIX as SUSTAIN_KEY_PREFIX,
)
from app.modules.ops.webhook_alerts import (
    WEBHOOK_ALERT_WINDOW_SECONDS as WEBHOOK_ALERT_WINDOW_SECONDS,
)
from app.modules.ops.webhook_alerts import (
    _sustained as _sustained,
)
from app.modules.ops.webhook_collectors import (
    AGENT_REPORT_STALE_SECONDS,
    DEFAULT_WINDOW_SECONDS,
    MAX_EVENT_WINDOW_ROWS,
    MAX_QUEUE_ROWS,
    MIN_WINDOW_SECONDS,
    PENDING_STATUSES,
    WEBHOOK_CHANNEL,
    _as_datetime,
    _collect_independent_tenant_metrics,
    _collect_tenant_metrics,
    _duration_ms,
    _empty_totals,
    _gateway_metrics,
    _group_count_rows,
    _group_queue_rows,
    _instance_rows,
    _iso,
    _latest_iso,
    _normalize_window,
    _rate,
    _redis_memory,
    _redis_metrics,
    _row_value,
    _safe_int,
    _summarize_queue,
    _utc_now,
    collect_tenant_webhook_snapshot,
    is_independent_instance,
)
from app.modules.ops.webhook_collectors import (
    MAX_WINDOW_SECONDS as MAX_WINDOW_SECONDS,
)

# 兼容参考未使用警告抑制（门面供外部与单测直接引用）
_COLLECTOR_EXPORTS = (
    AGENT_REPORT_STALE_SECONDS,
    MAX_EVENT_WINDOW_ROWS,
    MAX_QUEUE_ROWS,
    MIN_WINDOW_SECONDS,
    PENDING_STATUSES,
    _as_datetime,
    _duration_ms,
    _group_count_rows,
    _group_queue_rows,
    _latest_iso,
    _redis_memory,
    _row_value,
    _summarize_queue,
    collect_tenant_webhook_snapshot,
)

logger = logging.getLogger("ventasync.ops.webhook")


def webhook_metrics(
    center,
    *,
    window_seconds: int = DEFAULT_WINDOW_SECONDS,
    tenant_id: int | None = None,
    store_id: int | None = None,
) -> dict[str, Any]:
    """平台只读 Webhook 指标：租户库聚合 + Gateway 管理接口 + Redis 内存。"""
    window = _normalize_window(window_seconds)
    now = _utc_now()
    since = now - timedelta(seconds=window)
    tenants: list[dict[str, Any]] = []
    for instance, tenant_name in _instance_rows(center, tenant_id):
        try:
            if is_independent_instance(instance):
                tenant_payload = _collect_independent_tenant_metrics(
                    center,
                    instance=instance,
                    tenant_name=tenant_name,
                    window_seconds=window,
                    now=now,
                    store_id=store_id,
                )
            else:
                tenant_payload = _collect_tenant_metrics(
                    center,
                    tenant_id=int(instance.tenant_id),
                    tenant_name=tenant_name,
                    instance_id=int(instance.id),
                    instance_name=str(instance.name or ""),
                    instance_status=str(instance.status or ""),
                    since=since,
                    now=now,
                    store_id=store_id,
                )
            tenants.append(tenant_payload)
        except Exception as exc:  # noqa: BLE001 - 单租户库故障不影响其他租户
            logger.warning(
                "TikTok Webhook 指标聚合失败 tenant=%s: %s", instance.tenant_id, exc
            )
            tenants.append(
                {
                    "tenant_id": str(instance.tenant_id),
                    "tenant_name": tenant_name,
                    "instance_id": str(instance.id),
                    "instance_name": str(instance.name or ""),
                    "instance_status": str(instance.status or ""),
                    "error": f"{type(exc).__name__}: {str(exc)[:200]}",
                    "stores": [],
                }
            )

    totals = _empty_totals()
    durations: list[float] = []
    reported_samples = 0
    reported_p95s: list[float] = []
    for tenant in tenants:
        if (
            tenant.get("error")
            or tenant.get("stale") is True
            or tenant.get("data_source") in {"independent_unreported", "agent_stale"}
        ):
            continue
        for key in (
            "events_received",
            "events_pending",
            "events_failed",
            "orders_pending",
            "orders_written",
            "refresh_completed",
            "orders_dead",
            "outbox_failed",
        ):
            totals[key] += _safe_int(tenant.get(key))
        for key in ("oldest_pending_age_seconds",):
            value = tenant.get(key)
            if value is not None:
                totals[key] = max(totals[key] or 0, _safe_int(value))
        watermark = tenant.get("backfill_watermark")
        if watermark and (not totals["backfill_watermark"] or watermark > totals["backfill_watermark"]):
            totals["backfill_watermark"] = watermark
        durations.extend(tenant.get("_e2e_durations_ms") or [])
        sample_count = _safe_int(tenant.get("end_to_end_samples"))
        if sample_count > 0:
            reported_samples += sample_count
            p95_val = tenant.get("end_to_end_p95_ms")
            if p95_val is not None:
                reported_p95s.append(float(p95_val))
    if durations:
        totals["end_to_end_samples"] = len(durations)
        totals["end_to_end_p95_ms"] = round(float(core_metrics.percentile(durations, 0.95)), 1)
    else:
        totals["end_to_end_samples"] = reported_samples
        totals["end_to_end_p95_ms"] = (
            round(max(reported_p95s), 1) if reported_p95s else None
        )
    totals["refresh_success_rate"] = _rate(
        totals["refresh_completed"], totals["refresh_completed"] + totals["orders_dead"]
    )
    for tenant in tenants:
        tenant.pop("_e2e_durations_ms", None)
        for store in tenant.get("stores", []):
            store.pop("_e2e_durations_ms", None)

    gateway = _gateway_metrics(window)
    redis = _redis_metrics()
    redis["publish_failed"] = totals["outbox_failed"]
    redis["publish_failed_source"] = "tenant outbox_events.status=failed（代理指标）"
    return {
        "checked_at": _iso(now),
        "window_seconds": window,
        "filters": {
            "tenant_id": str(tenant_id) if tenant_id is not None else None,
            "store_id": str(store_id) if store_id is not None else None,
        },
        "gateway": gateway,
        "totals": totals,
        "tenants": tenants,
        "redis": redis,
        "notes": [
            "事件已接收取租户 webhook_events.received_at 窗口计数；订单待刷新取 tiktok_order_refresh_queue 当前积压；"
            "订单已写入取 orders 表窗口内更新时间计数。",
            "端到端 P95 取刷新队列 created_at→updated_at（事件落库与入队同事务）；最老待刷新按队列 updated_at 计算。",
            "Gateway 事件计数通过网关只读 admin webhook-stats 拉取；验签失败/重复/P95 网关未暴露时展示为不可用。",
            "Redis 429 未独立计数；发布失败使用租户 outbox_events failed 代理。",
            "独立部署实例（deployment_mode=independent）不读取中心本地库，指标由实例侧 Agent 定期采集上报。",
        ],
    }


__all__ = [
    "ALERT_WEBHOOK_DEAD",
    "ALERT_WEBHOOK_E2E_P95",
    "ALERT_WEBHOOK_PENDING_STALE",
    "ALERT_WEBHOOK_REDIS",
    "ALERT_WEBHOOK_UNROUTABLE",
    "E2E_MIN_SAMPLES",
    "E2E_P95_THRESHOLD_MS",
    "E2E_SUSTAIN_SECONDS",
    "LOW_TRAFFIC_MAX_EVENTS",
    "PENDING_STALE_SECONDS",
    "WEBHOOK_ALERT_TYPES",
    "WEBHOOK_CHANNEL",
    "check_webhook_alerts",
    "evaluate_alert_conditions",
    "webhook_metrics",
]
