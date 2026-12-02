"""轻量级 Prometheus Text Exposition 指标采集与安全暴露。

不依赖第三方 ``prometheus-client`` 包，直接输出标准 Prometheus v0.0.4
文本格式（Counter / Histogram / Gauge），供 Prometheus 定时抓取：

* ``erp_http_requests_total{method,route,status_class}``
* ``erp_http_request_errors_total{method,route}``
* ``erp_http_request_duration_seconds_{bucket,sum,count}{method,route}``
* ``erp_db_pool_size{pool}`` / ``erp_db_pool_checkedout{pool}`` / ``erp_db_pool_overflow{pool}``
* ``erp_tenant_engines_cached`` / ``erp_tenant_engines_capacity``
* ``erp_process_uptime_seconds`` / ``erp_app_info{version,mode}``
"""

from __future__ import annotations

import hmac
import ipaddress
import threading
import time
from collections import defaultdict

from fastapi import HTTPException, Request

from app.core.config import settings

HISTOGRAM_BUCKETS_SECONDS: tuple[float, ...] = (
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
)

_START_MONOTONIC = time.monotonic()
_LOCK = threading.Lock()
_HTTP_REQUESTS: dict[tuple[str, str, str], int] = defaultdict(int)
_HTTP_ERRORS: dict[tuple[str, str], int] = defaultdict(int)
_HTTP_HIST_BUCKETS: dict[tuple[str, str], list[int]] = {}
_HTTP_HIST_SUM: dict[tuple[str, str], float] = defaultdict(float)
_HTTP_HIST_COUNT: dict[tuple[str, str], int] = defaultdict(int)


def _escape_label(value: object) -> str:
    text = str(value or "")
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _format_labels(labels: dict[str, object]) -> str:
    if not labels:
        return ""
    parts = [f'{k}="{_escape_label(v)}"' for k, v in labels.items()]
    return "{" + ",".join(parts) + "}"


def _status_class(status_code: int) -> str:
    code = int(status_code)
    if 100 <= code < 600:
        return f"{code // 100}xx"
    return "other"


def record_http_observation(
    *,
    method: str,
    route: str,
    status_code: int,
    duration_seconds: float,
) -> None:
    """线程安全地记录一次 HTTP 请求观测值（Counter + Histogram）。"""
    clean_method = (method or "GET").upper()[:16]
    clean_route = (route or "/")[:160]
    s_class = _status_class(status_code)
    elapsed = max(0.0, float(duration_seconds))

    with _LOCK:
        _HTTP_REQUESTS[(clean_method, clean_route, s_class)] += 1
        if int(status_code) >= 500:
            _HTTP_ERRORS[(clean_method, clean_route)] += 1

        hist_key = (clean_method, clean_route)
        counts = _HTTP_HIST_BUCKETS.get(hist_key)
        if counts is None:
            counts = [0] * (len(HISTOGRAM_BUCKETS_SECONDS) + 1)
            _HTTP_HIST_BUCKETS[hist_key] = counts
        placed = False
        for idx, upper in enumerate(HISTOGRAM_BUCKETS_SECONDS):
            if elapsed <= upper:
                counts[idx] += 1
                placed = True
                break
        if not placed:
            counts[-1] += 1
        _HTTP_HIST_SUM[hist_key] += elapsed
        _HTTP_HIST_COUNT[hist_key] += 1


def reset_metrics() -> None:
    """单元测试辅助：重置内存指标计数器与直方图。"""
    with _LOCK:
        _HTTP_REQUESTS.clear()
        _HTTP_ERRORS.clear()
        _HTTP_HIST_BUCKETS.clear()
        _HTTP_HIST_SUM.clear()
        _HTTP_HIST_COUNT.clear()


def _safe_pool_stats() -> dict[str, dict[str, int]]:
    try:
        from app.db.session import pool_stats

        return pool_stats()
    except Exception:  # noqa: BLE001 - /metrics 不能因连接池统计异常而失败
        return {
            "center": {"initialized": 0, "size": 0, "checkedout": 0, "overflow": 0},
            "tenant": {"engines": 0, "capacity": 0, "size": 0, "checkedout": 0, "overflow": 0},
        }


