"""大数据表生命周期保留与冷归档清理（严格零外键、按批限额删除）。

支持两条边界：
1. 租户库：``idempotency_records``、终态 ``outbox_events`` / ``webhook_events`` / ``sync_runs``、超期 ``audit_logs``；
2. 中心库：终态 ``cross_db_operations``、超期 ``platform_audit_logs``。

安全与性能约定：
* 每批最多删除 ``batch_size``（上限 1000）条，单表每次最多执行 ``max_batches`` 批，避免长事务与锁表；
* 若配置了 ``archive_dir``，超期审计日志在删除前先落盘为 ``.jsonl.gz`` 冷归档（失败绝不删库）；
* 严格遵守 DAG 层级（L5 ``tasks`` 不反向导入 ``platform`` / ``ops`` / ``channels``）。
"""

from __future__ import annotations

import gzip
import json
import logging
import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Column,
    DateTime,
    MetaData,
    String,
    Table,
    delete,
    func,
    select,
)
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.base import utcnow
from app.db.session import center_session, tenant_session
from app.modules.audit.models_tenant import AuditLog, IdempotencyRecord
from app.modules.tasks.models_center import CrossDbOperation
from app.modules.tasks.models_tenant import OutboxEvent, SyncRun, WebhookEvent
from app.modules.tasks.tenancy import active_tenant_ids, load_tenant_route

logger = logging.getLogger("ventasync.tasks.retention")

MAX_BATCH_LIMIT = 1000

_CORE_META = MetaData()
_PLATFORM_AUDIT_LOGS = Table(
    "platform_audit_logs",
    _CORE_META,
    Column("id", BigInteger, primary_key=True),
    Column("actor_user_id", BigInteger),
    Column("action", String(128)),
    Column("resource_type", String(64)),
    Column("resource_id", BigInteger),
    Column("tenant_id", BigInteger),
    Column("summary", String(255)),
    Column("payload", JSON),
    Column("ip", String(64)),
    Column("request_id", String(64)),
    Column("created_at", DateTime),
    Column("updated_at", DateTime),
)


@dataclass(frozen=True, slots=True)
class RetentionPolicy:
    batch_size: int = 1000
    max_batches: int = 10
    outbox_days: int = 14
    webhook_days: int = 30
    sync_runs_days: int = 90
    audit_log_days: int = 365
    platform_audit_days: int = 365
    archive_dir: str = ""

    @classmethod
    def from_settings(cls) -> RetentionPolicy:
        return cls(
            batch_size=max(1, min(int(settings.retention_batch_size), MAX_BATCH_LIMIT)),
            max_batches=max(1, int(settings.retention_max_batches_per_run)),
            outbox_days=max(1, int(settings.retention_outbox_days)),
            webhook_days=max(1, int(settings.retention_webhook_days)),
            sync_runs_days=max(1, int(settings.retention_sync_runs_days)),
            audit_log_days=int(settings.retention_audit_log_days),
            platform_audit_days=int(settings.retention_platform_audit_days),
            archive_dir=(settings.retention_archive_dir or "").strip(),
        )


@dataclass
class RetentionResult:
    dry_run: bool = False
    center: dict[str, int] = field(default_factory=dict)
    tenants: dict[int, dict[str, int]] = field(default_factory=dict)
    archived_files: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "dry_run": self.dry_run,
            "center": dict(self.center),
            "tenants": {str(k): v for k, v in self.tenants.items()},
            "archived_files": list(self.archived_files),
            "errors": list(self.errors),
        }


def _iso_or_none(value: Any) -> str | None:
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value) if value is not None else None


