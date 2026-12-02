"""服务器节点、指标查询、探测、告警与中心维护领域服务。"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import uuid
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any

from app.core.config import settings
from app.core.errors import AppError, ErrorCode
from app.modules.ops import repository as ops_repo
from app.modules.ops.instance_service import _iso, _now, _safe_int, get_instance
from app.modules.ops.models_center import AlertEvent, NodeMetricSample, ServerNode
from app.modules.ops.schemas import NodeEnrollIn, TelemetryPayload

logger = logging.getLogger("ventasync.ops")

ENROLL_TOKEN_TTL_MINUTES = 30
OFFLINE_AFTER_SECONDS = 90
METRIC_RETENTION_DAYS = 7
ALERT_REMIND_SECONDS = 30 * 60

ALERT_CPU = "cpu_high"
ALERT_MEMORY = "memory_high"
ALERT_DISK = "disk_high"
ALERT_AGENT = "agent_offline"
ALERT_PUBLIC = "public_unreachable"
ALERT_CERT = "cert_expiring"
ALERT_BACKUP = "backup_overdue"

TARGETS = (("root", "/"), ("healthz", "/healthz"))


def legacy_sha256_token_hash(token: str) -> str:
    return hashlib.sha256((token or "").strip().encode("utf-8")).hexdigest()


def hash_token(token: str) -> str:
    """使用密钥域隔离的 HMAC-SHA256 存储节点令牌摘要。"""
    from app.core.config import settings

    normalized = (token or "").strip()
    digest = hmac.new(
        settings.secret_key_bytes,
        b"ventasync-node-token|" + normalized.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"hmac:v1:{digest}"


def find_node_by_token(center, token: str, *, for_update: bool = False) -> ServerNode | None:
    """先按 HMAC 摘要查找；未命中时兼容旧版无盐 SHA-256 并在命中后原地升级摘要。"""
    normalized = (token or "").strip()
    if not normalized:
        return None
    hmac_hash = hash_token(normalized)
    node = ops_repo.get_node_by_token_hash(center, hmac_hash, for_update=for_update)
    if node is not None:
        return node
    legacy_hash = legacy_sha256_token_hash(normalized)
    node = ops_repo.get_node_by_token_hash(center, legacy_hash, for_update=for_update)
    if node is not None:
        node.token_hash = hmac_hash
        center.add(node)
        center.flush()
    return node


def effective_node_status(node: ServerNode, now: datetime | None = None) -> str:
    if node.status == "pending" and node.enrolled_at is None:
        return "pending"
    if node.last_seen_at is None:
        return "unknown"
    current = now or _now()
    if current - node.last_seen_at > timedelta(seconds=OFFLINE_AFTER_SECONDS):
        return "offline"
    return "online"


def _latest_metric(center, node_id: int) -> NodeMetricSample | None:
    return ops_repo.get_latest_metric(center, node_id)


def _metric_payload(row: NodeMetricSample | None) -> dict[str, Any] | None:
    if row is None:
        return None
    from app.modules.ops import monitoring

    return {
        "sampled_at": _iso(row.sampled_at),
        "received_at": _iso(row.received_at),
        "cpu_percent": float(row.cpu_percent or 0),
        "load1": float(row.load1 or 0),
        "load5": float(row.load5 or 0),
        "load15": float(row.load15 or 0),
        "memory_total_mb": int(row.memory_total_mb or 0),
        "memory_used_mb": int(row.memory_used_mb or 0),
        "memory_available_mb": int(row.memory_available_mb or 0),
        "memory_percent": float(row.memory_percent or 0),
        "swap_total_mb": int(row.swap_total_mb or 0),
        "swap_used_mb": int(row.swap_used_mb or 0),
        "disks": row.disks or [],
        "data_disk": monitoring.data_disk_summary(row.disks),
        "network": row.network or {},
        "services": row.services or {},
        "public_ip": row.public_ip or "",
    }


def node_payload(node: ServerNode, *, metric: NodeMetricSample | None = None) -> dict[str, Any]:
    latest = metric if metric is not None else None
    return {
        "id": str(node.id),
        "instance_id": str(node.instance_id),
        "tenant_id": str(node.tenant_id),
        "node_uuid": node.node_uuid,
        "hostname": node.hostname,
        "os_name": node.os_name,
        "arch": node.arch,
        "cpu_cores": int(node.cpu_cores or 0),
        "memory_total_mb": int(node.memory_total_mb or 0),
        "disk_total_gb": int(node.disk_total_gb or 0),
        "internal_ips": node.internal_ips or [],
        "configured_public_ip": node.configured_public_ip,
        "observed_public_ip": node.observed_public_ip,
        "agent_version": node.agent_version or "",
        "executor_version": node.executor_version or "",
        "protocol_version": _safe_int(node.protocol_version),
        "capabilities": node.capabilities_json or [],
        "app_version": node.app_version or "",
        "actual_version": node.app_version or "",
        "db_version": node.db_version or "",
        "status": effective_node_status(node),
        "enrolled_at": _iso(node.enrolled_at),
        "last_seen_at": _iso(node.last_seen_at),
        "last_heartbeat_at": _iso(node.last_heartbeat_at),
        "last_metrics_at": _iso(node.last_metrics_at),
        "ssh_host": node.ssh_host or "",
        "ssh_host_fingerprint": node.ssh_host_fingerprint or "",
        "ssh_fingerprint_algorithm": node.ssh_fingerprint_algorithm or "",
        "ssh_host_fingerprint_verified_at": _iso(node.ssh_host_fingerprint_verified_at),
        "latest_metric": _metric_payload(latest),
    }


def create_node_enrollment(center, instance_id: int, *, actor_user_id: int) -> dict[str, Any]:
    from app.shared.platform_audit import record_platform_audit

    instance = get_instance(center, instance_id)
    now = _now()
    node_uuid = str(uuid.uuid4())
    enrollment_token = secrets.token_urlsafe(32)
    expires_at = now + timedelta(minutes=ENROLL_TOKEN_TTL_MINUTES)

    # 同一实例复用未完成接入的 pending 占位槽位，避免重复点击堆积空节点并让旧未用令牌失效
    pending_rows = ops_repo.list_pending_nodes_by_instance(center, instance.id)
    if pending_rows:
        node = pending_rows[0]
        node.node_uuid = node_uuid
        node.token_hash = hash_token(enrollment_token)
        node.enrollment_expires_at = expires_at
        node.updated_at = now
        for stale in pending_rows[1:]:
            center.delete(stale)
    else:
        node = ServerNode(
            instance_id=instance.id,
            tenant_id=instance.tenant_id,
            node_uuid=node_uuid,
            status="pending",
            token_hash=hash_token(enrollment_token),
            enrollment_expires_at=expires_at,
            created_at=now,
            updated_at=now,
        )
        center.add(node)
    center.flush()
    record_platform_audit(
        center,
        actor_user_id=actor_user_id,
        action="instance.node.enroll_token",
        resource_type="server_node",
        resource_id=node.id,
        tenant_id=instance.tenant_id,
        summary=f"生成服务器接入令牌：{instance.name}",
    )
    center.commit()
    return {
        "node": node_payload(node),
        "node_uuid": node_uuid,
        "enrollment_token": enrollment_token,
        "expires_at": _iso(node.enrollment_expires_at),
        "expires_in": ENROLL_TOKEN_TTL_MINUTES * 60,
        "install_command": (
            "sudo python3 /opt/erp-agent/erp_agent.py enroll "
            f"--center {(settings.app_origin or 'https://erp.example.com').rstrip('/')} "
            f"--token {enrollment_token} "
            f"--instance {instance.id}"
        ),
    }


def list_nodes(center, instance_id: int) -> list[dict[str, Any]]:
    get_instance(center, instance_id)
    rows = ops_repo.list_nodes_by_instance(center, instance_id)
    return [node_payload(node, metric=_latest_metric(center, node.id)) for node in rows]


def _node_from_token(center, token: str) -> ServerNode:
    row = find_node_by_token(center, token)
    if row is None:
        raise AppError(ErrorCode.AUTH_SESSION_REQUIRED, "节点令牌无效")
    return row


def enroll_node(center, payload: NodeEnrollIn) -> dict[str, Any]:
    node = find_node_by_token(center, payload.token, for_update=True)
    if node is None:
        raise AppError(ErrorCode.NOT_FOUND, "接入令牌无效")
    now = _now()
    if node.enrollment_expires_at is None or node.enrollment_expires_at < now:
        raise AppError(ErrorCode.VALIDATION_ERROR, "接入令牌已过期，请在后台重新生成")
    node_token = secrets.token_urlsafe(32)
    node.hostname = payload.hostname
    node.os_name = payload.os_name
    node.arch = payload.arch
    node.cpu_cores = payload.cpu_cores
    node.memory_total_mb = payload.memory_total_mb
    node.disk_total_gb = payload.disk_total_gb
    node.internal_ips = payload.internal_ips
    node.observed_public_ip = payload.public_ip
    node.agent_version = payload.agent_version
    node.executor_version = payload.executor_version
    node.protocol_version = _safe_int(payload.protocol_version)
    node.capabilities_json = payload.capabilities or None
    node.app_version = payload.app_version
    node.metadata_json = payload.metadata
    node.status = "online"
    node.enrolled_at = now
    node.last_seen_at = now
    node.token_hash = hash_token(node_token)
    node.token_version += 1
    node.enrollment_expires_at = None
    node.updated_at = now
    center.commit()
    return {
        "node_id": str(node.id),
        "node_uuid": node.node_uuid,
        "node_token": node_token,
        "instance_id": str(node.instance_id),
        "tenant_id": str(node.tenant_id),
    }


def _upsert_alert(
    center,
    node: ServerNode,
    alert_type: str,
    severity: str,
    message: str,
    value: str,
    threshold: str,
    now: datetime,
) -> None:
    row = ops_repo.get_active_alert(center, node.id, alert_type)
    if row is None:
        center.add(
            AlertEvent(
                node_id=node.id,
                instance_id=node.instance_id,
                alert_type=alert_type,
                severity=severity,
                status="open",
                message=message[:500],
                metric_value=value[:64],
                threshold=threshold[:64],
                first_seen_at=now,
                last_seen_at=now,
                created_at=now,
                updated_at=now,
            )
        )
    else:
        row.last_seen_at = now
        row.message = message[:500]
        row.metric_value = value[:64]
        row.threshold = threshold[:64]
        row.severity = severity
        row.updated_at = now


def _resolve_alerts(center, node: ServerNode, alert_types: Iterable[str], now: datetime) -> None:
    rows = ops_repo.list_active_alerts(center, node.id, alert_types)
    for row in rows:
        row.status = "resolved"
        row.resolved_at = now
        row.updated_at = now


def ingest_telemetry(center, node: ServerNode, payload: TelemetryPayload) -> dict[str, Any]:
    """指标入库（task-29）：实时/历史样本分离、数据盘/网络真实速率、持续时间告警。"""
    from app.modules.ops import monitoring

    return monitoring.ingest_telemetry(center, node, payload)


def mark_stale_nodes_offline(center) -> int:
    now = _now()
    rows = ops_repo.list_online_stale_nodes(center, now - timedelta(seconds=OFFLINE_AFTER_SECONDS))
    for node in rows:
        node.status = "offline"
        node.updated_at = now
        _upsert_alert(
            center,
            node,
            ALERT_AGENT,
            "critical",
            "Agent 超过 90 秒未上报",
            "offline",
            "90s",
            now,
        )
    center.commit()
    return len(rows)


def probe_node(center, node_id: int) -> dict[str, Any]:
    """公网探测（task-29）：root/api 分开记录与独立告警，单节点预算 10s。"""
    from app.modules.ops import monitoring

    return monitoring.probe_node(center, node_id)


def list_metrics(center, node_id: int, *, minutes: int = 60, limit: int = 500) -> dict[str, Any]:
    node = ops_repo.get_node(center, int(node_id))
    if node is None:
        raise AppError(ErrorCode.NOT_FOUND, "节点不存在")
    since = _now() - timedelta(minutes=max(1, min(minutes, 60 * 24 * 30)))
    rows = ops_repo.list_metrics_since(
        center, node.id, since, limit=max(1, min(limit, 2000))
    )
    return {
        "node_id": str(node.id),
        "minutes": minutes,
        "items": [_metric_payload(row) for row in rows],
        "latest": _metric_payload(_latest_metric(center, node.id)),
    }


def list_alerts(
    center, *, status: str = "", node_id: int | None = None, page: int = 1, page_size: int = 20
) -> dict[str, Any]:
    rows, total = ops_repo.list_alerts_page(
        center, status=status, node_id=node_id, page=page, page_size=page_size
    )
    # 批次3：附加维护窗口 / 重复抑制 / 恢复邮件状态（只读计算，不改告警状态）
    from app.modules.ops import alerting

    suppression = alerting.enrich_alerts(center, [row for row, _ in rows])
    items: list[dict[str, Any]] = []
    for index, (row, hostname) in enumerate(rows):
        item = {
            "id": str(row.id),
            "node_id": str(row.node_id),
            "hostname": hostname or "",
            "instance_id": str(row.instance_id),
            "alert_type": row.alert_type,
            "severity": row.severity,
            "status": row.status,
            "message": row.message,
            "metric_value": row.metric_value,
            "threshold": row.threshold,
            "first_seen_at": _iso(row.first_seen_at),
            "last_seen_at": _iso(row.last_seen_at),
            "acknowledged_at": _iso(row.acknowledged_at),
            "resolved_at": _iso(row.resolved_at),
            "notify_count": int(row.notify_count or 0),
            "last_notified_at": _iso(row.last_notified_at),
        }
        if index < len(suppression):
            item.update(suppression[index])
        items.append(item)
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
    }


def acknowledge_alert(center, alert_id: int, *, note: str, actor_user_id: int) -> dict[str, Any]:
    from app.shared.platform_audit import record_platform_audit

    row = ops_repo.get_alert(center, int(alert_id))
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, "告警不存在")
    if row.status == "resolved":
        raise AppError(ErrorCode.VALIDATION_ERROR, "告警已恢复，无需确认")
    row.status = "acknowledged"
    row.acknowledged_at = _now()
    row.updated_at = _now()
    record_platform_audit(
        center,
        actor_user_id=actor_user_id,
        action="alert.acknowledge",
        resource_type="alert_event",
        resource_id=row.id,
        tenant_id=None,
        summary=f"确认告警：{row.message}",
        payload={"note": note[:500]},
    )
    center.commit()
    return {"id": str(row.id), "status": row.status, "message": row.message}


def resolve_node_statuses(center) -> None:
    """把长期未上报的节点标为 offline，供调度器周期调用。"""
    mark_stale_nodes_offline(center)


def run_center_maintenance(center, *, probe_interval_seconds: int = 60) -> dict[str, int]:
    """调度进程周期调用：标记 Agent 失联、投递公网探测队列、聚合/通知/清理。

    通过 ``ops.service`` 解析子步骤与 ``_last_probe_at``，保持单测 monkeypatch 接缝。
    """
    from app.modules.ops import service as ops_service

    now = _now()
    offline = ops_service.mark_stale_nodes_offline(center)
    probed = 0
    deferred = 0
    last_probe_at = getattr(ops_service, "_last_probe_at", None)
    if last_probe_at is None or (now - last_probe_at).total_seconds() >= probe_interval_seconds:
        should_probe = True
        if settings.is_production:
            from app.core.leader import claim_periodic_slot

            should_probe = claim_periodic_slot("ops:probe_nodes", probe_interval_seconds)
        if should_probe:
            nodes = ops_repo.list_enrolled_node_ids(center, limit=100)
            try:
                from app.workers.monitor import enqueue_probe_node_ids

                queued = enqueue_probe_node_ids(nodes)
                probed = int(queued.get("submitted") or 0)
                deferred = int(queued.get("deferred") or 0)
            except Exception:  # noqa: BLE001 - 队列故障不阻塞调度
                logger.exception("提交公网探测队列失败")
        ops_service._last_probe_at = now
    ops_service.aggregate_metrics(center)
    ops_service.mark_stale_operations(center)
    notifications = ops_service.check_backup_alerts(center)
    try:
        from app.modules.ops import webhook_metrics

        webhook_alerts = webhook_metrics.check_webhook_alerts(center, now=now)
    except Exception:  # noqa: BLE001 - Webhook 告警失败不阻塞既有监控
        logger.exception("TikTok Webhook 告警评估失败")
        webhook_alerts = 0
    notified = ops_service.notify_open_alerts(center)
    cleaned = ops_service.cleanup_old_monitoring_data(center)
    return {
        "offline": offline,
        "probed": probed,
        "probe_deferred": deferred,
        "probe_failed": 0,
        "notified": notified,
        "backup_alerts": notifications,
        "webhook_alerts": webhook_alerts,
        "metrics_cleaned": cleaned["metrics"],
        "checks_cleaned": cleaned["checks"],
    }


def list_checks(center, node_id: int, *, limit: int = 20) -> dict[str, Any]:
    node = ops_repo.get_node(center, int(node_id))
    if node is None:
        raise AppError(ErrorCode.NOT_FOUND, "节点不存在")
    rows = ops_repo.list_recent_checks(center, node.id, limit=max(1, min(limit, 100)))
    return {
        "node_id": str(node.id),
        "items": [
            {
                "target": row.target,
                "url": row.url,
                "ok": row.ok,
                "status_code": row.status_code,
                "latency_ms": row.latency_ms,
                "error": row.error,
                "checked_at": _iso(row.checked_at),
            }
            for row in rows
        ],
    }


def list_metric_aggregates(
    center, node_id: int, *, resolution: str = "5m", hours: int = 24
) -> dict[str, Any]:
    node = ops_repo.get_node(center, int(node_id))
    if node is None:
        raise AppError(ErrorCode.NOT_FOUND, "节点不存在")
    since = _now() - timedelta(hours=max(1, min(hours, 24 * 30)))
    rows = ops_repo.list_metric_aggregates_since(
        center, node.id, resolution=resolution, since=since, limit=1000
    )
    return {
        "node_id": str(node.id),
        "resolution": resolution,
        "items": [
            {
                "bucket_start": _iso(row.bucket_start),
                "sample_count": int(row.sample_count or 0),
                "cpu_avg": float(row.cpu_avg or 0),
                "cpu_max": float(row.cpu_max or 0),
                "memory_avg": float(row.memory_avg or 0),
                "memory_max": float(row.memory_max or 0),
                "load_avg": float(row.load_avg or 0),
                "disk_max": float(row.disk_max or 0),
            }
            for row in rows
        ],
    }


def aggregate_metrics(center, *, force: bool = False) -> int:
    """把原始样本聚合为 5m / 1h 桶（含历史补报补算与加权平均）。"""
    from app.modules.ops import metrics_aggregation

    return metrics_aggregation.aggregate_metrics(center, force=force)


def cleanup_old_monitoring_data(center) -> dict[str, int]:
    """清理过期原始指标、探测记录与聚合桶。"""
    from app.modules.ops import metrics_aggregation

    return metrics_aggregation.cleanup_monitoring_data(center)


def notify_open_alerts(center) -> int:
    """发送告警 / 恢复邮件：维护窗口抑制、重复提醒抑制；失败仅记录日志。"""
    from app.modules.ops import alerting

    return alerting.notify_open_alerts(center)
