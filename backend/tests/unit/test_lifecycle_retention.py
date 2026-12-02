"""生命周期保留、冷归档与网关 TTL 裁剪回归测试。"""

from __future__ import annotations

import gzip
import json
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import utc_now
from app.modules.audit.models_tenant import AuditLog, IdempotencyRecord
from app.modules.gateway.config import GatewayConfig
from app.modules.gateway.store import GatewayStore
from app.modules.platform.models_center import PlatformAuditLog
from app.modules.tasks import retention
from app.modules.tasks.models_center import CrossDbOperation
from app.modules.tasks.models_tenant import OutboxEvent, SyncRun, WebhookEvent
from tests.unit.test_identity import _build_sqlite_sessions


def test_purge_tenant_and_center_tables_archives_and_respects_ttl(tmp_path: Path) -> None:
    cf, tf, ce, te = _build_sqlite_sessions()
    import app.modules.tasks.models_tenant  # noqa: F401
    from app.db.base import TenantBase
    from tests.unit.test_identity import _sqlite_metadata

    _sqlite_metadata(
        TenantBase.metadata,
        ("outbox_events", "webhook_events", "sync_runs"),
    ).create_all(te)

    now = utc_now()
    old_20d = now - timedelta(days=20)
    old_40d = now - timedelta(days=40)
    old_100d = now - timedelta(days=100)
    old_400d = now - timedelta(days=400)
    recent = now - timedelta(days=1)

    with Session(tf.kw["bind"] if False else None) if False else tf() as db:
        db.add_all(
            [
                IdempotencyRecord(
                    tenant_id=1,
                    idempotency_key="expired",
                    endpoint="POST /x",
                    request_hash="h1",
                    status="completed",
                    expires_at=recent,
                ),
                IdempotencyRecord(
                    tenant_id=1,
                    idempotency_key="active",
                    endpoint="POST /x",
                    request_hash="h2",
                    status="completed",
                    expires_at=now + timedelta(hours=2),
                ),
                OutboxEvent(
                    tenant_id=1,
                    event_type="order.normalize",
                    aggregate_type="order",
                    status="dispatched",
                    updated_at=old_20d,
                    created_at=old_20d,
                ),
                OutboxEvent(
                    tenant_id=1,
                    event_type="order.normalize",
                    aggregate_type="order",
                    status="pending",
                    updated_at=old_20d,
                    created_at=old_20d,
                ),
                WebhookEvent(
                    tenant_id=1,
                    channel="shopee",
                    external_event_id="ev-old",
                    status="processed",
                    received_at=old_40d,
                ),
                WebhookEvent(
                    tenant_id=1,
                    channel="shopee",
                    external_event_id="ev-pending",
                    status="received",
                    received_at=old_40d,
                ),
                SyncRun(
                    tenant_id=1,
                    job_type="order_sync",
                    status="succeeded",
                    created_at=old_100d,
                ),
                AuditLog(
                    tenant_id=1,
                    action="product.update",
                    resource_type="product",
                    summary="old audit",
                    created_at=old_400d,
                    updated_at=old_400d,
                ),
                AuditLog(
                    tenant_id=1,
                    action="product.update",
                    resource_type="product",
                    summary="fresh audit",
                    created_at=recent,
                    updated_at=recent,
                ),
            ]
        )
        db.commit()

        policy = retention.RetentionPolicy(
            batch_size=10,
            max_batches=5,
            outbox_days=14,
            webhook_days=30,
            sync_runs_days=90,
            audit_log_days=365,
            platform_audit_days=365,
            archive_dir=str(tmp_path / "archive"),
        )
        dry_counts, dry_files = retention.purge_tenant_tables(
            db, 1, now=now, policy=policy, dry_run=True
        )
        assert dry_counts == {
            "idempotency_records": 1,
            "outbox_events": 1,
            "webhook_events": 1,
            "sync_runs": 1,
            "audit_logs": 1,
        }
        assert dry_files == []

        counts, files = retention.purge_tenant_tables(db, 1, now=now, policy=policy)
        assert counts == dry_counts
        assert len(files) == 1
        with gzip.open(files[0], "rt", encoding="utf-8") as gz:
            archived_rows = [json.loads(line) for line in gz if line.strip()]
        assert len(archived_rows) == 1
        assert archived_rows[0]["summary"] == "old audit"

        assert [r.idempotency_key for r in db.execute(select(IdempotencyRecord)).scalars()] == ["active"]
        assert [r.status for r in db.execute(select(OutboxEvent)).scalars()] == ["pending"]
        assert [r.external_event_id for r in db.execute(select(WebhookEvent)).scalars()] == ["ev-pending"]
        assert list(db.execute(select(SyncRun)).scalars()) == []
        assert [r.summary for r in db.execute(select(AuditLog)).scalars()] == ["fresh audit"]

    with cf() as center:
        center.add_all(
            [
                CrossDbOperation(
                    op_type="accept_invitation",
                    tenant_id=1,
                    resource_key="done",
                    status="completed",
                    payload_json={},
                    updated_at=old_20d,
                    created_at=old_20d,
                ),
                CrossDbOperation(
                    op_type="accept_invitation",
                    tenant_id=1,
                    resource_key="still_pending",
                    status="pending",
                    payload_json={},
                    updated_at=old_20d,
                    created_at=old_20d,
                ),
                PlatformAuditLog(
                    action="tenant.create",
                    resource_type="tenant",
                    summary="old plat audit",
                    created_at=old_400d,
                    updated_at=old_400d,
                ),
                PlatformAuditLog(
                    action="tenant.create",
                    resource_type="tenant",
                    summary="new plat audit",
                    created_at=recent,
                    updated_at=recent,
                ),
            ]
        )
        center.commit()

        center_counts, center_files = retention.purge_center_tables(
            center, now=now, policy=policy
        )
        assert center_counts == {"cross_db_operations": 1, "platform_audit_logs": 1}
        assert len(center_files) == 1
        assert [r.resource_key for r in center.execute(select(CrossDbOperation)).scalars()] == [
            "still_pending"
        ]
        assert [r.summary for r in center.execute(select(PlatformAuditLog)).scalars()] == [
            "new plat audit"
        ]

    ce.dispose()
    te.dispose()


