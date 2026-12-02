"""TikTok Webhook 指标采集辅助、Gateway 与 Redis 监控采集及租户库聚合。"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import select

from app.core import request_metrics as core_metrics

WEBHOOK_CHANNEL = "tiktok"
DEFAULT_WINDOW_SECONDS = 60 * 60
MIN_WINDOW_SECONDS = 60
MAX_WINDOW_SECONDS = 24 * 60 * 60
PENDING_STATUSES = ("pending", "retry_wait", "processing")
MAX_QUEUE_ROWS = 5000
MAX_EVENT_WINDOW_ROWS = 10000


def _wm():
    from app.modules.ops import webhook_metrics as wm

    return wm


def _utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is not None:
        value = value.astimezone(UTC).replace(tzinfo=None)
    return value.replace(microsecond=0).isoformat() + "Z"


def _normalize_window(value: int | None) -> int:
    try:
        parsed = int(value or DEFAULT_WINDOW_SECONDS)
    except (TypeError, ValueError):
        parsed = DEFAULT_WINDOW_SECONDS
    return max(MIN_WINDOW_SECONDS, min(parsed, MAX_WINDOW_SECONDS))


def _rate(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(max(0.0, numerator) / denominator, 4)


def _as_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            return value.astimezone(UTC).replace(tzinfo=None)
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is not None:
            return parsed.astimezone(UTC).replace(tzinfo=None)
        return parsed
    return None


def _row_value(row: Any, name: str, default: Any = None) -> Any:
    if isinstance(row, Mapping):
        return row.get(name, default)
    return getattr(row, name, default)


def _safe_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _duration_ms(start: datetime | None, end: datetime | None) -> float | None:
    if start is None or end is None or end < start:
        return None
    return (end - start).total_seconds() * 1000


def _summarize_queue(
    pending_rows: Sequence[Any],
    window_rows: Sequence[Any],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """汇总刷新队列：待刷新/最老年龄/刷新成功/端到端 P95（纯函数，便于单测）。"""
    moment = now or _utc_now()
    oldest_at: datetime | None = None
    for row in pending_rows:
        candidate = _as_datetime(_row_value(row, "updated_at")) or _as_datetime(
            _row_value(row, "created_at")
        )
        if candidate is not None and (oldest_at is None or candidate < oldest_at):
            oldest_at = candidate
    durations: list[float] = []
    completed = 0
    dead = 0
    for row in window_rows:
        status = str(_row_value(row, "status") or "").strip().lower()
        if status == "dead":
            dead += 1
            continue
        if status != "idle":
            continue
        generation = _safe_int(_row_value(row, "generation"))
        processed = _safe_int(_row_value(row, "processed_generation"))
        if processed < generation:
            continue
        completed += 1
        duration = _duration_ms(
            _as_datetime(_row_value(row, "created_at")),
            _as_datetime(_row_value(row, "updated_at")),
        )
        if duration is not None:
            durations.append(duration)
    terminal = completed + dead
    p95 = core_metrics.percentile(durations, 0.95) if durations else None
    return {
        "orders_pending": len(pending_rows),
        "oldest_pending_at": _iso(oldest_at),
        "oldest_pending_age_seconds": (
            int(max(0.0, (moment - oldest_at).total_seconds())) if oldest_at is not None else None
        ),
        "refresh_completed": completed,
        "orders_dead": dead,
        "refresh_success_rate": _rate(completed, terminal),
        "end_to_end_p95_ms": round(float(p95), 1) if p95 is not None else None,
        "end_to_end_samples": len(durations),
        "_e2e_durations_ms": durations,
    }


def _group_count_rows(rows: Iterable[tuple[Any, Any]]) -> dict[int, int]:
    result: dict[int, int] = {}
    for key, count in rows:
        store_id = _safe_int(key)
        result[store_id] = result.get(store_id, 0) + _safe_int(count)
    return result


def _group_queue_rows(rows: Iterable[Any]) -> dict[int, list[Any]]:
    grouped: dict[int, list[Any]] = defaultdict(list)
    for row in rows:
        grouped[_safe_int(_row_value(row, "store_id"))].append(row)
    return grouped


def _latest_iso(values: Iterable[Any]) -> str | None:
    latest: datetime | None = None
    for value in values:
        parsed = _as_datetime(value)
        if parsed is not None and (latest is None or parsed > latest):
            latest = parsed
    return _iso(latest)


def _gateway_metrics(window_seconds: int) -> dict[str, Any]:
    """从网关现有只读管理接口取 Webhook 统计；接口缺失/令牌缺失时降级。"""
    settings = _wm().settings
    base = str(getattr(settings, "gateway_base_url", "") or "").strip().rstrip("/")
    admin_token = str(getattr(settings, "gateway_admin_token", "") or "").strip()
    timeout = float(getattr(settings, "gateway_timeout_seconds", 5.0) or 5.0)
    payload: dict[str, Any] = {
        "available": False,
        "source": "unavailable",
        "window_seconds": int(window_seconds),
        "windowed": False,
        "reason": "",
        "unavailable_fields": [
            "signature_failed",
            "duplicate",
            "p95_ms",
        ],
        "unavailable_reason": (
            "网关 admin webhook-stats 未提供验签失败、重复事件与投递 P95；"
            "这些计数只存在于网关 SQLite，中心无读取权限"
        ),
        "instances": None,
        "received_total": None,
        "signature_failed": None,
        "duplicate": None,
        "pending": None,
        "oldest_pending_age_seconds": None,
        "delivered": None,
        "dead": None,
        "unroutable": None,
        "unroutable_recent": None,
        "retry": None,
        "leased": None,
        "due": None,
        "failure_classes": None,
        "success_rate": None,
        "p95_ms": None,
        "last_delivery_latency_ms": None,
        "last_delivery_at": None,
        "last_status_code": None,
        "checked_at": _iso(_utc_now()),
    }
    if not base:
        payload["reason"] = "未配置 GATEWAY_BASE_URL，无法访问网关指标"
        payload["source"] = "unconfigured"
        return payload
    try:
        response = httpx.get(f"{base}/api/v1/gateway/health", timeout=timeout)
        response.raise_for_status()
        health = response.json() if response.content else {}
        if isinstance(health, dict):
            payload["instances"] = health.get("instances")
            payload["available"] = True
    except Exception as exc:  # noqa: BLE001 - 网关不可达时页面仍展示租户指标
        payload["reason"] = f"网关健康检查失败：{str(exc)[:160]}"
    if not admin_token:
        payload["reason"] = (payload["reason"] + "；" if payload["reason"] else "") + (
            "未配置 GATEWAY_ADMIN_TOKEN，无法读取 webhook-stats"
        )
        return payload
    try:
        response = httpx.get(
            f"{base}/api/v1/gateway/admin/webhook-stats",
            headers={"X-Gateway-Token": admin_token},
            timeout=timeout,
        )
        response.raise_for_status()
        body = response.json() if response.content else {}
    except Exception as exc:  # noqa: BLE001
        payload["reason"] = (payload["reason"] + "；" if payload["reason"] else "") + (
            f"网关 webhook-stats 不可用：{str(exc)[:160]}"
        )
        return payload
    stats = body.get("webhook") if isinstance(body, dict) else None
    if not isinstance(stats, dict):
        payload["reason"] = (payload["reason"] + "；" if payload["reason"] else "") + (
            "网关 webhook-stats 响应缺少 webhook 字段"
        )
        return payload
    payload["available"] = True
    payload["source"] = "gateway_admin_webhook_stats"
    payload["received_total"] = _safe_int(
        stats.get("received_total", stats.get("received", stats.get("total")))
    )
    payload["signature_failed"] = (
        _safe_int(stats.get("signature_failed"))
        if stats.get("signature_failed") is not None
        else None
    )
    payload["duplicate"] = (
        _safe_int(stats.get("duplicate"))
        if stats.get("duplicate") is not None
        else None
    )
    payload["pending"] = _safe_int(stats.get("pending"))
    oldest_age = stats.get("oldest_pending_age_seconds", stats.get("oldest_pending"))
    payload["oldest_pending_age_seconds"] = (
        _safe_int(oldest_age) if oldest_age is not None else None
    )
    payload["delivered"] = _safe_int(stats.get("delivered"))
    payload["dead"] = _safe_int(stats.get("dead"))
    payload["unroutable"] = _safe_int(stats.get("unroutable"))
    payload["retry"] = _safe_int(stats.get("retry"))
    payload["leased"] = _safe_int(stats.get("leased"))
    payload["due"] = _safe_int(stats.get("due"))
    failure_classes = stats.get("failure_classes")
    payload["failure_classes"] = (
        {str(key): _safe_int(value) for key, value in failure_classes.items()}
        if isinstance(failure_classes, Mapping)
        else None
    )
    payload["oldest_pending_at"] = stats.get("oldest_pending_at")
    last_latency = stats.get(
        "last_delivery_latency_ms", stats.get("last_latency_ms", stats.get("latency_ms"))
    )
    payload["last_delivery_latency_ms"] = (
        _safe_int(last_latency) if last_latency is not None else None
    )
    payload["last_delivery_at"] = stats.get("last_delivery_at")
    payload["last_status_code"] = (
        _safe_int(stats.get("last_status_code"))
        if stats.get("last_status_code") is not None
        else None
    )
    payload["p95_ms"] = (
        _safe_int(stats.get("p95_ms")) if stats.get("p95_ms") is not None else None
    )
    terminal = payload["delivered"] + payload["dead"]
    payload["success_rate"] = (
        round(float(stats["success_rate"]), 4)
        if stats.get("success_rate") is not None
        else _rate(payload["delivered"], terminal)
    )
    payload["unavailable_fields"] = [
        field
        for field in ("signature_failed", "duplicate", "p95_ms")
        if payload.get(field) is None
    ]
    try:
        audit_response = httpx.get(
            f"{base}/api/v1/gateway/admin/audit-logs",
            params={"limit": 500},
            headers={"X-Gateway-Token": admin_token},
            timeout=timeout,
        )
        audit_response.raise_for_status()
        audit_body = audit_response.json() if audit_response.content else {}
        audit_items = audit_body.get("items") if isinstance(audit_body, dict) else None
        if isinstance(audit_items, list):
            since = _utc_now() - timedelta(seconds=int(window_seconds))
            recent = 0
            for item in audit_items:
                if not isinstance(item, dict) or item.get("action") != "webhook.unroutable":
                    continue
                created_at = _as_datetime(item.get("created_at"))
                if created_at is not None and created_at >= since:
                    recent += 1
            payload["unroutable_recent"] = recent
            payload["unroutable_recent_source"] = "gateway_audit_logs"
    except Exception:  # noqa: BLE001 - 累计 unroutable 仍可展示，窗口值缺失
        payload["unroutable_recent"] = None
    return payload


def _redis_memory(url: str, label: str) -> dict[str, Any]:
    result: dict[str, Any] = {
        "available": False,
        "label": label,
        "used_memory_bytes": None,
        "used_memory_human": None,
        "maxmemory_bytes": None,
        "maxmemory_human": None,
        "connected_clients": None,
        "error": "",
    }
    try:
        import redis

        client = redis.Redis.from_url(
            url,
            socket_connect_timeout=1.5,
            socket_timeout=1.5,
            decode_responses=True,
        )
        info = client.info("memory")
        result.update(
            {
                "available": True,
                "used_memory_bytes": _safe_int(info.get("used_memory")),
                "used_memory_human": str(info.get("used_memory_human") or ""),
                "maxmemory_bytes": _safe_int(info.get("maxmemory")),
                "maxmemory_human": str(info.get("maxmemory_human") or ""),
            }
        )
    except Exception as exc:  # noqa: BLE001 - Redis 不可用不能阻塞监控页
        result["error"] = str(exc)[:200]
    return result


def _redis_metrics() -> dict[str, Any]:
    settings = _wm().settings
    cache = _redis_memory(str(getattr(settings, "cache_redis_url", "") or ""), "cache")
    queue = _redis_memory(str(getattr(settings, "queue_redis_url", "") or ""), "queue")
    return {
        "available": bool(cache.get("available") or queue.get("available")),
        "cache": cache,
        "queue": queue,
        "publish_failed": 0,
        "rate_limited": None,
        "rate_limited_reason": "现有请求指标只按 1xx/2xx/3xx/4xx/5xx 聚合，未单独统计 429",
    }


def _collect_tenant_metrics(
    center,
    *,
    tenant_id: int,
    tenant_name: str,
    instance_id: int,
    instance_name: str,
    instance_status: str,
    since: datetime,
    now: datetime,
    store_id: int | None = None,
) -> dict[str, Any]:
    from app.db.session import tenant_session
    from app.modules.channels import repository as channels_repo
    from app.modules.identity.service import load_tenant_db_route
    from app.modules.sales import repository as sales_repo
    from app.modules.tasks import repository as tasks_repo

    route = load_tenant_db_route(center, tenant_id)
    if route is None:
        raise RuntimeError("租户数据库路由不可用")

    with tenant_session(route) as db:
        task_stats = tasks_repo.collect_webhook_and_outbox_stats(
            db,
            tenant_id,
            channel=WEBHOOK_CHANNEL,
            since=since,
            store_id=store_id,
        )
        channel_stats = channels_repo.collect_tiktok_webhook_channel_stats(
            db,
            tenant_id,
            channel=WEBHOOK_CHANNEL,
            since=since,
            pending_statuses=PENDING_STATUSES,
            limit_pending=MAX_QUEUE_ROWS,
            limit_window=MAX_EVENT_WINDOW_ROWS,
            store_id=store_id,
        )
        order_stats = sales_repo.collect_channel_order_stats(
            db,
            tenant_id,
            channel=WEBHOOK_CHANNEL,
            since=since,
            store_id=store_id,
        )

    received_rows = task_stats["received_rows"]
    pending_event_rows = task_stats["pending_event_rows"]
    failed_event_rows = task_stats["failed_event_rows"]
    event_latest_rows = task_stats["event_latest_rows"]
    latest_event_at = task_stats["latest_event_at"]
    outbox_failed = _safe_int(task_stats["outbox_failed"])
    pending_queue = channel_stats["pending_queue"]
    window_queue = channel_stats["window_queue"]
    store_rows = channel_stats["store_rows"]
    order_rows = order_stats["order_rows"]
    checkpoint_rows = order_stats["checkpoint_rows"]

    received_by_store = _group_count_rows(received_rows)
    pending_events_by_store = _group_count_rows(pending_event_rows)
    failed_events_by_store = _group_count_rows(failed_event_rows)
    orders_by_store = _group_count_rows(order_rows)
    latest_event_by_store = {
        _safe_int(key): _iso(_as_datetime(value)) for key, value in event_latest_rows
    }
    pending_queue_by_store = _group_queue_rows(pending_queue)
    window_queue_by_store = _group_queue_rows(window_queue)
    store_meta = {
        _safe_int(row[0]): {
            "store_name": str(row[1] or ""),
            "external_store_id": str(row[2] or ""),
        }
        for row in store_rows
    }
    checkpoints = {
        _safe_int(row[0]): _iso(_as_datetime(row[1])) for row in checkpoint_rows if row[1]
    }
    store_ids = set(store_meta)
    store_ids.update(received_by_store)
    store_ids.update(pending_queue_by_store)
    store_ids.update(window_queue_by_store)
    store_ids.update(orders_by_store)
    store_ids.update(checkpoints)
    store_ids.discard(0)
    if store_id is not None:
        store_ids = {int(store_id)}

    store_payloads: list[dict[str, Any]] = []
    for current_store_id in sorted(store_ids):
        summary = _summarize_queue(
            pending_queue_by_store.get(current_store_id, []),
            window_queue_by_store.get(current_store_id, []),
            now=now,
        )
        meta = store_meta.get(current_store_id, {})
        store_payloads.append(
            {
                "store_id": str(current_store_id),
                "store_name": meta.get("store_name", ""),
                "external_store_id": meta.get("external_store_id", ""),
                "events_received": received_by_store.get(current_store_id, 0),
                "events_pending": pending_events_by_store.get(current_store_id, 0),
                "events_failed": failed_events_by_store.get(current_store_id, 0),
                "orders_pending": summary["orders_pending"],
                "oldest_pending_age_seconds": summary["oldest_pending_age_seconds"],
                "orders_written": orders_by_store.get(current_store_id, 0),
                "refresh_completed": summary["refresh_completed"],
                "orders_dead": summary["orders_dead"],
                "refresh_success_rate": summary["refresh_success_rate"],
                "end_to_end_p95_ms": summary["end_to_end_p95_ms"],
                "end_to_end_samples": summary["end_to_end_samples"],
                "backfill_watermark": checkpoints.get(current_store_id),
                "last_event_at": latest_event_by_store.get(current_store_id),
                "_e2e_durations_ms": summary["_e2e_durations_ms"],
            }
        )

    tenant_summary = _summarize_queue(pending_queue, window_queue, now=now)
    return {
        "tenant_id": str(tenant_id),
        "tenant_name": tenant_name,
        "instance_id": str(instance_id),
        "instance_name": instance_name,
        "instance_status": instance_status,
        "events_received": sum(received_by_store.values()),
        "events_pending": sum(pending_events_by_store.values()),
        "events_failed": sum(failed_events_by_store.values()),
        "orders_pending": tenant_summary["orders_pending"],
        "oldest_pending_age_seconds": tenant_summary["oldest_pending_age_seconds"],
        "orders_written": sum(orders_by_store.values()),
        "refresh_completed": tenant_summary["refresh_completed"],
        "orders_dead": tenant_summary["orders_dead"],
        "refresh_success_rate": tenant_summary["refresh_success_rate"],
        "end_to_end_p95_ms": tenant_summary["end_to_end_p95_ms"],
        "end_to_end_samples": tenant_summary["end_to_end_samples"],
        "backfill_watermark": _iso(
            max(
                (
                    _as_datetime(value)
                    for value in checkpoints.values()
                    if _as_datetime(value) is not None
                ),
                default=None,
            )
        ),
        "last_event_at": _iso(_as_datetime(latest_event_at)),
        "outbox_failed": outbox_failed,
        "stores": store_payloads,
        "_e2e_durations_ms": tenant_summary["_e2e_durations_ms"],
    }


def _instance_rows(center, tenant_id: int | None = None) -> list[tuple[Any, str]]:
    from app.modules.identity.models_center import Tenant
    from app.modules.ops.models_center import TenantInstance

    stmt = select(TenantInstance, Tenant.name).join(
        Tenant, Tenant.id == TenantInstance.tenant_id, isouter=True
    )
    if tenant_id is not None:
        stmt = stmt.where(TenantInstance.tenant_id == int(tenant_id))
    rows = center.execute(stmt.order_by(TenantInstance.id.asc())).all()
    return [(row[0], str(row[1] or "")) for row in rows]


def _empty_totals() -> dict[str, Any]:
    return {
        "events_received": 0,
        "events_pending": 0,
        "events_failed": 0,
        "orders_pending": 0,
        "orders_written": 0,
        "refresh_completed": 0,
        "orders_dead": 0,
        "outbox_failed": 0,
        "oldest_pending_age_seconds": None,
        "refresh_success_rate": None,
        "end_to_end_p95_ms": None,
        "end_to_end_samples": 0,
        "backfill_watermark": None,
    }
