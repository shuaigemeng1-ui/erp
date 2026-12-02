"""独立集成网关 Prometheus 指标采集与暴露（零 app.core / app.shared 依赖）。"""

from __future__ import annotations

import ipaddress
import threading
import time
from collections import defaultdict
from typing import TYPE_CHECKING

from fastapi import Request

from app.modules.gateway.config import GatewayConfig
from app.modules.gateway.security import constant_time_equals

if TYPE_CHECKING:
    from app.modules.gateway.store import GatewayStore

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


class GatewayMetricsError(Exception):
    """网关指标端点鉴权或开关拒绝异常（由网关全局异常处理转换为 JSON）。"""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        self.status_code = int(status_code)
        self.code = code
        self.message = message
        super().__init__(message)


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


class GatewayMetricsRegistry:
    """每个网关 FastAPI 实例独立的内存 Prometheus 指标注册表。"""

    def __init__(self) -> None:
        self._start_monotonic = time.monotonic()
        self._lock = threading.Lock()
        self._requests: dict[tuple[str, str, str], int] = defaultdict(int)
        self._hist_buckets: dict[tuple[str, str], list[int]] = {}
        self._hist_sum: dict[tuple[str, str], float] = defaultdict(float)
        self._hist_count: dict[tuple[str, str], int] = defaultdict(int)

    def record(self, *, method: str, route: str, status_code: int, duration_seconds: float) -> None:
        clean_method = (method or "GET").upper()[:16]
        clean_route = (route or "/")[:160]
        s_class = _status_class(status_code)
        elapsed = max(0.0, float(duration_seconds))

        with self._lock:
            self._requests[(clean_method, clean_route, s_class)] += 1
            hist_key = (clean_method, clean_route)
            buckets = self._hist_buckets.get(hist_key)
            if buckets is None:
                buckets = [0] * (len(HISTOGRAM_BUCKETS_SECONDS) + 1)
                self._hist_buckets[hist_key] = buckets
            placed = False
            for idx, upper in enumerate(HISTOGRAM_BUCKETS_SECONDS):
                if elapsed <= upper:
                    buckets[idx] += 1
                    placed = True
                    break
            if not placed:
                buckets[-1] += 1
            self._hist_sum[hist_key] += elapsed
            self._hist_count[hist_key] += 1

    def render(self, store: GatewayStore, *, version: str = "1.0.0") -> str:
        with self._lock:
            req_snapshot = sorted(self._requests.items())
            hist_keys = sorted(self._hist_count.keys())
            hist_buckets = {k: list(self._hist_buckets[k]) for k in hist_keys}
            hist_sums = {k: float(self._hist_sum[k]) for k in hist_keys}
            hist_counts = {k: int(self._hist_count[k]) for k in hist_keys}

        lines: list[str] = []
        lines.append("# HELP erp_gateway_info ERP Integration Gateway metadata.")
        lines.append("# TYPE erp_gateway_info gauge")
        lines.append(f"erp_gateway_info{_format_labels({'version': version or '1.0.0'})} 1")

        lines.append("# HELP erp_gateway_process_uptime_seconds Gateway uptime in seconds.")
        lines.append("# TYPE erp_gateway_process_uptime_seconds gauge")
        lines.append(
            f"erp_gateway_process_uptime_seconds {max(0.0, time.monotonic() - self._start_monotonic):.3f}"
        )

        lines.append("# HELP erp_gateway_http_requests_total Total gateway HTTP requests handled.")
        lines.append("# TYPE erp_gateway_http_requests_total counter")
        for (method, route, s_class), count in req_snapshot:
            lbl = _format_labels({"method": method, "route": route, "status_class": s_class})
            lines.append(f"erp_gateway_http_requests_total{lbl} {count}")

        lines.append("# HELP erp_gateway_http_request_duration_seconds Gateway HTTP request latency histogram.")
        lines.append("# TYPE erp_gateway_http_request_duration_seconds histogram")
        for key in hist_keys:
            method, route = key
            raw_buckets = hist_buckets[key]
            cumulative = 0
            for idx, upper in enumerate(HISTOGRAM_BUCKETS_SECONDS):
                cumulative += raw_buckets[idx]
                lbl = _format_labels({"method": method, "route": route, "le": f"{upper:g}"})
                lines.append(f"erp_gateway_http_request_duration_seconds_bucket{lbl} {cumulative}")
            cumulative += raw_buckets[-1]
            inf_lbl = _format_labels({"method": method, "route": route, "le": "+Inf"})
            lines.append(f"erp_gateway_http_request_duration_seconds_bucket{inf_lbl} {cumulative}")
            base_lbl = _format_labels({"method": method, "route": route})
            lines.append(f"erp_gateway_http_request_duration_seconds_sum{base_lbl} {hist_sums[key]:.6f}")
            lines.append(f"erp_gateway_http_request_duration_seconds_count{base_lbl} {hist_counts[key]}")

        try:
            inst = store.instance_counts()
        except Exception:  # noqa: BLE001
            inst = {"total": 0, "active": 0, "verified": 0}
        lines.append("# HELP erp_gateway_instances Gateway registered tenant instances by state.")
        lines.append("# TYPE erp_gateway_instances gauge")
        for state in ("total", "active", "verified"):
            lines.append(
                f"erp_gateway_instances{_format_labels({'state': state})} {int(inst.get(state, 0))}"
            )

        try:
            wh = store.webhook_stats()
        except Exception:  # noqa: BLE001
            wh = {}
        lines.append("# HELP erp_gateway_webhook_events Gateway webhook events by status.")
        lines.append("# TYPE erp_gateway_webhook_events gauge")
        for status_name in ("pending", "delivered", "dead", "unroutable"):
            lines.append(
                f"erp_gateway_webhook_events{_format_labels({'status': status_name})} {int(wh.get(status_name) or 0)}"
            )
        lines.append("# HELP erp_gateway_webhook_due Pending webhook events currently due for dispatch.")
        lines.append("# TYPE erp_gateway_webhook_due gauge")
        lines.append(f"erp_gateway_webhook_due {int(wh.get('due') or 0)}")
        lines.append("# HELP erp_gateway_webhook_retry Pending webhook events awaiting retry.")
        lines.append("# TYPE erp_gateway_webhook_retry gauge")
        lines.append(f"erp_gateway_webhook_retry {int(wh.get('retry') or 0)}")
        lines.append("# HELP erp_gateway_webhook_leased Webhook events currently leased by dispatcher.")
        lines.append("# TYPE erp_gateway_webhook_leased gauge")
        lines.append(f"erp_gateway_webhook_leased {int(wh.get('leased') or 0)}")
        lines.append(
            "# HELP erp_gateway_webhook_oldest_pending_age_seconds Age in seconds of oldest pending webhook event."
        )
        lines.append("# TYPE erp_gateway_webhook_oldest_pending_age_seconds gauge")
        lines.append(
            f"erp_gateway_webhook_oldest_pending_age_seconds {int(wh.get('oldest_pending_age_seconds') or 0)}"
        )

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


def verify_gateway_metrics_access(cfg: GatewayConfig, request: Request) -> None:
    if not getattr(cfg, "metrics_enabled", True):
        raise GatewayMetricsError(404, "gateway_metrics_disabled", "网关指标端点已关闭")

    expected = (getattr(cfg, "metrics_token", "") or "").strip()
    if expected:
        provided = (request.headers.get("x-metrics-token") or "").strip()
        if not provided:
            auth = (request.headers.get("authorization") or "").strip()
            if auth.lower().startswith("bearer "):
                provided = auth[7:].strip()
        if not provided or not constant_time_equals(provided, expected):
            raise GatewayMetricsError(401, "gateway_metrics_unauthorized", "无权访问网关指标")
        return

    client_host = request.client.host if request.client else ""
    if not _is_internal_client(client_host):
        raise GatewayMetricsError(403, "gateway_metrics_forbidden", "仅允许内网或携带指标令牌访问")


__all__ = [
    "GatewayMetricsError",
    "GatewayMetricsRegistry",
    "verify_gateway_metrics_access",
]
