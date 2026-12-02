"""TikTok Webhook 告警阈值判定与持续时长状态评估。"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import select

from app.modules.ops.webhook_collectors import _safe_int, _utc_now

logger = logging.getLogger("ventasync.ops.webhook")

ALERT_WEBHOOK_E2E_P95 = "webhook_e2e_p95_high"
ALERT_WEBHOOK_PENDING_STALE = "webhook_pending_stale"
ALERT_WEBHOOK_DEAD = "webhook_refresh_dead"
ALERT_WEBHOOK_UNROUTABLE = "webhook_unroutable"
ALERT_WEBHOOK_REDIS = "webhook_redis_publish_failed"
WEBHOOK_ALERT_TYPES = (
    ALERT_WEBHOOK_E2E_P95,
    ALERT_WEBHOOK_PENDING_STALE,
    ALERT_WEBHOOK_DEAD,
    ALERT_WEBHOOK_UNROUTABLE,
    ALERT_WEBHOOK_REDIS,
)
E2E_P95_THRESHOLD_MS = 120_000
E2E_SUSTAIN_SECONDS = 300
E2E_MIN_SAMPLES = 5
PENDING_STALE_SECONDS = 120
LOW_TRAFFIC_MAX_EVENTS = 10
WEBHOOK_ALERT_WINDOW_SECONDS = 300
ALERT_CHECK_INTERVAL_SECONDS = 60
SUSTAIN_KEY_PREFIX = "vs:ops:webhook:sustain"

_last_alert_check_at: datetime | None = None


def _wm():
    from app.modules.ops import webhook_metrics as wm

    return wm


def evaluate_alert_conditions(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    """根据指标生成告警条件（纯函数，供调度与单测）。"""
    conditions: list[dict[str, Any]] = []
    gateway = payload.get("gateway") or {}
    redis = payload.get("redis") or {}
    unroutable_recent = gateway.get("unroutable_recent")
    if unroutable_recent is not None and _safe_int(unroutable_recent) > 0:
        conditions.append(
            {
                "tenant_id": None,
                "instance_id": None,
                "alert_type": ALERT_WEBHOOK_UNROUTABLE,
                "severity": "critical",
                "message": f"TikTok Webhook 窗口内出现 unroutable 事件 {unroutable_recent} 条",
                "value": str(unroutable_recent),
                "threshold": "0",
            }
        )
    gateway_dead = _safe_int(gateway.get("dead"))
    if gateway_dead > 0:
        conditions.append(
            {
                "tenant_id": None,
                "instance_id": None,
                "alert_type": ALERT_WEBHOOK_DEAD,
                "severity": "critical",
                "message": f"Gateway TikTok Webhook dead 事件 {gateway_dead} 条",
                "value": str(gateway_dead),
                "threshold": "0",
            }
        )
    if not redis.get("available") or _safe_int(redis.get("publish_failed")) > 0:
        detail = (
            "Redis 不可用"
            if not redis.get("available")
            else f"outbox failed {redis.get('publish_failed')} 条"
        )
        conditions.append(
            {
                "tenant_id": None,
                "instance_id": None,
                "alert_type": ALERT_WEBHOOK_REDIS,
                "severity": "critical" if not redis.get("available") else "warning",
                "message": f"TikTok Webhook Redis 发布失败/不可用：{detail}",
                "value": str(redis.get("publish_failed") or 0),
                "threshold": "0",
            }
        )
    for tenant in payload.get("tenants") or []:
        if (
            tenant.get("error")
            or tenant.get("stale") is True
            or tenant.get("data_source") in {"independent_unreported", "agent_stale"}
        ):
            continue
        tenant_id = _safe_int(tenant.get("tenant_id"))
        instance_id = _safe_int(tenant.get("instance_id"))
        p95 = tenant.get("end_to_end_p95_ms")
        samples = _safe_int(tenant.get("end_to_end_samples"))
        if (
            p95 is not None
            and float(p95) > E2E_P95_THRESHOLD_MS
            and samples >= E2E_MIN_SAMPLES
        ):
            conditions.append(
                {
                    "tenant_id": tenant_id,
                    "instance_id": instance_id,
                    "alert_type": ALERT_WEBHOOK_E2E_P95,
                    "severity": "warning",
                    "message": (
                        f"TikTok Webhook 端到端 P95 {round(float(p95) / 1000, 1)}s 持续超过 120s"
                    ),
                    "value": f"{round(float(p95) / 1000, 1)}s",
                    "threshold": f"{int(E2E_P95_THRESHOLD_MS / 1000)}s",
                }
            )
        oldest = tenant.get("oldest_pending_age_seconds")
        received = _safe_int(tenant.get("events_received"))
        if (
            oldest is not None
            and float(oldest) > PENDING_STALE_SECONDS
            and received <= LOW_TRAFFIC_MAX_EVENTS
            and _safe_int(tenant.get("orders_pending")) > 0
        ):
            conditions.append(
                {
                    "tenant_id": tenant_id,
                    "instance_id": instance_id,
                    "alert_type": ALERT_WEBHOOK_PENDING_STALE,
                    "severity": "warning",
                    "message": (
                        f"低流量下 TikTok 订单最老待刷新 {int(float(oldest))}s（阈值 120s）"
                    ),
                    "value": f"{int(float(oldest))}s",
                    "threshold": f"{PENDING_STALE_SECONDS}s",
                }
            )
        if _safe_int(tenant.get("orders_dead")) > 0:
            conditions.append(
                {
                    "tenant_id": tenant_id,
                    "instance_id": instance_id,
                    "alert_type": ALERT_WEBHOOK_DEAD,
                    "severity": "critical",
                    "message": f"TikTok 订单刷新进入 dead：{tenant.get('orders_dead')} 条",
                    "value": str(tenant.get("orders_dead")),
                    "threshold": "0",
                }
            )
        if _safe_int(tenant.get("outbox_failed")) > 0:
            conditions.append(
                {
                    "tenant_id": tenant_id,
                    "instance_id": instance_id,
                    "alert_type": ALERT_WEBHOOK_REDIS,
                    "severity": "warning",
                    "message": f"租户 outbox 发布失败：{tenant.get('outbox_failed')} 条",
                    "value": str(tenant.get("outbox_failed")),
                    "threshold": "0",
                }
            )
    return conditions


def _sustained(
    instance_id: int,
    alert_type: str,
    *,
    active: bool,
    now: datetime,
) -> bool:
    """用 Redis 首次命中时间判断持续时长；Redis 不可用时返回 False（不误报）。"""
    try:
        from app.core.redis import cache_redis

        client = cache_redis()
        key = f"{SUSTAIN_KEY_PREFIX}:{instance_id}:{alert_type}"
        if not active:
            client.delete(key)
            return False
        first = client.get(key)
        if first is None:
            client.set(key, int(now.timestamp()), ex=E2E_SUSTAIN_SECONDS * 3)
            return False
        return now.timestamp() - float(first) >= E2E_SUSTAIN_SECONDS
    except Exception:  # noqa: BLE001 - 状态存储不可用时宁可不告警
        return False


def check_webhook_alerts(center, *, force: bool = False, now: datetime | None = None) -> int:
    """调度进程周期调用：生成/恢复 TikTok Webhook 告警，复用既有节点告警合并。"""
    global _last_alert_check_at
    moment = now or _utc_now()
    if not force and _last_alert_check_at is not None:
        if (moment - _last_alert_check_at).total_seconds() < ALERT_CHECK_INTERVAL_SECONDS:
            return 0
    from app.core.config import settings
    from app.core.leader import claim_periodic_slot

    if not force and settings.is_production:
        if not claim_periodic_slot("ops:webhook_alerts", ALERT_CHECK_INTERVAL_SECONDS):
            _last_alert_check_at = moment
            return 0
    _last_alert_check_at = moment
    try:
        payload = _wm().webhook_metrics(center, window_seconds=WEBHOOK_ALERT_WINDOW_SECONDS)
    except Exception:  # noqa: BLE001 - 告警评估失败不能影响调度轮次
        logger.exception("TikTok Webhook 指标聚合失败，跳过告警")
        return 0
    conditions = evaluate_alert_conditions(payload)
    try:
        from app.modules.ops.models_center import ServerNode
        from app.modules.ops.service import _resolve_alerts, _upsert_alert

        nodes = center.execute(select(ServerNode).order_by(ServerNode.id.asc())).scalars().all()
        first_node_by_instance: dict[int, ServerNode] = {}
        for node in nodes:
            first_node_by_instance.setdefault(int(node.instance_id), node)
        active_by_node: dict[int, set[str]] = defaultdict(set)
        created = 0
        first_global_node: ServerNode | None = nodes[0] if nodes else None
        for condition in conditions:
            instance_id = _safe_int(condition.get("instance_id"))
            node = first_node_by_instance.get(instance_id) if instance_id else first_global_node
            if node is None:
                continue
            alert_type = str(condition["alert_type"])
            active_by_node[int(node.id)].add(alert_type)
            if alert_type == ALERT_WEBHOOK_E2E_P95:
                if not _sustained(
                    instance_id or int(node.instance_id),
                    alert_type,
                    active=True,
                    now=moment,
                ):
                    continue
            _upsert_alert(
                center,
                node,
                alert_type,
                str(condition["severity"]),
                str(condition["message"]),
                str(condition["value"]),
                str(condition["threshold"]),
                moment,
            )
            created += 1
        # 条件未命中的节点恢复对应告警；P95 同时清理持续状态
        for node in nodes:
            active = active_by_node.get(int(node.id), set())
            for alert_type in WEBHOOK_ALERT_TYPES:
                if alert_type in active:
                    continue
                _resolve_alerts(center, node, (alert_type,), moment)
                if alert_type == ALERT_WEBHOOK_E2E_P95:
                    _sustained(int(node.instance_id), alert_type, active=False, now=moment)
        center.commit()
        return created
    except Exception:  # noqa: BLE001 - 告警写入失败不阻塞调度
        logger.exception("TikTok Webhook 告警评估失败")
        return 0