def test_gateway_purge_expired_cleans_aged_audit_and_delivered_webhooks(tmp_path: Path) -> None:
    cfg = GatewayConfig(
        db_path=str(tmp_path / "gw.db"),
        secret_key="gw-secret-key-32-bytes-for-test-only",
        admin_token="gw-admin-token-test",
        audit_retention_days=30,
        webhook_delivered_retention_days=15,
        purge_batch_size=100,
    )
    store = GatewayStore(cfg)
    store.init()
    old_audit = (utc_now() - timedelta(days=45)).isoformat() + "Z"
    old_wh = (utc_now() - timedelta(days=20)).isoformat() + "Z"
    fresh = utc_now().isoformat() + "Z"
    with store._write() as conn:
        conn.execute(
            "INSERT INTO gateway_audit_logs (instance_id, actor, action, summary, payload_json, created_at) "
            "VALUES (1, 'ops', 'old', 'old', '{}', ?), (1, 'ops', 'new', 'new', '{}', ?)",
            (old_audit, fresh),
        )
        conn.execute(
            "INSERT INTO gateway_webhook_events (channel, notification_id, status, created_at, updated_at) "
            "VALUES ('tiktok', 'n-old', 'delivered', ?, ?), "
            "('tiktok', 'n-dead', 'dead', ?, ?), "
            "('tiktok', 'n-new', 'delivered', ?, ?)",
            (old_wh, old_wh, old_wh, old_wh, fresh, fresh),
        )

    summary = store.purge_expired()
    assert summary["audit_logs"] == 1
    assert summary["webhook_events"] == 1

    with store._read() as conn:
        audits = [r["action"] for r in conn.execute("SELECT action FROM gateway_audit_logs").fetchall()]
        events = [
            r["notification_id"]
            for r in conn.execute("SELECT notification_id FROM gateway_webhook_events ORDER BY id").fetchall()
        ]
    assert audits == ["new"]
    assert events == ["n-dead", "n-new"]


def test_run_lifecycle_retention_handles_empty_tenants(monkeypatch) -> None:
    cf, _, ce, te = _build_sqlite_sessions()

    @contextmanager
    def fake_center():
        with cf() as c:
            yield c

    monkeypatch.setattr(retention, "center_session", fake_center)
    monkeypatch.setattr(retention, "active_tenant_ids", lambda: [])
    res = retention.run_lifecycle_retention(dry_run=True)
    assert res.dry_run is True
    assert res.tenants == {}
    assert res.errors == []
    ce.dispose()
    te.dispose()
