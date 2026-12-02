"""平台监控分项状态、性能指标读取与总览聚合（由 ops.monitoring 门面导出）。"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from datetime import datetime
from importlib import import_module
from typing import Any

from sqlalchemy import text

from app.core.config import settings

logger = logging.getLogger("ventasync.ops.monitoring")

COMPONENT_LABELS: dict[str, str] = {
    "identity_db": "身份库",
    "business_db": "业务库",
    "redis": "Redis",
    "worker": "Worker",
    "scheduler": "调度器",
}
PERFORMANCE_DEFAULT: dict[str, Any] = {
    "request_count": 0,
    "error_count": 0,
    "error_5xx": 0,
    "rate_5xx": 0.0,
    "p95_ms": 0.0,
    "p99_ms": 0.0,
    "window_seconds": 900,
    "routes": [],
    "available": False,
}
BUSINESS_REQUEST_DEFAULT: dict[str, Any] = {
    "request_count": 0,
    "error_count": 0,
    "error_5xx": 0,
    "rate_5xx": 0.0,
    "p95_ms": 0.0,
    "p99_ms": 0.0,
    "window_seconds": 900,
    "available": False,
}


def _mon():
    from app.modules.ops import monitoring

    return monitoring


def _ping_center(center) -> None:
    center.execute(text("SELECT 1"))


def _ping_redis() -> None:
    from app.core.redis import cache_redis

    cache_redis().ping()


def _business_db_status(center) -> tuple[str, str]:
    """业务库：tenant 模式绑定单一租户；中心模式未绑定单一租户。"""
    tenant_id = int(getattr(settings, "tenant_id", 0) or 0)
    if tenant_id <= 0:
        return "not_applicable", "中心模式未绑定单一租户；业务库按租户实例独立监控"
    from app.db.session import tenant_session
    from app.modules.identity.service import load_tenant_db_route

    route = load_tenant_db_route(center, tenant_id)
    if route is None:
        return "error", f"租户 {tenant_id} 数据库连接映射不可用"
    with tenant_session(route) as db:
        db.execute(text("SELECT 1"))
    return "ok", f"租户 {tenant_id} 业务库连接正常"


def _component_heartbeat(component: str) -> dict[str, Any]:
    try:
        from app.workers.monitor import component_heartbeat_status

        return component_heartbeat_status(component)
    except Exception:  # noqa: BLE001 - 监控模块未就绪/ Redis 不可用
        return {
            "status": "unknown",
            "message": "心跳状态不可用",
            "last_heartbeat_at": None,
            "age_seconds": None,
        }


def _component(
    name: str,
    status: str,
    message: str,
    *,
    latency_ms: int | None = None,
    last_heartbeat_at: str | None = None,
) -> dict[str, Any]:
    return {
        "name": name,
        "label": COMPONENT_LABELS.get(name, name),
        "status": status,
        "message": message,
        "latency_ms": latency_ms,
        "last_heartbeat_at": last_heartbeat_at,
    }


def components_status(
    center,
    *,
    now: datetime | None = None,
    center_ping: Callable[[Any], None] | None = None,
    business_db_status: Callable[[Any], tuple[str, str]] | None = None,
    redis_ping: Callable[[], None] | None = None,
    heartbeat_status: Callable[[str], dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """分项状态：身份库 / 业务库 / Redis / Worker / scheduler。"""
    del now
    mon = _mon()
    ping_center = center_ping or mon._ping_center
    ping_redis = redis_ping or mon._ping_redis
    business = business_db_status or mon._business_db_status
    heartbeat = heartbeat_status or mon._component_heartbeat

    components: list[dict[str, Any]] = []
    started = time.monotonic()
    try:
        ping_center(center)
        components.append(
            _component(
                "identity_db",
                "ok",
                "身份库连接正常",
                latency_ms=int((time.monotonic() - started) * 1000),
            )
        )
    except Exception as exc:  # noqa: BLE001
        components.append(_component("identity_db", "error", f"身份库不可用：{str(exc)[:200]}"))

    started = time.monotonic()
    try:
        status, message = business(center)
        components.append(
            _component(
                "business_db",
                status,
                message,
                latency_ms=int((time.monotonic() - started) * 1000) if status == "ok" else None,
            )
        )
    except Exception as exc:  # noqa: BLE001
        components.append(_component("business_db", "error", f"业务库不可用：{str(exc)[:200]}"))

    started = time.monotonic()
    try:
        ping_redis()
        components.append(
            _component(
                "redis",
                "ok",
                "Redis 连接正常",
                latency_ms=int((time.monotonic() - started) * 1000),
            )
        )
    except Exception as exc:  # noqa: BLE001
        components.append(_component("redis", "error", f"Redis 不可用：{str(exc)[:200]}"))

    for name in ("worker", "scheduler"):
        try:
            info = heartbeat(name)
            status = str(info.get("status") or "unknown")
            components.append(
                _component(
                    name,
                    status,
                    str(info.get("message") or ""),
                    last_heartbeat_at=info.get("last_heartbeat_at"),
                )
            )
        except Exception as exc:  # noqa: BLE001
            components.append(_component(name, "unknown", f"心跳状态不可用：{str(exc)[:200]}"))
    return components


def overall_status(components: Sequence[dict[str, Any]]) -> str:
    by_name = {item.get("name"): item.get("status") for item in components}
    if by_name.get("identity_db") != "ok" or by_name.get("redis") != "ok":
        return "unhealthy"
    degraded = False
    for name in ("business_db", "worker", "scheduler"):
        if by_name.get(name) not in (None, "ok", "not_applicable"):
            degraded = True
    return "degraded" if degraded else "healthy"


def _module_overview(
    module_names: Sequence[str],
    function_names: Sequence[str],
    default: dict[str, Any],
) -> dict[str, Any]:
    for module_name in module_names:
        try:
            module = import_module(module_name)
        except ImportError:
            continue
        for function_name in function_names:
            function = getattr(module, function_name, None)
            if not callable(function):
                continue
            try:
                result = function()
            except TypeError:
                continue
            except Exception:  # noqa: BLE001 - 指标模块故障不影响 overview
                logger.exception("读取性能指标失败：%s.%s", module_name, function_name)
                continue
            if isinstance(result, dict):
                merged = dict(default)
                merged.update(result)
                merged["available"] = True
                return merged
    return dict(default)


def performance_overview() -> dict[str, Any]:
    return _module_overview(
        ("app.modules.ops.performance", "app.core.performance"),
        ("performance_overview", "request_performance_overview", "overview"),
        PERFORMANCE_DEFAULT,
    )


def business_requests_overview() -> dict[str, Any]:
    return _module_overview(
        ("app.modules.ops.performance", "app.core.performance"),
        ("business_requests_overview", "business_overview", "performance_overview"),
        BUSINESS_REQUEST_DEFAULT,
    )


def performance_parts() -> dict[str, Any]:
    """优先使用 task-30 的 ``performance.monitoring_overview_parts``（窗口一致）。"""
    try:
        from app.modules.ops.performance import monitoring_overview_parts

        parts = monitoring_overview_parts()
    except Exception:  # noqa: BLE001 - 性能模块未就绪/Redis 不可用不影响监控
        parts = None
    if isinstance(parts, dict):
        performance = parts.get("performance")
        business = parts.get("business_requests")
        if isinstance(performance, dict) and isinstance(business, dict):
            return {
                "performance": {**PERFORMANCE_DEFAULT, **performance, "available": True},
                "business_requests": {
                    **BUSINESS_REQUEST_DEFAULT,
                    **business,
                    "available": True,
                },
            }
    return {
        "performance": performance_overview(),
        "business_requests": business_requests_overview(),
    }


def monitoring_overview(center, *, now: datetime | None = None) -> dict[str, Any]:
    """`GET /platform/monitoring/overview` 的数据聚合。"""
    mon = _mon()
    moment = now or mon._now()
    components = mon.components_status(center, now=moment)
    parts = mon.performance_parts()
    return {
        "overall": mon.overall_status(components),
        "checked_at": mon._iso(moment),
        "components": components,
        "performance": parts["performance"],
        "public_probes": mon.public_probe_summary(center, now=moment),
        "business_requests": parts["business_requests"],
    }