def _write_archive_jsonl_gz(
    archive_dir: str, *, table_name: str, tenant_id: int | None, now: datetime, rows: list[dict[str, Any]]
) -> str:
    if not rows:
        return ""
    month_dir = Path(archive_dir) / now.strftime("%Y-%m")
    month_dir.mkdir(parents=True, exist_ok=True)
    scope = f"t{tenant_id}" if tenant_id is not None else "center"
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    first_id = rows[0].get("id", 0)
    last_id = rows[-1].get("id", 0)
    target = month_dir / f"{table_name}_{scope}_{stamp}_{first_id}_{last_id}.jsonl.gz"
    fd, tmp_path = tempfile.mkstemp(dir=str(month_dir), prefix=f".{table_name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as raw_fh:
            with gzip.GzipFile(fileobj=raw_fh, mode="wb") as gz:
                for item in rows:
                    line = json.dumps(item, ensure_ascii=False, default=str) + "\n"
                    gz.write(line.encode("utf-8"))
        os.replace(tmp_path, target)
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
    return str(target)


def _batch_purge_model(
    db: Session,
    model: Any,
    where_clauses: tuple[Any, ...],
    *,
    batch_size: int,
    max_batches: int,
    dry_run: bool,
    extra_filter: Any = None,
) -> int:
    if dry_run:
        stmt = select(func.count()).select_from(model).where(*where_clauses)
        if extra_filter is not None:
            stmt = stmt.where(extra_filter)
        return int(db.execute(stmt).scalar_one() or 0)

    total_deleted = 0
    capped_batch = max(1, min(int(batch_size), MAX_BATCH_LIMIT))
    for _ in range(max(1, int(max_batches))):
        id_stmt = select(model.id).where(*where_clauses).order_by(model.id.asc()).limit(capped_batch)
        ids = list(db.execute(id_stmt).scalars().all())
        if not ids:
            break
        del_stmt = delete(model).where(model.id.in_(ids))
        if extra_filter is not None:
            del_stmt = del_stmt.where(extra_filter)
        res = db.execute(del_stmt)
        db.commit()
        deleted = int(res.rowcount or len(ids))
        total_deleted += deleted
        if len(ids) < capped_batch:
            break
    return total_deleted


def _serialize_tenant_audit(row: AuditLog) -> dict[str, Any]:
    return {
        "id": int(row.id),
        "tenant_id": int(row.tenant_id),
        "actor_id": int(row.actor_id) if row.actor_id is not None else None,
        "action": row.action,
        "resource_type": row.resource_type,
        "resource_id": int(row.resource_id) if row.resource_id is not None else None,
        "summary": row.summary,
        "payload": row.payload,
        "ip": row.ip,
        "request_id": row.request_id,
        "created_at": _iso_or_none(row.created_at),
    }


def purge_tenant_tables(
    db: Session,
    tenant_id: int,
    *,
    now: datetime | None = None,
    policy: RetentionPolicy | None = None,
    dry_run: bool = False,
) -> tuple[dict[str, int], list[str]]:
    """清理单租户大表历史终态与过期记录。"""
    ts = now or utcnow()
    cfg = policy or RetentionPolicy.from_settings()
    batch = max(1, min(int(cfg.batch_size), MAX_BATCH_LIMIT))
    batches = max(1, int(cfg.max_batches))
    archived: list[str] = []

    idem_deleted = _batch_purge_model(
        db,
        IdempotencyRecord,
        (
            IdempotencyRecord.tenant_id == int(tenant_id),
            IdempotencyRecord.expires_at.is_not(None),
            IdempotencyRecord.expires_at < ts,
        ),
        batch_size=batch,
        max_batches=batches,
        dry_run=dry_run,
    )

    outbox_cutoff = ts - timedelta(days=max(1, cfg.outbox_days))
    outbox_deleted = _batch_purge_model(
        db,
        OutboxEvent,
        (
            OutboxEvent.tenant_id == int(tenant_id),
            OutboxEvent.status.in_(("dispatched", "failed")),
            OutboxEvent.updated_at < outbox_cutoff,
        ),
        batch_size=batch,
        max_batches=batches,
        dry_run=dry_run,
    )

    webhook_cutoff = ts - timedelta(days=max(1, cfg.webhook_days))
    webhook_deleted = _batch_purge_model(
        db,
        WebhookEvent,
        (
            WebhookEvent.tenant_id == int(tenant_id),
            WebhookEvent.status.in_(("processed", "ignored")),
            WebhookEvent.received_at < webhook_cutoff,
        ),
        batch_size=batch,
        max_batches=batches,
        dry_run=dry_run,
    )

    sync_cutoff = ts - timedelta(days=max(1, cfg.sync_runs_days))
    sync_deleted = _batch_purge_model(
        db,
        SyncRun,
        (
            SyncRun.tenant_id == int(tenant_id),
            SyncRun.status.in_(("succeeded", "failed", "partial")),
            SyncRun.created_at < sync_cutoff,
        ),
        batch_size=batch,
        max_batches=batches,
        dry_run=dry_run,
    )

    audit_deleted = 0
    if cfg.audit_log_days > 0:
        audit_cutoff = ts - timedelta(days=cfg.audit_log_days)
        if dry_run:
            audit_deleted = int(
                db.execute(
                    select(func.count())
                    .select_from(AuditLog)
                    .where(AuditLog.tenant_id == int(tenant_id), AuditLog.created_at < audit_cutoff)
                ).scalar_one()
                or 0
            )
        else:
            for _ in range(batches):
                rows = list(
                    db.execute(
                        select(AuditLog)
                        .where(AuditLog.tenant_id == int(tenant_id), AuditLog.created_at < audit_cutoff)
                        .order_by(AuditLog.id.asc())
                        .limit(batch)
                    ).scalars()
                )
                if not rows:
                    break
                if cfg.archive_dir:
                    path = _write_archive_jsonl_gz(
                        cfg.archive_dir,
                        table_name="audit_logs",
                        tenant_id=int(tenant_id),
                        now=ts,
                        rows=[_serialize_tenant_audit(r) for r in rows],
                    )
                    if path:
                        archived.append(path)
                ids = [int(r.id) for r in rows]
                res = db.execute(
                    delete(AuditLog).where(AuditLog.tenant_id == int(tenant_id), AuditLog.id.in_(ids))
                )
                db.commit()
                audit_deleted += int(res.rowcount or len(ids))
                if len(rows) < batch:
                    break

    counts = {
        "idempotency_records": idem_deleted,
        "outbox_events": outbox_deleted,
        "webhook_events": webhook_deleted,
        "sync_runs": sync_deleted,
        "audit_logs": audit_deleted,
    }
    return counts, archived


def purge_center_tables(
    center: Session,
    *,
    now: datetime | None = None,
    policy: RetentionPolicy | None = None,
    dry_run: bool = False,
) -> tuple[dict[str, int], list[str]]:
    """清理中心库终态跨库操作与超期平台审计日志。"""
    ts = now or utcnow()
    cfg = policy or RetentionPolicy.from_settings()
    batch = max(1, min(int(cfg.batch_size), MAX_BATCH_LIMIT))
    batches = max(1, int(cfg.max_batches))
    archived: list[str] = []

    cross_cutoff = ts - timedelta(days=max(1, cfg.outbox_days))
    cross_deleted = _batch_purge_model(
        center,
        CrossDbOperation,
        (
            CrossDbOperation.status.in_(("completed", "failed")),
            CrossDbOperation.updated_at < cross_cutoff,
        ),
        batch_size=batch,
        max_batches=batches,
        dry_run=dry_run,
    )

    plat_deleted = 0
    if cfg.platform_audit_days > 0:
        plat_cutoff = ts - timedelta(days=cfg.platform_audit_days)
        if dry_run:
            plat_deleted = int(
                center.execute(
                    select(func.count())
                    .select_from(_PLATFORM_AUDIT_LOGS)
                    .where(_PLATFORM_AUDIT_LOGS.c.created_at < plat_cutoff)
                ).scalar_one()
                or 0
            )
        else:
            for _ in range(batches):
                rows = center.execute(
                    select(_PLATFORM_AUDIT_LOGS)
                    .where(_PLATFORM_AUDIT_LOGS.c.created_at < plat_cutoff)
                    .order_by(_PLATFORM_AUDIT_LOGS.c.id.asc())
                    .limit(batch)
                ).mappings().all()
                if not rows:
                    break
                if cfg.archive_dir:
                    serialized = [
                        {k: (_iso_or_none(v) if isinstance(v, datetime) else v) for k, v in dict(row).items()}
                        for row in rows
                    ]
                    path = _write_archive_jsonl_gz(
                        cfg.archive_dir,
                        table_name="platform_audit_logs",
                        tenant_id=None,
                        now=ts,
                        rows=serialized,
                    )
                    if path:
                        archived.append(path)
                ids = [int(row["id"]) for row in rows]
                res = center.execute(
                    delete(_PLATFORM_AUDIT_LOGS).where(_PLATFORM_AUDIT_LOGS.c.id.in_(ids))
                )
                center.commit()
                plat_deleted += int(res.rowcount or len(ids))
                if len(rows) < batch:
                    break

    return {
        "cross_db_operations": cross_deleted,
        "platform_audit_logs": plat_deleted,
    }, archived


def run_lifecycle_retention(
    *,
    now: datetime | None = None,
    policy: RetentionPolicy | None = None,
    dry_run: bool = False,
    tenant_ids: list[int] | None = None,
) -> RetentionResult:
    """跨中心库与所有活动租户库执行一轮生命周期保留与归档。"""
    ts = now or utcnow()
    cfg = policy or RetentionPolicy.from_settings()
    result = RetentionResult(dry_run=dry_run)

    with center_session() as center:
        center_counts, archived = purge_center_tables(
            center, now=ts, policy=cfg, dry_run=dry_run
        )
        result.center = center_counts
        result.archived_files.extend(archived)

    candidates = tenant_ids if tenant_ids is not None else active_tenant_ids()
    for tid in candidates:
        try:
            with center_session() as center:
                route = load_tenant_route(center, int(tid))
            with tenant_session(route) as db:
                t_counts, t_archived = purge_tenant_tables(
                    db, int(tid), now=ts, policy=cfg, dry_run=dry_run
                )
                result.tenants[int(tid)] = t_counts
                result.archived_files.extend(t_archived)
        except Exception as exc:  # noqa: BLE001 - 单租户异常不中断其余租户清理
            logger.warning("租户生命周期清理失败 tenant=%s: %s", tid, exc)
            result.errors.append(f"tenant={tid}: {type(exc).__name__}")
    return result


__all__ = [
    "MAX_BATCH_LIMIT",
    "RetentionPolicy",
    "RetentionResult",
    "purge_center_tables",
    "purge_tenant_tables",
    "run_lifecycle_retention",
]
