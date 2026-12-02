"""task-42：TikTok Webhook 指标与告警条件测试（纯函数，不连 MySQL/Redis/网关）。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from app.modules.ops import webhook_metrics


def _utc_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _queue_row(**overrides):
    base = {
        "store_id": 1,
        "created_at": _utc_naive() - timedelta(minutes=4),
        "updated_at": _utc_naive() - timedelta(minutes=1),
        "status": "idle",
        "generation": 1,
        "processed_generation": 1,
        "attempts": 1,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def test_summarize_queue_pending_written_dead_and_p95():
    now = _utc_naive()
    pending = [
        _queue_row(
            status="pending",
            created_at=now - timedelta(minutes=5),
            updated_at=now - timedelta(minutes=3),
        ),
        _queue_row(
            status="retry_wait",
            created_at=now - timedelta(minutes=2),
            updated_at=now - timedelta(seconds=130),
        ),
    ]
    window = [
        _queue_row(
            created_at=now - timedelta(minutes=2),
            updated_at=now - timedelta(seconds=20),
        ),
        _queue_row(
            created_at=now - timedelta(minutes=3),
            updated_at=now - timedelta(seconds=60),
        ),
        _queue_row(status="dead", created_at=now - timedelta(minutes=1)),
        # 旧 generation 未处理完，不能算刷新完成
        _queue_row(
            generation=2,
            processed_generation=1,
            created_at=now - timedelta(minutes=1),
            updated_at=now,
        ),
    ]
    summary = webhook_metrics._summarize_queue(pending, window, now=now)

    assert summary["orders_pending"] == 2
    assert summary["oldest_pending_age_seconds"] == 180
    assert summary["refresh_completed"] == 2
    assert summary["orders_dead"] == 1
    assert summary["refresh_success_rate"] == round(2 / 3, 4)
    assert summary["end_to_end_samples"] == 2
    assert summary["end_to_end_p95_ms"] is not None
    assert summary["end_to_end_p95_ms"] > 0


def test_summarize_queue_without_samples_is_null_safe():
    summary = webhook_metrics._summarize_queue([], [], now=_utc_naive())
    assert summary["orders_pending"] == 0
    assert summary["oldest_pending_age_seconds"] is None
    assert summary["refresh_success_rate"] is None
    assert summary["end_to_end_p95_ms"] is None


def _payload(**overrides):
    payload = {
        "gateway": {"available": True, "unroutable": 0},
        "redis": {"available": True, "publish_failed": 0},
        "tenants": [
            {
                "tenant_id": "1",
                "instance_id": "1",
                "events_received": 3,
                "orders_pending": 0,
                "oldest_pending_age_seconds": 0,
                "orders_dead": 0,
                "outbox_failed": 0,
                "end_to_end_p95_ms": 500,
                "end_to_end_samples": 10,
            }
        ],
    }
    payload.update(overrides)
    return payload


def test_evaluate_alert_conditions_healthy_payload():
    assert webhook_metrics.evaluate_alert_conditions(_payload()) == []


def test_evaluate_alert_conditions_p95_pending_dead_and_redis():
    payload = _payload(
        gateway={"available": True, "unroutable": 2, "unroutable_recent": 2, "unavailable_fields": []},
        redis={"available": False, "publish_failed": 3},
        tenants=[
            {
                "tenant_id": "1",
                "instance_id": "1",
                "events_received": 4,
                "orders_pending": 2,
                "oldest_pending_age_seconds": 300,
                "orders_dead": 1,
                "outbox_failed": 2,
                "end_to_end_p95_ms": 125000,
                "end_to_end_samples": 6,
            }
        ],
    )
    conditions = webhook_metrics.evaluate_alert_conditions(payload)
    types = {item["alert_type"] for item in conditions}
    assert webhook_metrics.ALERT_WEBHOOK_E2E_P95 in types
    assert webhook_metrics.ALERT_WEBHOOK_PENDING_STALE in types
    assert webhook_metrics.ALERT_WEBHOOK_DEAD in types
    assert webhook_metrics.ALERT_WEBHOOK_UNROUTABLE in types
    assert webhook_metrics.ALERT_WEBHOOK_REDIS in types


def test_low_sample_p95_does_not_alert():
    payload = _payload(
        tenants=[
            {
                "tenant_id": "1",
                "instance_id": "1",
                "events_received": 100,
                "orders_pending": 0,
                "oldest_pending_age_seconds": 0,
                "orders_dead": 0,
                "outbox_failed": 0,
                "end_to_end_p95_ms": 125000,
                "end_to_end_samples": 2,
            }
        ]
    )
    assert webhook_metrics.evaluate_alert_conditions(payload) == []


def test_high_traffic_pending_stale_not_alerted():
    payload = _payload(
        tenants=[
            {
                "tenant_id": "1",
                "instance_id": "1",
                "events_received": 100,
                "orders_pending": 2,
                "oldest_pending_age_seconds": 300,
                "orders_dead": 0,
                "outbox_failed": 0,
                "end_to_end_p95_ms": 100,
                "end_to_end_samples": 10,
            }
        ]
    )
    assert webhook_metrics.evaluate_alert_conditions(payload) == []


def test_normalize_window_bounds():
    assert webhook_metrics._normalize_window(1) == webhook_metrics.MIN_WINDOW_SECONDS
    assert webhook_metrics._normalize_window(86_400 * 2) == webhook_metrics.MAX_WINDOW_SECONDS
    assert webhook_metrics._normalize_window("bad") == webhook_metrics.DEFAULT_WINDOW_SECONDS


def test_gateway_metrics_unconfigured(monkeypatch):
    monkeypatch.setattr(webhook_metrics.settings, "gateway_base_url", "", raising=False)
    payload = webhook_metrics._gateway_metrics(300)
    assert payload["available"] is False
    assert payload["source"] == "unconfigured"
    assert "signature_failed" in payload["unavailable_fields"]
    assert payload["received_total"] is None


def test_webhook_metrics_empty_center(monkeypatch):
    monkeypatch.setattr(webhook_metrics, "_instance_rows", lambda center, tenant_id=None: [])
    monkeypatch.setattr(
        webhook_metrics,
        "_gateway_metrics",
        lambda window_seconds: {"available": False, "unavailable_fields": []},
    )
    monkeypatch.setattr(
        webhook_metrics,
        "_redis_metrics",
        lambda: {
            "available": False,
            "publish_failed": 0,
            "rate_limited": None,
            "rate_limited_reason": "tests",
        },
    )
    payload = webhook_metrics.webhook_metrics(SimpleNamespace(), window_seconds=300)
    assert payload["window_seconds"] == 300
    assert payload["tenants"] == []
    assert payload["totals"]["events_received"] == 0
    assert payload["totals"]["end_to_end_p95_ms"] is None
    assert payload["notes"]


class _FakeCenterResult:
    def __init__(self, nodes):
        self._nodes = nodes

    def scalars(self):
        return self

    def all(self):
        return self._nodes


class _FakeCenterSession:
    def __init__(self, nodes):
        self._nodes = nodes

    def execute(self, _stmt):
        return _FakeCenterResult(self._nodes)


def _independent_instance(tenant_id: int = 3, instance_id: int = 1):
    return SimpleNamespace(
        id=instance_id,
        tenant_id=tenant_id,
        name="康康独立实例",
        status="active",
        deployment_mode="independent",
        migration_status="migrated",
    )


def _patch_common_webhook_deps(monkeypatch, instances):
    monkeypatch.setattr(
        webhook_metrics, "_instance_rows", lambda center, tenant_id=None: instances
    )
    monkeypatch.setattr(
        webhook_metrics,
        "_gateway_metrics",
        lambda window_seconds: {"available": True, "unroutable": 0, "unroutable_recent": 0, "dead": 0},
    )
    monkeypatch.setattr(
        webhook_metrics,
        "_redis_metrics",
        lambda: {"available": True, "publish_failed": 0},
    )


def test_independent_instance_with_agent_report_never_queries_center_tenant_db(monkeypatch):
    from app.modules.identity import service as identity_service
    from app.modules.ops import webhook_collectors

    def _forbidden(*_args, **_kwargs):
        raise AssertionError("independent instance must never query center tenant db")

    monkeypatch.setattr(identity_service, "load_tenant_db_route", _forbidden)
    monkeypatch.setattr(webhook_collectors, "_collect_tenant_metrics", _forbidden)

    now = webhook_collectors._utc_now()
    collected_at = webhook_collectors._iso(now - timedelta(seconds=30))
    node = SimpleNamespace(
        id=2,
        instance_id=1,
        status="online",
        enrolled_at=now - timedelta(days=1),
        metadata_json={
            "webhook_metrics": {
                "tenant_id": "3",
                "collected_at": collected_at,
                "reported_at": collected_at,
                "windows": {
                    "86400": {
                        "events_received": 12,
                        "events_pending": 0,
                        "events_failed": 0,
                        "orders_pending": 1,
                        "oldest_pending_age_seconds": 15,
                        "orders_written": 11,
                        "refresh_completed": 10,
                        "orders_dead": 0,
                        "refresh_success_rate": 1.0,
                        "end_to_end_p95_ms": 420.0,
                        "end_to_end_samples": 10,
                        "backfill_watermark": collected_at,
                        "last_event_at": collected_at,
                        "outbox_failed": 0,
                        "stores": [
                            {
                                "store_id": "1",
                                "store_name": "TKJS250UK",
                                "external_store_id": "7494336649228617670",
                                "events_received": 12,
                                "events_pending": 0,
                                "events_failed": 0,
                                "orders_pending": 1,
                                "oldest_pending_age_seconds": 15,
                                "orders_written": 11,
                                "refresh_completed": 10,
                                "orders_dead": 0,
                                "refresh_success_rate": 1.0,
                                "end_to_end_p95_ms": 420.0,
                                "end_to_end_samples": 10,
                                "backfill_watermark": collected_at,
                                "last_event_at": collected_at,
                            }
                        ],
                    }
                },
            }
        },
    )
    _patch_common_webhook_deps(monkeypatch, [(_independent_instance(), "康康")])

    payload = webhook_metrics.webhook_metrics(_FakeCenterSession([node]), window_seconds=86400)
    assert len(payload["tenants"]) == 1
    tenant = payload["tenants"][0]
    assert tenant["deployment_mode"] == "independent"
    assert tenant["data_source"] == "agent_report"
    assert tenant["stale"] is False
    assert [s["store_name"] for s in tenant["stores"]] == ["TKJS250UK"]
    assert payload["totals"]["events_received"] == 12
    assert payload["totals"]["end_to_end_samples"] == 10
    assert payload["totals"]["end_to_end_p95_ms"] == 420.0
    assert webhook_metrics.evaluate_alert_conditions(payload) == []

    filtered = webhook_metrics.webhook_metrics(
        _FakeCenterSession([node]), window_seconds=86400, store_id=1
    )
    assert [s["store_name"] for s in filtered["tenants"][0]["stores"]] == ["TKJS250UK"]
    missing_store = webhook_metrics.webhook_metrics(
        _FakeCenterSession([node]), window_seconds=86400, store_id=999
    )
    assert missing_store["tenants"][0]["stores"] == []
    assert missing_store["tenants"][0]["events_received"] == 0


def test_independent_instance_unreported_and_stale_skip_false_alerts(monkeypatch):
    from app.modules.ops import webhook_collectors

    _patch_common_webhook_deps(monkeypatch, [(_independent_instance(), "康康")])
    unreported = webhook_metrics.webhook_metrics(_FakeCenterSession([]), window_seconds=3600)
    t0 = unreported["tenants"][0]
    assert t0["data_source"] == "independent_unreported"
    assert t0["stores"] == []
    assert t0["events_received"] is None
    assert webhook_metrics.evaluate_alert_conditions(unreported) == []

    now = webhook_collectors._utc_now()
    stale_at = webhook_collectors._iso(now - timedelta(minutes=25))
    stale_node = SimpleNamespace(
        id=2,
        instance_id=1,
        status="online",
        enrolled_at=now - timedelta(days=1),
        metadata_json={
            "webhook_metrics": {
                "tenant_id": "3",
                "collected_at": stale_at,
                "reported_at": stale_at,
                "windows": {
                    "3600": {
                        "events_received": 1,
                        "events_pending": 0,
                        "events_failed": 0,
                        "orders_pending": 2,
                        "oldest_pending_age_seconds": 999,
                        "orders_written": 0,
                        "refresh_completed": 0,
                        "orders_dead": 3,
                        "refresh_success_rate": 0.0,
                        "end_to_end_p95_ms": 200000.0,
                        "end_to_end_samples": 10,
                        "outbox_failed": 1,
                        "stores": [],
                    }
                },
            }
        },
    )
    stale_payload = webhook_metrics.webhook_metrics(
        _FakeCenterSession([stale_node]), window_seconds=3600
    )
    t1 = stale_payload["tenants"][0]
    assert t1["data_source"] == "agent_stale"
    assert t1["stale"] is True
    assert "未更新" in t1["status_notice"]
    assert webhook_metrics.evaluate_alert_conditions(stale_payload) == []
