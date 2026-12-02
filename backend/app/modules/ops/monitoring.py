"""监控判定与采集准确性（批次3：task-29）。

本模块作为监控门面，具体探针与总览聚合已拆分至：
* :mod:`app.modules.ops.probe_service`：公网 HTTP/TLS 探测与汇总
* :mod:`app.modules.ops.overview_service`：组件健康与性能总览聚合
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx as httpx
from sqlalchemy import select

from app.db.base import utcnow
from app.modules.ops.models_center import (
    AlertEvent,
    NodeMetricSample,
    ServerNode,
    TenantInstance,
)
from app.modules.ops.overview_service import (
    BUSINESS_REQUEST_DEFAULT as BUSINESS_REQUEST_DEFAULT,
)
from app.modules.ops.overview_service import (
    COMPONENT_LABELS as COMPONENT_LABELS,
)
from app.modules.ops.overview_service import (
    PERFORMANCE_DEFAULT as PERFORMANCE_DEFAULT,
)
from app.modules.ops.overview_service import (
    _business_db_status as _business_db_status,
)
from app.modules.ops.overview_service import (
    _component as _component,
)
from app.modules.ops.overview_service import (
    _component_heartbeat as _component_heartbeat,
)
from app.modules.ops.overview_service import (
    _module_overview as _module_overview,
)
from app.modules.ops.overview_service import (
    _ping_center as _ping_center,
)
from app.modules.ops.overview_service import (
    _ping_redis as _ping_redis,
)
from app.modules.ops.overview_service import (
    business_requests_overview,
    components_status,
    monitoring_overview,
    overall_status,
    performance_overview,
)
from app.modules.ops.overview_service import (
    performance_parts as performance_parts,
)
from app.modules.ops.probe_service import (
    _cert_days_left as _cert_days_left,
)
from app.modules.ops.probe_service import (
    _default_http_get as _default_http_get,
)
from app.modules.ops.probe_service import (
    _latest_checks as _latest_checks,
)
from app.modules.ops.probe_service import (
    _probe_ok as _probe_ok,
)
from app.modules.ops.probe_service import (
    consecutive_failures,
    probe_node,
    public_probe_summary,
)

logger = logging.getLogger("ventasync.ops.monitoring")

# --------------------------------------------------------------------------- 阈值
# 实时样本窗口：超过该窗口的 sampled_at 视为历史补报（不改变健康）
TELEMETRY_LIVE_WINDOW_SECONDS = 120
# 采样连续性：相邻样本间隔超过该值视为断档
SAMPLE_MAX_GAP_SECONDS = 90
CPU_ALERT_PERCENT = 85.0
CPU_ALERT_SECONDS = 10 * 60
MEMORY_ALERT_PERCENT = 90.0
MEMORY_ALERT_SECONDS = 5 * 60
# 公网探测
PROBE_TARGETS: tuple[tuple[str, str], ...] = (("root", "/"), ("api", "/readyz"))
PROBE_ALERT_CONSECUTIVE_FAILURES = 3
PROBE_NODE_BUDGET_SECONDS = 10.0
PROBE_REQUEST_TIMEOUT_SECONDS = 4.0
PROBE_CERT_TIMEOUT_SECONDS = 4.0
PROBE_RESULT_HISTORY_LIMIT = 32
# 报错类型（与 service 现有告警类型保持一致）
ALERT_ROOT = "public_unreachable"
ALERT_API = "api_unreachable"
ALERT_CPU = "cpu_high"
ALERT_MEMORY = "memory_high"
ALERT_DISK = "disk_high"
ALERT_CERT = "cert_expiring"
ALERT_AGENT = "agent_offline"

HEARTBEAT_OK_SECONDS = 90
HEARTBEAT_STALE_SECONDS = 600


def _now() -> datetime:
    return utcnow()


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.replace(tzinfo=None).isoformat() + "Z"


def _aware(value: datetime | None) -> datetime | None:
    """兼容旧调用：统一转为 naive UTC（保留函数名，避免外部 import 失败）。"""
    return _utc_naive(value)


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _utc_naive(value: datetime | None) -> datetime | None:
    """统一为 naive UTC（数据库存 UTC naive）。"""
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(UTC).replace(tzinfo=None)
    return value


# --------------------------------------------------------------------------- 样本时间/连续性
def is_historical_sample(sampled_at: datetime | None, *, now: datetime | None = None) -> bool:
    """采样时间早于实时窗口 → 历史补报（不得改变实时健康）。"""
    moment = _utc_naive(sampled_at)
    if moment is None:
        return False
    return moment < (now or _now()) - timedelta(seconds=TELEMETRY_LIVE_WINDOW_SECONDS)


def evaluate_sustained(
    samples: Sequence[tuple[datetime, float]],
    *,
    threshold: float,
    duration_seconds: int,
    now: datetime | None = None,
    max_gap_seconds: int = SAMPLE_MAX_GAP_SECONDS,
) -> dict[str, Any]:
    """按持续时间 + 采样连续性判断是否持续超过阈值（纯函数，便于测试）。

    * 不依赖固定样本数：采样间隔 40s、窗口 10min 也能判定；
    * 相邻样本间隔 > ``max_gap_seconds`` 视为断档，从新样本重新累计；
    * 最近样本必须新鲜（距 now <= ``max_gap_seconds``），历史样本不触发告警。
    """
    moment = _utc_naive(now) or _now()
    ordered = sorted(
        ((_utc_naive(t), _safe_float(v)) for t, v in samples if _utc_naive(t) is not None),
        key=lambda item: item[0],
    )
    if not ordered:
        return {
            "active": False,
            "run_seconds": 0.0,
            "sample_count": 0,
            "max_gap_seconds": 0.0,
            "last_sampled_at": None,
        }
    last_at, last_value = ordered[-1]
    fresh = (moment - last_at).total_seconds() <= max_gap_seconds
    run_start: datetime | None = None
    previous_at: datetime | None = None
    run_count = 0
    max_gap = 0.0
    for sampled_at, value in ordered:
        if value < threshold:
            run_start = None
            previous_at = sampled_at
            run_count = 0
            continue
        if run_start is None:
            run_start = sampled_at
            run_count = 1
        else:
            gap = abs((sampled_at - previous_at).total_seconds()) if previous_at else 0.0
            max_gap = max(max_gap, gap)
            if gap > max_gap_seconds:
                run_start = sampled_at
                run_count = 1
            else:
                run_count += 1
        previous_at = sampled_at
    run_seconds = max(0.0, (moment - run_start).total_seconds()) if run_start else 0.0
    active = bool(
        run_start is not None
        and fresh
        and last_value >= threshold
        and run_seconds >= duration_seconds
    )
    return {
        "active": active,
        "run_seconds": round(run_seconds, 1),
        "sample_count": run_count,
        "max_gap_seconds": round(max_gap, 1),
        "last_sampled_at": last_at,
    }


def _sustained_from_db(
    center,
    node_id: int,
    column,
    *,
    threshold: float,
    duration_seconds: int,
    now: datetime,
) -> dict[str, Any]:
    since = now - timedelta(seconds=duration_seconds + SAMPLE_MAX_GAP_SECONDS * 2)
    rows = center.execute(
        select(NodeMetricSample.sampled_at, column)
        .where(
            NodeMetricSample.node_id == node_id,
            NodeMetricSample.sampled_at >= since,
            NodeMetricSample.sampled_at <= now,
        )
        .order_by(NodeMetricSample.sampled_at.asc())
    ).all()
    samples = [(row[0], _safe_float(row[1])) for row in rows]
    return evaluate_sustained(
        samples,
        threshold=threshold,
        duration_seconds=duration_seconds,
        now=now,
    )


# --------------------------------------------------------------------------- 数据盘 / 网络速率
_BOOT_MOUNTS = frozenset({"/boot", "/boot/efi"})


def data_disk_summary(disks: Iterable[dict[str, Any]] | None) -> dict[str, Any] | None:
    """选择实际数据盘（排除 /boot、/boot/efi，优先总容量最大者）。"""
    candidates: list[dict[str, Any]] = []
    for disk in disks or []:
        if not isinstance(disk, dict):
            continue
        mount = str(disk.get("mount") or "")
        if mount in _BOOT_MOUNTS:
            continue
        total = _safe_float(disk.get("total_gb"))
        candidates.append({**disk, "mount": mount, "total_gb": total})
    if not candidates:
        return None
    chosen = max(candidates, key=lambda item: item["total_gb"])
    total = _safe_float(chosen.get("total_gb"))
    percent = _safe_float(chosen.get("percent"))
    used = round(total * percent / 100.0, 1) if total else 0.0
    free = round(max(0.0, total - used), 1)
    return {
        "mount": chosen.get("mount") or "",
        "total_gb": round(total, 1),
        "used_gb": used,
        "free_gb": free,
        "percent": round(percent, 2),
    }


def network_with_actual_rates(
    network: dict[str, Any] | None,
    previous_network: dict[str, Any] | None,
    interval_seconds: float | None,
) -> dict[str, Any]:
    """按真实采样时间差计算网络速率（覆盖 Agent 按固定 30s 估算的值）。"""
    result = dict(network) if isinstance(network, dict) else {}
    interval = _safe_float(interval_seconds)
    if previous_network and interval > 0:
        try:
            rx_now = int(result.get("rx_bytes") or 0)
            tx_now = int(result.get("tx_bytes") or 0)
            rx_prev = int(previous_network.get("rx_bytes") or 0)
            tx_prev = int(previous_network.get("tx_bytes") or 0)
        except (TypeError, ValueError):
            rx_now = tx_now = rx_prev = tx_prev = 0
        if rx_now or rx_prev or tx_now or tx_prev:
            result["rx_bytes_per_sec"] = round(max(0, rx_now - rx_prev) / interval, 2)
            result["tx_bytes_per_sec"] = round(max(0, tx_now - tx_prev) / interval, 2)
            result["interval_seconds"] = round(interval, 1)
    elif interval > 0:
        result["interval_seconds"] = round(interval, 1)
    return result


# --------------------------------------------------------------------------- 告警写入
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
    row = center.execute(
        select(AlertEvent).where(
            AlertEvent.node_id == node.id,
            AlertEvent.alert_type == alert_type,
            AlertEvent.status.in_(("open", "acknowledged")),
        )
    ).scalar_one_or_none()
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
    rows = center.execute(
        select(AlertEvent).where(
            AlertEvent.node_id == node.id,
            AlertEvent.alert_type.in_(tuple(alert_types)),
            AlertEvent.status.in_(("open", "acknowledged")),
        )
    ).scalars().all()
    for row in rows:
        row.status = "resolved"
        row.resolved_at = now
        row.updated_at = now


# --------------------------------------------------------------------------- 指标入库
def ingest_telemetry(
    center, node: ServerNode, payload, *, now: datetime | None = None
) -> dict[str, Any]:
    """指标入库：实时样本更新健康/告警；历史补报只入库不改变实时健康。"""
    moment = now or _now()
    sampled_at = _utc_naive(getattr(payload, "sampled_at", None)) or moment
    live = not is_historical_sample(sampled_at, now=moment)

    previous = center.execute(
        select(NodeMetricSample)
        .where(
            NodeMetricSample.node_id == node.id,
            NodeMetricSample.sampled_at < sampled_at,
        )
        .order_by(NodeMetricSample.sampled_at.desc(), NodeMetricSample.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    interval_seconds = (
        (sampled_at - previous.sampled_at).total_seconds() if previous is not None else None
    )
    network = network_with_actual_rates(
        getattr(payload, "network", None),
        previous.network if previous is not None else None,
        interval_seconds,
    )
    disks = list(getattr(payload, "disks", None) or [])
    disk = data_disk_summary(disks)

    if live:
        node.hostname = getattr(payload, "hostname", "") or node.hostname
        node.os_name = getattr(payload, "os_name", "") or node.os_name
        node.arch = getattr(payload, "arch", "") or node.arch
        node.cpu_cores = _safe_int(getattr(payload, "cpu_cores", 0)) or node.cpu_cores
        node.memory_total_mb = _safe_int(getattr(payload, "memory_total_mb", 0)) or node.memory_total_mb
        if disk is not None:
            node.disk_total_gb = int(round(_safe_float(disk.get("total_gb"))))
        if getattr(payload, "internal_ips", None):
            node.internal_ips = payload.internal_ips
        if getattr(payload, "public_ip", ""):
            node.observed_public_ip = payload.public_ip
        if getattr(payload, "agent_version", ""):
            node.agent_version = payload.agent_version
        if getattr(payload, "executor_version", ""):
            node.executor_version = payload.executor_version
        if getattr(payload, "protocol_version", 0):
            node.protocol_version = _safe_int(payload.protocol_version)
        if getattr(payload, "capabilities", None):
            node.capabilities_json = list(payload.capabilities)
        if getattr(payload, "db_version", ""):
            node.db_version = payload.db_version
        if getattr(payload, "app_version", ""):
            node.app_version = payload.app_version
        node.status = "online"
        node.last_seen_at = moment
        node.last_metrics_at = moment
        instance = center.get(TenantInstance, node.instance_id)
        if instance is not None:
            if getattr(payload, "app_version", ""):
                instance.actual_version = payload.app_version
                if not instance.app_version:
                    instance.app_version = payload.app_version
            if getattr(payload, "db_version", ""):
                instance.db_version = payload.db_version
            if getattr(payload, "agent_version", ""):
                instance.agent_version = payload.agent_version
            if getattr(payload, "executor_version", ""):
                instance.executor_version = payload.executor_version
            if instance.status == "pending":
                instance.status = "active"
            instance.updated_at = moment
    node.updated_at = moment

    sample = NodeMetricSample(
        node_id=node.id,
        sampled_at=sampled_at,
        received_at=moment,
        cpu_percent=_safe_float(getattr(payload, "cpu_percent", 0)),
        load1=_safe_float(getattr(payload, "load1", 0)),
        load5=_safe_float(getattr(payload, "load5", 0)),
        load15=_safe_float(getattr(payload, "load15", 0)),
        memory_total_mb=_safe_int(getattr(payload, "memory_total_mb", 0)),
        memory_used_mb=_safe_int(getattr(payload, "memory_used_mb", 0)),
        memory_available_mb=_safe_int(getattr(payload, "memory_available_mb", 0)),
        memory_percent=_safe_float(getattr(payload, "memory_percent", 0)),
        swap_total_mb=_safe_int(getattr(payload, "swap_total_mb", 0)),
        swap_used_mb=_safe_int(getattr(payload, "swap_used_mb", 0)),
        disks=disks,
        network=network,
        services=getattr(payload, "services", None) or {},
        public_ip=getattr(payload, "public_ip", ""),
    )
    center.add(sample)

    cpu_result: dict[str, Any] | None = None
    memory_result: dict[str, Any] | None = None
    if live:
        center.flush()
        _resolve_alerts(center, node, (ALERT_AGENT,), moment)
        cpu_result = _sustained_from_db(
            center,
            node.id,
            NodeMetricSample.cpu_percent,
            threshold=CPU_ALERT_PERCENT,
            duration_seconds=CPU_ALERT_SECONDS,
            now=moment,
        )
        cpu_now = _safe_float(getattr(payload, "cpu_percent", 0))
        if cpu_result["active"]:
            _upsert_alert(
                center,
                node,
                ALERT_CPU,
                "critical" if cpu_now >= 95 else "warning",
                f"CPU 使用率持续 {CPU_ALERT_SECONDS // 60} 分钟过高：{cpu_now:.1f}%",
                f"{cpu_now:.1f}%",
                f"{CPU_ALERT_PERCENT:.0f}% / {CPU_ALERT_SECONDS // 60}分钟",
                moment,
            )
        elif cpu_now < CPU_ALERT_PERCENT:
            _resolve_alerts(center, node, (ALERT_CPU,), moment)

        memory_result = _sustained_from_db(
            center,
            node.id,
            NodeMetricSample.memory_percent,
            threshold=MEMORY_ALERT_PERCENT,
            duration_seconds=MEMORY_ALERT_SECONDS,
            now=moment,
        )
        memory_now = _safe_float(getattr(payload, "memory_percent", 0))
        if memory_result["active"]:
            _upsert_alert(
                center,
                node,
                ALERT_MEMORY,
                "critical",
                f"内存使用率持续 {MEMORY_ALERT_SECONDS // 60} 分钟过高：{memory_now:.1f}%",
                f"{memory_now:.1f}%",
                f"{MEMORY_ALERT_PERCENT:.0f}% / {MEMORY_ALERT_SECONDS // 60}分钟",
                moment,
            )
        elif memory_now < MEMORY_ALERT_PERCENT:
            _resolve_alerts(center, node, (ALERT_MEMORY,), moment)

        disk_percent = _safe_float(disk.get("percent")) if disk else 0.0
        if disk_percent >= 95:
            _upsert_alert(
                center,
                node,
                ALERT_DISK,
                "critical",
                f"数据盘使用率过高：{disk_percent:.1f}%（{disk.get('mount', '')}）",
                f"{disk_percent:.1f}%",
                "95%",
                moment,
            )
        elif disk_percent >= 85:
            _upsert_alert(
                center,
                node,
                ALERT_DISK,
                "warning",
                f"数据盘使用率预警：{disk_percent:.1f}%（{disk.get('mount', '')}）",
                f"{disk_percent:.1f}%",
                "85%",
                moment,
            )
        else:
            _resolve_alerts(center, node, (ALERT_DISK,), moment)

    center.commit()
    return {
        "ok": True,
        "node_id": str(node.id),
        "next_report_seconds": 30,
        "server_time": _iso(moment),
        "live": live,
        "historical": not live,
        "sampled_at": _iso(sampled_at),
        "data_disk": disk,
        "network_interval_seconds": round(interval_seconds, 1) if interval_seconds else None,
        "cpu_sustained": cpu_result,
        "memory_sustained": memory_result,
    }


__all__ = [
    "TELEMETRY_LIVE_WINDOW_SECONDS",
    "SAMPLE_MAX_GAP_SECONDS",
    "PROBE_TARGETS",
    "PROBE_ALERT_CONSECUTIVE_FAILURES",
    "PROBE_NODE_BUDGET_SECONDS",
    "ALERT_ROOT",
    "ALERT_API",
    "ALERT_CPU",
    "ALERT_MEMORY",
    "ALERT_DISK",
    "ALERT_CERT",
    "is_historical_sample",
    "evaluate_sustained",
    "data_disk_summary",
    "network_with_actual_rates",
    "ingest_telemetry",
    "probe_node",
    "consecutive_failures",
    "public_probe_summary",
    "components_status",
    "overall_status",
    "performance_overview",
    "business_requests_overview",
    "performance_parts",
    "monitoring_overview",
]
