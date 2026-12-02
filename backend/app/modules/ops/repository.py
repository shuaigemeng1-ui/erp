"""运维中心数据访问层（Repository）：封装中心库查询，隔离 ORM 细节。"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.modules.ops.models_center import (
    AlertEvent,
    BackupRecord,
    MaintenanceWindow,
    NodeCheck,
    NodeMetricAggregate,
    NodeMetricSample,
    OperationJob,
    OperationJobStep,
    ReleaseVersion,
    ServerNode,
    TenantInstance,
)


def _paginate_scalars(center: Session, stmt, *, page: int, page_size: int) -> tuple[list[Any], int]:
    """执行单表分页查询并返回 ``(rows, total)``。"""
    total = int(center.execute(select(func.count()).select_from(stmt.subquery())).scalar_one())
    rows = (
        center.execute(stmt.offset((page - 1) * page_size).limit(page_size)).scalars().all()
    )
    return list(rows), total


def _paginate_tuples(center: Session, stmt, *, page: int, page_size: int) -> tuple[list[Any], int]:
    """执行多列/联表分页查询并返回 ``(rows, total)``。"""
    total = int(center.execute(select(func.count()).select_from(stmt.subquery())).scalar_one())
    rows = center.execute(stmt.offset((page - 1) * page_size).limit(page_size)).all()
    return list(rows), total


# --------------------------------------------------------------------------- Tenant
def get_tenant(center: Session, tenant_id: int):
    """按主键读取租户记录（不存在返回 None）。"""
    from app.modules.identity.models_center import Tenant

    return center.get(Tenant, int(tenant_id))


# --------------------------------------------------------------------------- TenantInstance
def get_instance(center: Session, instance_id: int) -> TenantInstance | None:
    return center.get(TenantInstance, int(instance_id))


def get_instance_by_tenant(center: Session, tenant_id: int) -> TenantInstance | None:
    return center.execute(
        select(TenantInstance).where(TenantInstance.tenant_id == int(tenant_id))
    ).scalar_one_or_none()


def get_instance_by_domain(
    center: Session, domain: str, *, exclude_id: int | None = None
) -> TenantInstance | None:
    stmt = select(TenantInstance).where(TenantInstance.domain == domain)
    if exclude_id is not None:
        stmt = stmt.where(TenantInstance.id != int(exclude_id))
    return center.execute(stmt).scalar_one_or_none()


def list_all_instances(center: Session) -> list[TenantInstance]:
    return list(center.execute(select(TenantInstance)).scalars().all())


def list_instances_page(
    center: Session,
    *,
    page: int,
    page_size: int,
    q: str = "",
    status: str = "",
    deployment_mode: str = "",
    migration_status: str = "",
) -> tuple[list[tuple[TenantInstance, str | None]], int]:
    from app.modules.identity.models_center import Tenant

    stmt = select(TenantInstance, Tenant.name).join(
        Tenant, Tenant.id == TenantInstance.tenant_id, isouter=True
    )
    if q:
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(TenantInstance.name.like(pattern), TenantInstance.domain.like(pattern))
        )
    if status:
        stmt = stmt.where(TenantInstance.status == status)
    if deployment_mode:
        stmt = stmt.where(TenantInstance.deployment_mode == deployment_mode)
    if migration_status:
        stmt = stmt.where(TenantInstance.migration_status == migration_status)
    return _paginate_tuples(
        center, stmt.order_by(TenantInstance.id.desc()), page=page, page_size=page_size
    )


# --------------------------------------------------------------------------- ServerNode
def get_node(center: Session, node_id: int, *, lock: bool = False) -> ServerNode | None:
    if not lock:
        return center.get(ServerNode, int(node_id))
    return center.execute(
        select(ServerNode)
        .where(ServerNode.id == int(node_id))
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def _enrolled_node_filter():
    return or_(ServerNode.status != "pending", ServerNode.enrolled_at.is_not(None))


def list_pending_nodes_by_instance(center: Session, instance_id: int) -> list[ServerNode]:
    return list(
        center.execute(
            select(ServerNode)
            .where(
                ServerNode.instance_id == int(instance_id),
                ServerNode.status == "pending",
                ServerNode.enrolled_at.is_(None),
            )
            .order_by(ServerNode.id.asc())
        )
        .scalars()
        .all()
    )


def list_nodes_by_instance(
    center: Session, instance_id: int, *, include_pending: bool = False
) -> list[ServerNode]:
    stmt = select(ServerNode).where(ServerNode.instance_id == int(instance_id))
    if not include_pending:
        stmt = stmt.where(_enrolled_node_filter())
    return list(center.execute(stmt.order_by(ServerNode.id.asc())).scalars().all())


def get_first_node_by_instance(center: Session, instance_id: int) -> ServerNode | None:
    return (
        center.execute(
            select(ServerNode)
            .where(
                ServerNode.instance_id == int(instance_id),
                _enrolled_node_filter(),
            )
            .order_by(ServerNode.id.asc())
        )
        .scalars()
        .first()
    )


def get_node_by_token_hash(
    center: Session, token_hash: str, *, for_update: bool = False
) -> ServerNode | None:
    stmt = select(ServerNode).where(ServerNode.token_hash == token_hash)
    if for_update:
        stmt = stmt.with_for_update()
    return center.execute(stmt).scalar_one_or_none()


def list_online_stale_nodes(center: Session, cutoff: datetime) -> list[ServerNode]:
    return list(
        center.execute(
            select(ServerNode).where(
                ServerNode.status == "online",
                or_(ServerNode.last_seen_at.is_(None), ServerNode.last_seen_at < cutoff),
            )
        )
        .scalars()
        .all()
    )


def list_enrolled_node_ids(center: Session, *, limit: int = 100) -> list[int]:
    return list(
        center.execute(
            select(ServerNode.id)
            .where(ServerNode.enrolled_at.is_not(None))
            .order_by(ServerNode.id.asc())
            .limit(limit)
        )
        .scalars()
        .all()
    )


# --------------------------------------------------------------------------- NodeMetricSample / Aggregate / NodeCheck
def get_latest_metric(center: Session, node_id: int) -> NodeMetricSample | None:
    return center.execute(
        select(NodeMetricSample)
        .where(NodeMetricSample.node_id == int(node_id))
        .order_by(NodeMetricSample.sampled_at.desc(), NodeMetricSample.id.desc())
        .limit(1)
    ).scalar_one_or_none()


def list_metrics_since(
    center: Session, node_id: int, since: datetime, *, limit: int = 500
) -> list[NodeMetricSample]:
    return list(
        center.execute(
            select(NodeMetricSample)
            .where(NodeMetricSample.node_id == int(node_id), NodeMetricSample.sampled_at >= since)
            .order_by(NodeMetricSample.sampled_at.asc())
            .limit(limit)
        )
        .scalars()
        .all()
    )


def list_metric_aggregates_since(
    center: Session, node_id: int, *, resolution: str, since: datetime, limit: int = 1000
) -> list[NodeMetricAggregate]:
    return list(
        center.execute(
            select(NodeMetricAggregate)
            .where(
                NodeMetricAggregate.node_id == int(node_id),
                NodeMetricAggregate.resolution == resolution,
                NodeMetricAggregate.bucket_start >= since,
            )
            .order_by(NodeMetricAggregate.bucket_start.asc())
            .limit(limit)
        )
        .scalars()
        .all()
    )


def list_recent_checks(center: Session, node_id: int, *, limit: int = 20) -> list[NodeCheck]:
    return list(
        center.execute(
            select(NodeCheck)
            .where(NodeCheck.node_id == int(node_id))
            .order_by(NodeCheck.id.desc())
            .limit(limit)
        )
        .scalars()
        .all()
    )


# --------------------------------------------------------------------------- AlertEvent
def count_open_alerts_for_instance(center: Session, instance_id: int) -> int:
    return int(
        center.execute(
            select(func.count())
            .select_from(AlertEvent)
            .where(AlertEvent.instance_id == int(instance_id), AlertEvent.status == "open")
        ).scalar_one()
    )


def get_active_alert(center: Session, node_id: int, alert_type: str) -> AlertEvent | None:
    return center.execute(
        select(AlertEvent).where(
            AlertEvent.node_id == int(node_id),
            AlertEvent.alert_type == alert_type,
            AlertEvent.status.in_(("open", "acknowledged")),
        )
    ).scalar_one_or_none()


def list_active_alerts(
    center: Session, node_id: int, alert_types: Iterable[str]
) -> list[AlertEvent]:
    return list(
        center.execute(
            select(AlertEvent).where(
                AlertEvent.node_id == int(node_id),
                AlertEvent.alert_type.in_(tuple(alert_types)),
                AlertEvent.status.in_(("open", "acknowledged")),
            )
        )
        .scalars()
        .all()
    )


def get_alert(center: Session, alert_id: int) -> AlertEvent | None:
    return center.get(AlertEvent, int(alert_id))


def list_alerts_page(
    center: Session,
    *,
    status: str = "",
    node_id: int | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[tuple[AlertEvent, str | None]], int]:
    stmt = select(AlertEvent, ServerNode.hostname).join(
        ServerNode, ServerNode.id == AlertEvent.node_id, isouter=True
    )
    if status:
        stmt = stmt.where(AlertEvent.status == status)
    if node_id is not None:
        stmt = stmt.where(AlertEvent.node_id == int(node_id))
    return _paginate_tuples(
        center, stmt.order_by(AlertEvent.last_seen_at.desc()), page=page, page_size=page_size
    )


# --------------------------------------------------------------------------- ReleaseVersion
def list_releases(center: Session) -> list[ReleaseVersion]:
    return list(
        center.execute(select(ReleaseVersion).order_by(ReleaseVersion.id.desc())).scalars().all()
    )


def get_release(center: Session, release_id: int) -> ReleaseVersion | None:
    return center.get(ReleaseVersion, int(release_id))


def get_release_by_version(center: Session, version: str) -> ReleaseVersion | None:
    return center.execute(
        select(ReleaseVersion).where(ReleaseVersion.version == version)
    ).scalar_one_or_none()


# --------------------------------------------------------------------------- OperationJob / Step
def get_operation(center: Session, job_id: int) -> OperationJob | None:
    return center.get(OperationJob, int(job_id))


def get_node_operation(center: Session, job_id: int, node_id: int) -> OperationJob | None:
    return center.execute(
        select(OperationJob).where(
            OperationJob.id == int(job_id), OperationJob.node_id == int(node_id)
        )
    ).scalar_one_or_none()


def get_operation_by_idempotency_key(
    center: Session, idempotency_key: str
) -> OperationJob | None:
    return center.execute(
        select(OperationJob).where(OperationJob.idempotency_key == idempotency_key)
    ).scalar_one_or_none()


def get_active_operation_for_instance(center: Session, instance_id: int) -> OperationJob | None:
    return (
        center.execute(
            select(OperationJob).where(
                OperationJob.instance_id == int(instance_id),
                OperationJob.status.in_(("pending", "leased", "running", "unknown")),
            )
        )
        .scalars()
        .first()
    )


def list_operations_page(
    center: Session, *, instance_id: int | None = None, page: int = 1, page_size: int = 20
) -> tuple[list[OperationJob], int]:
    stmt = select(OperationJob)
    if instance_id:
        stmt = stmt.where(OperationJob.instance_id == int(instance_id))
    return _paginate_scalars(
        center, stmt.order_by(OperationJob.id.desc()), page=page, page_size=page_size
    )


def list_operation_steps(center: Session, job_id: int) -> list[OperationJobStep]:
    return list(
        center.execute(
            select(OperationJobStep)
            .where(OperationJobStep.job_id == int(job_id))
            .order_by(OperationJobStep.step_no)
        )
        .scalars()
        .all()
    )


def get_operation_step(
    center: Session, job_id: int, step_no: int
) -> OperationJobStep | None:
    return center.execute(
        select(OperationJobStep).where(
            OperationJobStep.job_id == int(job_id), OperationJobStep.step_no == int(step_no)
        )
    ).scalar_one_or_none()


def list_stale_leased_operations(
    center: Session, now: datetime, *, node_id: int | None = None
) -> list[OperationJob]:
    stmt = select(OperationJob).where(
        OperationJob.status.in_(("leased", "running")),
        OperationJob.lease_expires_at.is_not(None),
        OperationJob.lease_expires_at < now,
    )
    if node_id is not None:
        stmt = stmt.where(OperationJob.node_id == int(node_id))
    return list(center.execute(stmt).scalars().all())


def claim_next_pending_operation(center: Session, node_id: int) -> OperationJob | None:
    return (
        center.execute(
            select(OperationJob)
            .where(OperationJob.node_id == int(node_id), OperationJob.status == "pending")
            .order_by(OperationJob.id.asc())
            .with_for_update()
        )
        .scalars()
        .first()
    )


def list_active_node_operations(center: Session, node_id: int) -> list[OperationJob]:
    return list(
        center.execute(
            select(OperationJob).where(
                OperationJob.node_id == int(node_id),
                OperationJob.status.in_(("leased", "running")),
            )
        )
        .scalars()
        .all()
    )


# --------------------------------------------------------------------------- BackupRecord
def get_backup(center: Session, backup_id: int) -> BackupRecord | None:
    return center.get(BackupRecord, int(backup_id))


def list_backups_page(
    center: Session, *, instance_id: int | None = None, page: int = 1, page_size: int = 20
) -> tuple[list[BackupRecord], int]:
    stmt = select(BackupRecord)
    if instance_id:
        stmt = stmt.where(BackupRecord.instance_id == int(instance_id))
    return _paginate_scalars(
        center, stmt.order_by(BackupRecord.id.desc()), page=page, page_size=page_size
    )


def list_recent_backups(
    center: Session, *, instance_id: int | None = None, limit: int = 500
) -> list[BackupRecord]:
    stmt = select(BackupRecord).order_by(BackupRecord.id.desc()).limit(max(1, int(limit)))
    if instance_id:
        stmt = stmt.where(BackupRecord.instance_id == int(instance_id))
    return list(center.execute(stmt).scalars().all())


def get_backup_by_storage_key(center: Session, storage_key: str) -> BackupRecord | None:
    return (
        center.execute(select(BackupRecord).where(BackupRecord.storage_key == storage_key))
        .scalars()
        .first()
    )


def get_pre_upgrade_backup_by_job(center: Session, job_id: int) -> BackupRecord | None:
    return (
        center.execute(
            select(BackupRecord).where(
                BackupRecord.job_id == int(job_id), BackupRecord.trigger == "pre_upgrade"
            )
        )
        .scalars()
        .first()
    )


def get_latest_succeeded_backup(center: Session, instance_id: int) -> BackupRecord | None:
    return center.execute(
        select(BackupRecord)
        .where(BackupRecord.instance_id == int(instance_id), BackupRecord.status == "succeeded")
        .order_by(BackupRecord.finished_at.desc())
        .limit(1)
    ).scalar_one_or_none()


# --------------------------------------------------------------------------- MaintenanceWindow
def list_maintenance_windows(center: Session, instance_id: int) -> list[MaintenanceWindow]:
    return list(
        center.execute(
            select(MaintenanceWindow)
            .where(MaintenanceWindow.instance_id == int(instance_id))
            .order_by(MaintenanceWindow.starts_at.desc())
        )
        .scalars()
        .all()
    )


def get_maintenance_window(center: Session, window_id: int) -> MaintenanceWindow | None:
    return center.get(MaintenanceWindow, int(window_id))