def render_metrics() -> str:
    """渲染 Prometheus v0.0.4 文本指标。"""
    with _LOCK:
        req_snapshot = sorted(_HTTP_REQUESTS.items())
        err_snapshot = sorted(_HTTP_ERRORS.items())
        hist_keys = sorted(_HTTP_HIST_COUNT.keys())
        hist_buckets = {k: list(_HTTP_HIST_BUCKETS[k]) for k in hist_keys}
        hist_sums = {k: float(_HTTP_HIST_SUM[k]) for k in hist_keys}
        hist_counts = {k: int(_HTTP_HIST_COUNT[k]) for k in hist_keys}

    lines: list[str] = []

    lines.append("# HELP erp_app_info ERP application build and deployment metadata.")
    lines.append("# TYPE erp_app_info gauge")
    lines.append(
        f"erp_app_info{_format_labels({'version': settings.app_version or 'dev', 'mode': settings.deployment_mode})} 1"
    )

    lines.append("# HELP erp_process_uptime_seconds Process uptime in seconds.")
    lines.append("# TYPE erp_process_uptime_seconds gauge")
    lines.append(f"erp_process_uptime_seconds {max(0.0, time.monotonic() - _START_MONOTONIC):.3f}")

    lines.append("# HELP erp_http_requests_total Total HTTP requests handled.")
    lines.append("# TYPE erp_http_requests_total counter")
    for (method, route, s_class), count in req_snapshot:
        lbl = _format_labels({"method": method, "route": route, "status_class": s_class})
        lines.append(f"erp_http_requests_total{lbl} {count}")

    lines.append("# HELP erp_http_request_errors_total Total 5xx HTTP responses.")
    lines.append("# TYPE erp_http_request_errors_total counter")
    for (method, route), count in err_snapshot:
        lbl = _format_labels({"method": method, "route": route})
        lines.append(f"erp_http_request_errors_total{lbl} {count}")

    lines.append("# HELP erp_http_request_duration_seconds HTTP request latency histogram.")
    lines.append("# TYPE erp_http_request_duration_seconds histogram")
    for key in hist_keys:
        method, route = key
        raw_buckets = hist_buckets[key]
        cumulative = 0
        for idx, upper in enumerate(HISTOGRAM_BUCKETS_SECONDS):
            cumulative += raw_buckets[idx]
            lbl = _format_labels({"method": method, "route": route, "le": f"{upper:g}"})
            lines.append(f"erp_http_request_duration_seconds_bucket{lbl} {cumulative}")
        cumulative += raw_buckets[-1]
        inf_lbl = _format_labels({"method": method, "route": route, "le": "+Inf"})
        lines.append(f"erp_http_request_duration_seconds_bucket{inf_lbl} {cumulative}")
        base_lbl = _format_labels({"method": method, "route": route})
        lines.append(f"erp_http_request_duration_seconds_sum{base_lbl} {hist_sums[key]:.6f}")
        lines.append(f"erp_http_request_duration_seconds_count{base_lbl} {hist_counts[key]}")

    pools = _safe_pool_stats()
    lines.append("# HELP erp_db_pool_size Configured/active SQLAlchemy pool size.")
    lines.append("# TYPE erp_db_pool_size gauge")
    lines.append("# HELP erp_db_pool_checkedout Currently checked out DB connections.")
    lines.append("# TYPE erp_db_pool_checkedout gauge")
    lines.append("# HELP erp_db_pool_overflow Currently open overflow DB connections.")
    lines.append("# TYPE erp_db_pool_overflow gauge")
    for pool_name in ("center", "tenant"):
        stat = pools.get(pool_name) or {}
        lbl = _format_labels({"pool": pool_name})
        lines.append(f"erp_db_pool_size{lbl} {int(stat.get('size', 0))}")
        lines.append(f"erp_db_pool_checkedout{lbl} {int(stat.get('checkedout', 0))}")
        lines.append(f"erp_db_pool_overflow{lbl} {int(stat.get('overflow', 0))}")

    tenant_stat = pools.get("tenant") or {}
    lines.append("# HELP erp_tenant_engines_cached Cached tenant SQLAlchemy engines in LRU.")
    lines.append("# TYPE erp_tenant_engines_cached gauge")
    lines.append(f"erp_tenant_engines_cached {int(tenant_stat.get('engines', 0))}")
    lines.append("# HELP erp_tenant_engines_capacity Max capacity of cached tenant SQLAlchemy engines.")
    lines.append("# TYPE erp_tenant_engines_capacity gauge")
    lines.append(f"erp_tenant_engines_capacity {int(tenant_stat.get('capacity', 0))}")

    return "\n".join(lines) + "\n"


def _is_internal_client(host: str | None) -> bool:
    raw = (host or "").strip()
    if not raw:
        return False
    if raw in {"testclient", "localhost"}:
        return True
    try:
        addr = ipaddress.ip_address(raw)
    except ValueError:
        return False
    return addr.is_loopback or addr.is_private or addr.is_link_local


def verify_metrics_access(request: Request) -> None:
    """校验 Prometheus ``/metrics`` 抓取权限。"""
    if not settings.prometheus_metrics_enabled:
        raise HTTPException(status_code=404, detail="metrics disabled")

    expected_token = (settings.prometheus_metrics_token or "").strip()
    if expected_token:
        provided = (request.headers.get("x-metrics-token") or "").strip()
        if not provided:
            auth = (request.headers.get("authorization") or "").strip()
            if auth.lower().startswith("bearer "):
                provided = auth[7:].strip()
        if not provided or not hmac.compare_digest(provided, expected_token):
            raise HTTPException(status_code=401, detail="unauthorized")
        return

    client_host = request.client.host if request.client else ""
    if not _is_internal_client(client_host):
        raise HTTPException(status_code=403, detail="forbidden")


__all__ = [
    "HISTOGRAM_BUCKETS_SECONDS",
    "record_http_observation",
    "render_metrics",
    "reset_metrics",
    "verify_metrics_access",
]
