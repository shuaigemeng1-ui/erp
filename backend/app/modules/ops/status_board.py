"""平台「监控与同步」状态看板聚合服务（只读，无 DDL）。

以时间轴分桶 + 实时指标的方式汇总 5 项核心服务状态：
1. TikTok Webhook 同步服务（网关投递成功率 + 租户刷新成功率 + 链路告警）
2. 业务请求服务（Redis 业务 HTTP 成功率/P95/5xx + idle 时段 API 探针连续性）
3. 公网访问与 HTTPS 探测（按实例汇总及逐域名展开）
4. 服务器节点与探针（按实例节点汇总 CPU/内存阈值与 Agent 心跳）
5. 基础架构核心组件（身份库、Redis、Worker、Scheduler）
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select

from app.core import request_metrics as core_metrics
from app.core.config import settings
from app.modules.ops import monitoring, performance, webhook_metrics
from app.modules.ops.models_center import (
    AlertEvent,
    NodeCheck,
    NodeMetricSample,
    ServerNode,
    TenantInstance,
)

logger = logging.getLogger("ventasync.ops.status_board")

RANGE_SPECS: dict[str, tuple[int, int, str]] = {
    "24h": (24 * 3600, 72, "近 24 小时"),
    "7d": (7 * 24 * 3600, 84, "近 7 天"),
    "30d": (30 * 24 * 3600, 90, "近 30 天"),
}

WEBHOOK_ALERT_CRITICAL = frozenset(
    {"webhook_refresh_dead", "webhook_unroutable", "webhook_redis_publish_failed"}
)
WEBHOOK_ALERT_WARNING = frozenset({"webhook_e2e_p95_high", "webhook_pending_stale"})
WEBHOOK_ALERT_ALL = WEBHOOK_ALERT_CRITICAL | WEBHOOK_ALERT_WARNING
EDGE_ALERT_TYPES = frozenset({"public_unreachable", "api_unreachable", "cert_expiring"})
NODE_ALERT_TYPES = frozenset({"cpu_high", "memory_high", "disk_high", "agent_offline"})


def _utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _naive_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(UTC).replace(tzinfo=None)
    return value


def _iso(value: datetime | None) -> str | None:
    naive = _naive_utc(value)
    if naive is None:
        return None
    return naive.replace(microsecond=0).isoformat() + "Z"


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value) if value is not None else default
    except (TypeError, ValueError):
        return default


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value) if value is not None else default
    except (TypeError, ValueError):
        return default


def _pct(good: float, total: float) -> float | None:
    if total <= 0:
        return None
    val = max(0.0, min(100.0, (good / total) * 100.0))
    return round(val, 2)


def _bucket_status(
    rate_pct: float | None,
    total: int,
    *,
    has_critical: bool = False,
    has_warning: bool = False,
) -> str:
    if total <= 0 and not has_critical and not has_warning:
        return "no_data"
    if has_critical or (rate_pct is not None and rate_pct < 85.0):
        return "outage"
    if rate_pct is not None and rate_pct < 95.0:
        return "degraded"
    if has_warning or (rate_pct is not None and rate_pct < 99.0):
        return "minor"
    return "operational"


def _service_status_from_pct(
    availability_pct: float | None,
    *,
    has_critical: bool = False,
    has_warning: bool = False,
) -> str:
    if has_critical or (availability_pct is not None and availability_pct < 85.0):
        return "outage"
    if availability_pct is not None and availability_pct < 95.0:
        return "degraded"
    if has_warning or (availability_pct is not None and availability_pct < 99.0):
        return "minor"
    if availability_pct is None:
        return "unknown"
    return "operational"


def _build_windows(
    period_start: datetime, bucket_seconds: int, bucket_count: int
) -> list[tuple[datetime, datetime, str, str]]:
    windows: list[tuple[datetime, datetime, str, str]] = []
    for idx in range(bucket_count):
        b_start = period_start + timedelta(seconds=idx * bucket_seconds)
        b_end = period_start + timedelta(seconds=(idx + 1) * bucket_seconds)
        windows.append((b_start, b_end, _iso(b_start) or "", _iso(b_end) or ""))
    return windows


def _bucket_index(
    moment: datetime | None,
    *,
    period_start: datetime,
    window_seconds: int,
    bucket_seconds: int,
    bucket_count: int,
) -> int | None:
    naive = _naive_utc(moment)
    if naive is None:
        return None
    offset = (naive - period_start).total_seconds()
    if offset < 0 or offset > window_seconds:
        return None
    idx = int(offset // bucket_seconds)
    return min(bucket_count - 1, max(0, idx))


def _alert_bucket_flags(
    alerts: list[AlertEvent],
    windows: list[tuple[datetime, datetime, str, str]],
    *,
    alert_types: frozenset[str] | None = None,
    instance_id: int | None = None,
    node_id: int | None = None,
    period_end: datetime,
) -> tuple[list[bool], list[bool]]:
    n = len(windows)
    crit = [False] * n
    warn = [False] * n
    for alert in alerts:
        if alert_types is not None and alert.alert_type not in alert_types:
            continue
        if instance_id is not None and int(alert.instance_id) != instance_id:
            continue
        if node_id is not None and int(alert.node_id) != node_id:
            continue
        a_start = _naive_utc(alert.first_seen_at or alert.last_seen_at)
        if alert.status == "resolved":
            a_end = _naive_utc(alert.resolved_at or alert.last_seen_at) or period_end
        else:
            a_end = period_end
        if a_start is None:
            continue
        is_crit = alert.severity == "critical" or alert.alert_type in WEBHOOK_ALERT_CRITICAL
        for idx, (b_start, b_end, _, _) in enumerate(windows):
            if a_start <= b_end and a_end >= b_start:
                if is_crit:
                    crit[idx] = True
                else:
                    warn[idx] = True
    return crit, warn


def _weighted_pct_from_buckets(buckets: list[dict[str, Any]]) -> float | None:
    total = sum(_safe_int(b.get("total")) for b in buckets)
    failed = sum(_safe_int(b.get("failed")) for b in buckets)
    if total > 0:
        return _pct(max(0, total - failed), total)
    rates = [float(b["rate_pct"]) for b in buckets if b.get("rate_pct") is not None]
    if rates:
        return round(sum(rates) / len(rates), 2)
    return None


def _make_bucket(
    win: tuple[datetime, datetime, str, str],
    *,
    status: str,
    rate_pct: float | None,
    total: int = 0,
    failed: int = 0,
    avg_ms: float | None = None,
    p95_ms: float | None = None,
    note: str = "",
) -> dict[str, Any]:
    return {
        "start": win[2],
        "end": win[3],
        "status": status,
        "rate_pct": rate_pct,
        "total": total,
        "failed": failed,
        "avg_ms": avg_ms,
        "p95_ms": p95_ms,
        "note": note,
    }


def _build_probe_buckets(
    windows: list[tuple[datetime, datetime, str, str]],
    counts: list[list[float]],
    crit_flags: list[bool],
    warn_flags: list[bool],
    *,
    ok_note: str,
) -> list[dict[str, Any]]:
    buckets: list[dict[str, Any]] = []
    for idx, win in enumerate(windows):
        total = int(counts[idx][0])
        ok = int(counts[idx][1])
        lat_sum = counts[idx][2]
        failed = max(0, total - ok)
        rate_pct = _pct(ok, total)
        avg_ms = round(lat_sum / total, 1) if total > 0 else None
        status = _bucket_status(
            rate_pct,
            total,
            has_critical=crit_flags[idx],
            has_warning=warn_flags[idx],
        )
        note = ok_note if total > 0 else ("该时段触发告警" if (crit_flags[idx] or warn_flags[idx]) else "暂无探测样本")
        buckets.append(
            _make_bucket(
                win,
                status=status,
                rate_pct=rate_pct,
                total=total,
                failed=failed,
                avg_ms=avg_ms,
                note=note,
            )
        )
    return buckets


def _build_http_buckets(
    windows: list[tuple[datetime, datetime, str, str]],
    stats_per_bucket: list[dict[str, Any]],
    fallback_api_probes: list[list[float]] | None = None,
    *,
    primary_note: str = "实时 HTTP 请求直方图统计",
) -> list[dict[str, Any]]:
    buckets: list[dict[str, Any]] = []
    slow_ms = int(getattr(settings, "request_metrics_slow_ms", 1000) or 1000)
    for idx, win in enumerate(windows):
        payload = performance._stats_payload(stats_per_bucket[idx], slow_threshold_ms=slow_ms)
        req_count = _safe_int(payload.get("request_count"))
        err_5xx = _safe_int(payload.get("error_5xx"))
        if req_count > 0:
            rate_pct = _pct(max(0, req_count - err_5xx), req_count)
            buckets.append(
                _make_bucket(
                    win,
                    status=_bucket_status(rate_pct, req_count),
                    rate_pct=rate_pct,
                    total=req_count,
                    failed=err_5xx,
                    avg_ms=payload.get("avg_ms"),
                    p95_ms=payload.get("p95_ms"),
                    note=f"{primary_note} · P95 {payload.get('p95_ms') or 0}ms",
                )
            )
        elif fallback_api_probes is not None and int(fallback_api_probes[idx][0]) > 0:
            p_tot = int(fallback_api_probes[idx][0])
            p_ok = int(fallback_api_probes[idx][1])
            p_lat = round(fallback_api_probes[idx][2] / p_tot, 1)
            p_rate = _pct(p_ok, p_tot)
            buckets.append(
                _make_bucket(
                    win,
                    status=_bucket_status(p_rate, p_tot),
                    rate_pct=p_rate,
                    total=p_tot,
                    failed=max(0, p_tot - p_ok),
                    avg_ms=p_lat,
                    note="无业务请求，展示 API /readyz 连续健康探测",
                )
            )
        else:
            buckets.append(_make_bucket(win, status="no_data", rate_pct=None, note="该时段无请求样本"))
    return buckets


def _overall_banner(
    infra_overall: str,
    *,
    open_critical_alerts: int,
    open_alerts: int,
    webhook_pct: float | None,
    business_pct: float | None,
) -> tuple[str, str, str]:
    if infra_overall == "unhealthy" or open_critical_alerts > 0 or (webhook_pct is not None and webhook_pct < 85.0):
        return (
            "unhealthy",
            "核心服务存在异常",
            "检测到严重告警或核心链路成功率明显下降，请及时查看详情并处置。",
        )
    if (
        infra_overall == "degraded"
        or open_alerts > 0
        or (webhook_pct is not None and webhook_pct < 99.0)
        or (business_pct is not None and business_pct < 99.0)
    ):
        return (
            "degraded",
            "部分服务存在轻微波动",
            "整体可用，个别指标或非关键告警处于波动状态，可点击组件查看时间轴明细。",
        )
    return (
        "healthy",
        "一切运行正常",
        "所有核心服务、TikTok Webhook 链路与在线节点均按预期运行。",
    )


def status_board(
    center,
    *,
    range_key: str = "7d",
    now: datetime | None = None,
) -> dict[str, Any]:
    """聚合全平台服务状态看板数据。"""
    key = range_key if range_key in RANGE_SPECS else "7d"
    window_seconds, bucket_count, range_label = RANGE_SPECS[key]
    bucket_seconds = window_seconds // bucket_count
    moment = _naive_utc(now) or _utc_now()
    period_end = moment.replace(second=0, microsecond=0)
    period_start = period_end - timedelta(seconds=window_seconds)
    windows = _build_windows(period_start, bucket_seconds, bucket_count)

    # 1. 基础组件与实例 / 节点目录
    try:
        infra_components = monitoring.components_status(center, now=moment)
        infra_overall = monitoring.overall_status(infra_components)
    except Exception as exc:  # noqa: BLE001 - fail-open
        logger.warning("读取基础组件健康失败：%s", str(exc)[:160])
        infra_components = []
        infra_overall = "unknown"

    instances = center.execute(select(TenantInstance).order_by(TenantInstance.id.asc())).scalars().all()
    nodes = center.execute(select(ServerNode).order_by(ServerNode.id.asc())).scalars().all()
    instance_map = {int(inst.id): inst for inst in instances}
    node_to_instance: dict[int, int] = {int(n.id): int(n.instance_id) for n in nodes}

    # 2. 告警事件（时间段内活跃或未恢复）
    alerts = (
        center.execute(
            select(AlertEvent)
            .where(
                (AlertEvent.resolved_at.is_(None))
                | (AlertEvent.resolved_at >= period_start)
                | (AlertEvent.last_seen_at >= period_start)
            )
            .order_by(AlertEvent.last_seen_at.desc())
        )
        .scalars()
        .all()
    )
    open_alerts = [a for a in alerts if a.status == "open"]
    open_critical_alerts = sum(1 for a in open_alerts if a.severity == "critical")

    # 3. 公网探测历史（NodeCheck）
    check_rows = center.execute(
        select(
            NodeCheck.node_id,
            NodeCheck.checked_at,
            NodeCheck.target,
            NodeCheck.ok,
            NodeCheck.latency_ms,
            NodeCheck.cert_days_left,
        )
        .where(NodeCheck.checked_at >= period_start, NodeCheck.checked_at <= moment)
        .order_by(NodeCheck.checked_at.asc())
    ).all()

    edge_all = [[0.0, 0.0, 0.0] for _ in range(bucket_count)]
    edge_api = [[0.0, 0.0, 0.0] for _ in range(bucket_count)]
    edge_by_inst: dict[int, list[list[float]]] = {
        int(inst.id): [[0.0, 0.0, 0.0] for _ in range(bucket_count)] for inst in instances
    }
    cert_by_inst: dict[int, int | None] = {}
    probe_total = 0
    probe_latency_sum = 0.0

    for node_id, checked_at, target, ok, latency_ms, cert_days in check_rows:
        idx = _bucket_index(
            checked_at,
            period_start=period_start,
            window_seconds=window_seconds,
            bucket_seconds=bucket_seconds,
            bucket_count=bucket_count,
        )
        if idx is None:
            continue
        ok_val = 1.0 if ok else 0.0
        lat = float(latency_ms or 0)
        probe_total += 1
        probe_latency_sum += lat
        edge_all[idx][0] += 1.0
        edge_all[idx][1] += ok_val
        edge_all[idx][2] += lat
        if target == "api":
            edge_api[idx][0] += 1.0
            edge_api[idx][1] += ok_val
            edge_api[idx][2] += lat
        inst_id = node_to_instance.get(int(node_id))
        if inst_id is not None and inst_id in edge_by_inst:
            edge_by_inst[inst_id][idx][0] += 1.0
            edge_by_inst[inst_id][idx][1] += ok_val
            edge_by_inst[inst_id][idx][2] += lat
            if cert_days is not None:
                cert_by_inst[inst_id] = int(cert_days)

    # 4. 服务器节点资源样本（NodeMetricSample）
    sample_rows = center.execute(
        select(
            NodeMetricSample.node_id,
            NodeMetricSample.sampled_at,
            NodeMetricSample.cpu_percent,
            NodeMetricSample.memory_percent,
        )
        .where(NodeMetricSample.sampled_at >= period_start, NodeMetricSample.sampled_at <= moment)
        .order_by(NodeMetricSample.sampled_at.asc())
    ).all()

    node_all = [[0.0, 0.0, 0.0, 0.0] for _ in range(bucket_count)]  # total, ok, cpu_sum, mem_sum
    samples_by_node: dict[int, list[list[float]]] = {
        int(n.id): [[0.0, 0.0, 0.0, 0.0] for _ in range(bucket_count)] for n in nodes
    }
    for node_id, sampled_at, cpu_pct, mem_pct in sample_rows:
        idx = _bucket_index(
            sampled_at,
            period_start=period_start,
            window_seconds=window_seconds,
            bucket_seconds=bucket_seconds,
            bucket_count=bucket_count,
        )
        if idx is None:
            continue
        cpu = float(cpu_pct or 0.0)
        mem = float(mem_pct or 0.0)
        healthy = 1.0 if (cpu < monitoring.CPU_ALERT_PERCENT and mem < monitoring.MEMORY_ALERT_PERCENT) else 0.0
        node_all[idx][0] += 1.0
        node_all[idx][1] += healthy
        node_all[idx][2] += cpu
        node_all[idx][3] += mem
        nid = int(node_id)
        if nid in samples_by_node:
            samples_by_node[nid][idx][0] += 1.0
            samples_by_node[nid][idx][1] += healthy
            samples_by_node[nid][idx][2] += cpu
            samples_by_node[nid][idx][3] += mem

    # 5. Redis 业务 HTTP 请求指标（最多覆盖最近 24h TTL）
    http_window = min(window_seconds, performance.MAX_WINDOW_SECONDS)
    biz_stats_buckets = [performance._empty_route_stats() for _ in range(bucket_count)]
    all_stats_buckets = [performance._empty_route_stats() for _ in range(bucket_count)]
    period_start_ts = int(period_start.replace(tzinfo=UTC).timestamp())
    period_end_ts = int(period_end.replace(tzinfo=UTC).timestamp())
    try:
        increments, _, _ = performance._load_window_increments(http_window)
        for epoch_sec, fields in increments.items():
            if not (period_start_ts <= epoch_sec <= period_end_ts):
                continue
            idx = min(bucket_count - 1, max(0, (epoch_sec - period_start_ts) // bucket_seconds))
            per_minute = performance._collect_route_stats({epoch_sec: fields})
            biz_items = [val for (_, route), val in per_minute.items() if core_metrics.is_business_route(route)]
            all_items = list(per_minute.values())
            if biz_items:
                biz_stats_buckets[idx] = performance._merge_stats([biz_stats_buckets[idx], *biz_items])
            if all_items:
                all_stats_buckets[idx] = performance._merge_stats([all_stats_buckets[idx], *all_items])
        biz_summary = performance.business_requests_overview(http_window)
        all_http_summary = performance.performance_overview(http_window)
    except Exception as exc:  # noqa: BLE001 - fail-open
        logger.warning("读取 HTTP 业务指标失败：%s", str(exc)[:160])
        biz_summary = {}
        all_http_summary = {}

    # 6. TikTok Webhook 聚合指标（覆盖最近 24h）
    try:
        wm_data = webhook_metrics.webhook_metrics(center, window_seconds=http_window)
    except Exception as exc:  # noqa: BLE001 - fail-open
        logger.warning("读取 Webhook 指标失败：%s", str(exc)[:160])
        wm_data = {}

    gw = wm_data.get("gateway") if isinstance(wm_data.get("gateway"), Mapping) else {}
    totals = wm_data.get("totals") if isinstance(wm_data.get("totals"), Mapping) else {}
    gw_delivered = _safe_int(gw.get("delivered"))
    gw_failed = _safe_int(gw.get("dead")) + _safe_int(gw.get("unroutable"))
    gw_total = gw_delivered + gw_failed
    gw_rate_pct = _pct(gw_delivered, gw_total) if gw_total > 0 else (
        round(_safe_float(gw.get("success_rate")) * 100.0, 2) if gw.get("success_rate") is not None else None
    )
    refresh_ok = _safe_int(totals.get("refresh_completed"))
    refresh_dead = _safe_int(totals.get("orders_dead"))
    refresh_total = refresh_ok + refresh_dead
    refresh_rate_pct = _pct(refresh_ok, refresh_total) if refresh_total > 0 else None

    combined_good = gw_delivered + refresh_ok
    combined_total = gw_total + refresh_total
    webhook_pct = _pct(combined_good, combined_total) if combined_total > 0 else gw_rate_pct

    # --- Service 1: TikTok Webhook 同步服务 ---
    wh_crit, wh_warn = _alert_bucket_flags(
        alerts, windows, alert_types=WEBHOOK_ALERT_ALL, period_end=period_end
    )
    wh_buckets: list[dict[str, Any]] = []
    for idx, win in enumerate(windows):
        p_tot = int(edge_api[idx][0])
        p_ok = int(edge_api[idx][1])
        p_rate = _pct(p_ok, p_tot)
        p_lat = round(edge_api[idx][2] / p_tot, 1) if p_tot > 0 else None
        if wh_crit[idx]:
            b_status, b_rate, b_note = "outage", 0.0, "该时段触发 Webhook 严重告警"
        elif wh_warn[idx]:
            b_status, b_rate, b_note = "minor", 97.5, "该时段触发 Webhook 延迟或积压预警"
        elif p_tot > 0:
            b_status = _bucket_status(p_rate, p_tot)
            b_rate = p_rate
            b_note = "网关及接收端 /readyz 探针正常，无 Webhook 异常告警"
        else:
            b_status, b_rate, b_note = "no_data", None, "该时段无链路探针与事件记录"
        wh_buckets.append(
            _make_bucket(
                win,
                status=b_status,
                rate_pct=b_rate,
                total=p_tot,
                failed=max(0, p_tot - p_ok),
                avg_ms=p_lat,
                note=b_note,
            )
        )
    if webhook_pct is None:
        webhook_pct = _weighted_pct_from_buckets(wh_buckets)

    wh_sub_components = [
        {
            "key": "webhook_gateway",
            "name": "Webhook 网关接入与投递",
            "status": _service_status_from_pct(gw_rate_pct, has_critical=gw_failed > 0),
            "availability_pct": gw_rate_pct,
            "summary": f"已投递 {gw_delivered} · 失败/死信 {gw_failed} · 积压 {_safe_int(gw.get('pending'))}",
            "buckets": wh_buckets,
        },
        {
            "key": "webhook_refresh",
            "name": "订单刷新与落库队列",
            "status": _service_status_from_pct(refresh_rate_pct, has_critical=refresh_dead > 0),
            "availability_pct": refresh_rate_pct,
            "summary": f"已写入 {_safe_int(totals.get('orders_written'))} · 刷新完成 {refresh_ok} · 待处理 {_safe_int(totals.get('orders_pending'))}",
            "buckets": wh_buckets,
        },
    ]
    service_webhook = {
        "key": "webhook_pipeline",
        "name": "TikTok Webhook 同步服务 (Webhook Service)",
        "description": "监控统一入口网关验签转发、投递队列与租户订单刷新落库成功率。",
        "metric_label": "成功率",
        "status": _service_status_from_pct(
            webhook_pct,
            has_critical=any(a.alert_type in WEBHOOK_ALERT_CRITICAL for a in open_alerts),
            has_warning=any(a.alert_type in WEBHOOK_ALERT_WARNING for a in open_alerts),
        ),
        "availability_pct": webhook_pct,
        "summary": (
            f"网关已投递 {gw_delivered} · 失败 {gw_failed} · 末次延迟 {_safe_int(gw.get('last_delivery_latency_ms'))}ms"
            if gw.get("available")
            else "网关管理接口暂未连接，显示租户侧指标与链路探针"
        ),
        "buckets": wh_buckets,
        "components": wh_sub_components,
    }

    # --- Service 2: 业务请求服务 (Business API) ---
    biz_req_count = _safe_int(biz_summary.get("request_count"))
    biz_5xx = _safe_int(biz_summary.get("error_5xx"))
    biz_p95 = biz_summary.get("p95_ms")
    biz_rate_direct = _pct(max(0, biz_req_count - biz_5xx), biz_req_count) if biz_req_count > 0 else None

    all_req_count = _safe_int(all_http_summary.get("request_count"))
    all_5xx = _safe_int(all_http_summary.get("error_5xx"))
    all_rate_direct = _pct(max(0, all_req_count - all_5xx), all_req_count) if all_req_count > 0 else None

    biz_timeline = _build_http_buckets(
        windows,
        biz_stats_buckets,
        fallback_api_probes=edge_api,
        primary_note="实时业务 HTTP 请求（排除平台管理与探针）",
    )
    pure_biz_buckets = _build_http_buckets(
        windows, biz_stats_buckets, fallback_api_probes=None, primary_note="业务接口"
    )
    pure_all_buckets = _build_http_buckets(
        windows, all_stats_buckets, fallback_api_probes=None, primary_note="全站接口"
    )
    biz_pct = biz_rate_direct if biz_rate_direct is not None else _weighted_pct_from_buckets(biz_timeline)
    service_business = {
        "key": "business_api",
        "name": "业务请求服务 (Business API)",
        "description": "监控订单、商品、库存与店铺等租户核心 HTTP 接口的非 5xx 成功率与 P95 响应耗时。",
        "metric_label": "成功率",
        "status": _service_status_from_pct(biz_pct),
        "availability_pct": biz_pct,
        "summary": (
            f"近 24h 请求 {biz_req_count} · 5xx {biz_5xx} · P95 {biz_p95 if biz_p95 is not None else '-'}ms"
            if biz_req_count > 0
            else "近 24h 暂无业务 HTTP 流量（空闲时段使用 API 探针兜底展示）"
        ),
        "buckets": biz_timeline,
        "components": [
            {
                "key": "business_routes",
                "name": "租户业务接口（订单/商品/库存/店铺）",
                "status": _service_status_from_pct(biz_rate_direct),
                "availability_pct": biz_rate_direct,
                "summary": f"请求 {biz_req_count} · 5xx {biz_5xx} · P95 {biz_p95 if biz_p95 is not None else '-'}ms",
                "buckets": pure_biz_buckets,
            },
            {
                "key": "all_http_routes",
                "name": "全站 HTTP 接口（含平台与登录认证）",
                "status": _service_status_from_pct(all_rate_direct),
                "availability_pct": all_rate_direct,
                "summary": f"请求 {all_req_count} · 5xx {all_5xx} · P95 {all_http_summary.get('p95_ms') if all_http_summary.get('p95_ms') is not None else '-'}ms",
                "buckets": pure_all_buckets,
            },
        ],
    }

    # --- Service 3: 公网访问与 HTTPS 探测 (Public Edge) ---
    edge_crit, edge_warn = _alert_bucket_flags(
        alerts, windows, alert_types=EDGE_ALERT_TYPES, period_end=period_end
    )
    edge_buckets = _build_probe_buckets(
        windows, edge_all, edge_crit, edge_warn, ok_note="公网根路径 / 与 /readyz 探测"
    )
    edge_pct = _weighted_pct_from_buckets(edge_buckets)
    edge_sub_components = []
    for inst in instances:
        iid = int(inst.id)
        icrit, iwarn = _alert_bucket_flags(
            alerts, windows, alert_types=EDGE_ALERT_TYPES, instance_id=iid, period_end=period_end
        )
        ibuckets = _build_probe_buckets(
            windows, edge_by_inst[iid], icrit, iwarn, ok_note=f"{inst.domain} 公网探测"
        )
        ipct = _weighted_pct_from_buckets(ibuckets)
        cert_days = cert_by_inst.get(iid)
        inst_lat_vals = [b["avg_ms"] for b in ibuckets if b["avg_ms"] is not None]
        avg_lat_str = f"{round(sum(inst_lat_vals) / len(inst_lat_vals), 1)}ms" if inst_lat_vals else "-"
        cert_str = f" · 证书剩余 {cert_days} 天" if cert_days is not None else ""
        edge_sub_components.append(
            {
                "key": f"instance_{iid}",
                "name": f"{inst.name} ({inst.domain})",
                "status": _service_status_from_pct(ipct),
                "availability_pct": ipct,
                "summary": f"平均延迟 {avg_lat_str}{cert_str}",
                "buckets": ibuckets,
            }
        )
    probe_avg_ms = round(probe_latency_sum / probe_total, 1) if probe_total > 0 else None
    service_edge = {
        "key": "public_edge",
        "name": "公网访问与 HTTPS 探测 (Public Edge)",
        "description": "监控所有实例公网域名 HTTPS 可达性、/readyz 状态与 TLS 证书有效期。",
        "metric_label": "可用性",
        "status": _service_status_from_pct(
            edge_pct,
            has_critical=any(a.alert_type in EDGE_ALERT_TYPES and a.severity == "critical" for a in open_alerts),
        ),
        "availability_pct": edge_pct,
        "summary": f"{len(instances)} 个接入实例 · 累计 {probe_total} 次探测 · 平均 {probe_avg_ms if probe_avg_ms is not None else '-'}ms",
        "buckets": edge_buckets,
        "components": edge_sub_components,
    }

    # --- Service 4: 服务器节点与探针 (Server Nodes) ---
    node_crit, node_warn = _alert_bucket_flags(
        alerts, windows, alert_types=NODE_ALERT_TYPES, period_end=period_end
    )
    node_buckets: list[dict[str, Any]] = []
    for idx, win in enumerate(windows):
        tot = int(node_all[idx][0])
        ok = int(node_all[idx][1])
        rate = _pct(ok, tot)
        avg_cpu = round(node_all[idx][2] / tot, 1) if tot > 0 else None
        avg_mem = round(node_all[idx][3] / tot, 1) if tot > 0 else None
        note = (
            f"CPU 均值 {avg_cpu}% · 内存均值 {avg_mem}%（{tot} 次上报）"
            if tot > 0
            else ("节点离线或告警" if (node_crit[idx] or node_warn[idx]) else "暂无节点采样")
        )
        node_buckets.append(
            _make_bucket(
                win,
                status=_bucket_status(rate, tot, has_critical=node_crit[idx], has_warning=node_warn[idx]),
                rate_pct=rate,
                total=tot,
                failed=max(0, tot - ok),
                note=note,
            )
        )
    node_pct = _weighted_pct_from_buckets(node_buckets)
    online_nodes = sum(1 for n in nodes if n.status == "online")
    node_sub_components = []
    for n in nodes:
        nid = int(n.id)
        ncrit, nwarn = _alert_bucket_flags(
            alerts, windows, alert_types=NODE_ALERT_TYPES, node_id=nid, period_end=period_end
        )
        raw_arr = samples_by_node[nid]
        nbuckets: list[dict[str, Any]] = []
        for idx, win in enumerate(windows):
            tot = int(raw_arr[idx][0])
            ok = int(raw_arr[idx][1])
            rate = _pct(ok, tot)
            ncpu = round(raw_arr[idx][2] / tot, 1) if tot > 0 else None
            nmem = round(raw_arr[idx][3] / tot, 1) if tot > 0 else None
            nbuckets.append(
                _make_bucket(
                    win,
                    status=_bucket_status(rate, tot, has_critical=ncrit[idx], has_warning=nwarn[idx]),
                    rate_pct=rate,
                    total=tot,
                    failed=max(0, tot - ok),
                    note=(
                        f"CPU {ncpu}% · 内存 {nmem}%"
                        if tot > 0
                        else ("节点离线或告警" if (ncrit[idx] or nwarn[idx]) else "暂无采样")
                    ),
                )
            )
        inst_name = instance_map[int(n.instance_id)].name if int(n.instance_id) in instance_map else ""
        label_name = f"{n.hostname or f'节点 #{nid}'}" + (f" ({inst_name})" if inst_name else "")
        npct = _weighted_pct_from_buckets(nbuckets)
        node_sub_components.append(
            {
                "key": f"node_{nid}",
                "name": label_name,
                "status": "outage" if n.status == "offline" else _service_status_from_pct(npct),
                "availability_pct": npct,
                "summary": f"{n.cpu_cores}C / {round((n.memory_total_mb or 0) / 1024, 1)}G · 状态 {n.status}",
                "buckets": nbuckets,
            }
        )
    service_nodes = {
        "key": "server_nodes",
        "name": "服务器节点与探针 (Server Nodes)",
        "description": "监控各实例宿主机 CPU/内存负载合规率与运维 Agent 在线心跳。",
        "metric_label": "可用性",
        "status": _service_status_from_pct(
            node_pct,
            has_critical=any(n.status == "offline" for n in nodes),
        ),
        "availability_pct": node_pct,
        "summary": f"在线节点 {online_nodes}/{len(nodes)} · 阈值 CPU<{int(monitoring.CPU_ALERT_PERCENT)}% / MEM<{int(monitoring.MEMORY_ALERT_PERCENT)}%",
        "buckets": node_buckets,
        "components": node_sub_components,
    }

    # --- Service 5: 基础架构核心组件 (Core Infrastructure) ---
    infra_ok_count = sum(1 for c in infra_components if c.get("status") in ("ok", "not_applicable"))
    infra_sub_components = []
    for comp in infra_components:
        cname = str(comp.get("name") or "")
        if cname == "business_db" and comp.get("status") == "not_applicable":
            continue
        c_status = str(comp.get("status") or "unknown")
        mapped_status = (
            "operational"
            if c_status == "ok"
            else ("degraded" if c_status in ("stale", "degraded") else ("outage" if c_status == "error" else "unknown"))
        )
        lat = comp.get("latency_ms")
        summary_msg = str(comp.get("message") or "-")
        if lat is not None:
            summary_msg = f"{summary_msg} · 延迟 {lat}ms"
        infra_sub_components.append(
            {
                "key": f"infra_{cname}",
                "name": str(comp.get("label") or cname),
                "status": mapped_status,
                "availability_pct": 100.0 if c_status == "ok" else (95.0 if mapped_status == "degraded" else 0.0),
                "summary": summary_msg,
                "buckets": edge_buckets,
            }
        )
    infra_pct = edge_pct if infra_overall == "healthy" else (95.0 if infra_overall == "degraded" else 50.0)
    service_infra = {
        "key": "core_infra",
        "name": "基础架构核心组件 (Core Infrastructure)",
        "description": "监控中心 MySQL 身份库、Redis 缓存队列、异步 Worker 与 Scheduler 定时调度心跳。",
        "metric_label": "可用性",
        "status": (
            "operational"
            if infra_overall == "healthy"
            else ("degraded" if infra_overall == "degraded" else "outage")
        ),
        "availability_pct": infra_pct,
        "summary": f"{infra_ok_count}/{len(infra_components)} 项实时检测通过",
        "buckets": edge_buckets,
        "components": infra_sub_components,
    }

    overall_code, overall_title, overall_subtitle = _overall_banner(
        infra_overall,
        open_critical_alerts=open_critical_alerts,
        open_alerts=len(open_alerts),
        webhook_pct=webhook_pct,
        business_pct=biz_pct,
    )

    return {
        "overall": overall_code,
        "overall_title": overall_title,
        "overall_subtitle": overall_subtitle,
        "checked_at": _iso(moment),
        "range": key,
        "range_label": range_label,
        "period_start": _iso(period_start),
        "period_end": _iso(period_end),
        "bucket_minutes": bucket_seconds // 60,
        "kpis": {
            "webhook_success_rate": webhook_pct,
            "webhook_delivered": gw_delivered,
            "webhook_failed": gw_failed,
            "webhook_pending": _safe_int(gw.get("pending")),
            "webhook_orders_written": _safe_int(totals.get("orders_written")),
            "business_success_rate": biz_pct,
            "business_requests": biz_req_count,
            "business_5xx": biz_5xx,
            "business_p95_ms": biz_p95,
            "public_availability_pct": edge_pct,
            "probe_samples": probe_total,
            "probe_avg_ms": probe_avg_ms,
            "open_alerts": len(open_alerts),
            "online_nodes": online_nodes,
            "total_nodes": len(nodes),
        },
        "services": [
            service_webhook,
            service_business,
            service_edge,
            service_nodes,
            service_infra,
        ],
        "top_routes": (biz_summary.get("routes") or [])[:15],
        "components": infra_components,
    }


__all__ = ["status_board"]
