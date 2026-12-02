"""运维任务与 Agent 作业租约/心跳/事件/对账领域服务（由 ops.release_service 门面导出）。"""

from __future__ import annotations

import logging
import secrets
import uuid
from datetime import datetime, timedelta
from typing import Any

from app.core.errors import AppError, ConflictError, ErrorCode
from app.modules.ops import repository as ops_repo
from app.modules.ops.backup_service import (
    BACKUP_DEFAULT_RETENTION_DAYS,
    BACKUP_TRIGGERS,
    _backup_stage,
    _merge_stages,
    _record_pre_upgrade_backup,
    _upsert_backup_record,
    normalize_backup_checksum,
)
from app.modules.ops.instance_service import (
    MIGRATION_WRITE_BLOCKED_MESSAGE,
    _iso,
    _now,
    _safe_int,
    _upgrade_status,
    get_instance,
    instance_write_blocked,
    normalize_deployment_mode,
    normalize_migration_status,
)
from app.modules.ops.models_center import (
    OperationJob,
    OperationJobStep,
    ServerNode,
)
from app.modules.ops.schemas import AgentHeartbeatIn

logger = logging.getLogger("ventasync.ops")

AGENT_LEASE_MINUTES = 10
UPGRADE_JOB_TYPES = ("deploy", "upgrade")
TERMINAL_JOB_STATUSES = ("succeeded", "failed", "unknown")


def _rs():
    from app.modules.ops import release_service

    return release_service


def _operation_payload(row, center=None) -> dict[str, Any]:
    checks = row.checks_json or []
    data = {
        "id": str(row.id),
        "instance_id": str(row.instance_id),
        "node_id": str(row.node_id) if row.node_id else None,
        "job_type": row.job_type,
        "status": row.status,
        "target_version": row.target_version,
        "actual_version": row.actual_version or "",
        "agent_version": row.agent_version or "",
        "agent_protocol_version": _safe_int(row.agent_protocol_version),
        "db_version": row.db_version or "",
        "upgrade_status": _upgrade_status(row.upgrade_status, ""),
        "attempt_id": row.attempt_id or "",
        "lease_token_present": bool(row.lease_token),
        "lease_expires_at": _iso(row.lease_expires_at),
        "last_heartbeat_at": _iso(row.last_heartbeat_at),
        "event_seq": _safe_int(row.event_seq),
        "checks_status": row.checks_status or "",
        "checks": checks,
        "attempts": row.attempts,
        "error": row.error,
        "result": row.result_json,
        "created_at": _iso(row.created_at),
        "started_at": _iso(row.started_at),
        "finished_at": _iso(row.finished_at),
    }
    if center is not None:
        steps = ops_repo.list_operation_steps(center, row.id)
        data["steps"] = [
            {"step_no": s.step_no, "name": s.name, "status": s.status, "message": s.message}
            for s in steps
        ]
    return data


def create_operation(center, instance_id: int, payload, *, actor_user_id: int) -> dict[str, Any]:
    from app.shared.platform_audit import record_platform_audit

    rs = _rs()
    instance = get_instance(center, instance_id)
    upgrade_allowed = (
        payload.job_type in UPGRADE_JOB_TYPES
        and normalize_deployment_mode(instance.deployment_mode) == "independent"
        and normalize_migration_status(instance.migration_status) in {"registered", "migrated"}
    )
    if instance_write_blocked(instance) and not upgrade_allowed:
        raise ConflictError(MIGRATION_WRITE_BLOCKED_MESSAGE)
    node = ops_repo.get_first_node_by_instance(center, instance.id)
    if node is None:
        raise AppError(ErrorCode.VALIDATION_ERROR, "实例尚未接入服务器节点")
    is_upgrade = payload.job_type in UPGRADE_JOB_TYPES
    release = None
    target_version = (payload.target_version or "").strip()
    key = (
        payload.idempotency_key
        or f"{instance.id}:{payload.job_type}:{_now().isoformat()}:{secrets.token_hex(4)}"
    )
    existing = ops_repo.get_operation_by_idempotency_key(center, key)
    if existing is not None:
        return _operation_payload(existing, center=center)
    if is_upgrade:
        release = rs.validate_upgrade_target(center, instance, node, target_version)
    running = ops_repo.get_active_operation_for_instance(center, instance.id)
    if running is not None:
        raise ConflictError("该实例已有未完成运维任务，请等待完成")
    now = _now()
    job_payload = dict(payload.payload or {})
    if is_upgrade and release is not None:
        job_payload["commit"] = release.commit_sha
        job_payload["target_version"] = target_version
        job_payload["tenant_db_version"] = release.tenant_db_version
    row = OperationJob(
        instance_id=instance.id,
        node_id=node.id,
        job_type=payload.job_type,
        status="pending",
        idempotency_key=key,
        target_version=target_version,
        upgrade_status="pending" if is_upgrade else "",
        payload_json=job_payload,
        requested_by=actor_user_id,
        created_at=now,
        updated_at=now,
    )
    if is_upgrade:
        instance.target_version = target_version
        instance.upgrade_status = "pending"
        instance.updated_at = now
        center.add(instance)
    center.add(row)
    center.flush()
    record_platform_audit(
        center,
        actor_user_id=actor_user_id,
        action="operation.create",
        resource_type="operation_job",
        resource_id=row.id,
        tenant_id=instance.tenant_id,
        summary=f"创建运维任务：{payload.job_type}",
        payload={
            "instance_id": instance.id,
            "target_version": target_version,
            "release_commit": (release.commit_sha if release is not None else ""),
            "min_agent_protocol": (
                _safe_int(release.min_agent_protocol) if release is not None else 0
            ),
        },
    )
    center.commit()
    return _operation_payload(row, center=center)


def get_operation(center, job_id: int) -> dict[str, Any]:
    row = ops_repo.get_operation(center, int(job_id))
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, "运维任务不存在")
    return _operation_payload(row, center=center)


def list_operations(
    center, *, instance_id: int | None = None, page: int = 1, page_size: int = 20
) -> dict[str, Any]:
    rows, total = ops_repo.list_operations_page(
        center, instance_id=instance_id, page=page, page_size=page_size
    )
    return {
        "items": [_operation_payload(r) for r in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


def _validate_job_lease(row, attempt_id: str = "", lease_token: str = "") -> None:
    """校验执行批次/租约：旧 Agent 不传时跳过，新 Agent 传错时拒绝写入。"""
    if attempt_id and row.attempt_id and attempt_id != row.attempt_id:
        raise ConflictError("执行批次已失效，请重新领取任务")
    if lease_token and row.lease_token and lease_token != row.lease_token:
        raise ConflictError("执行租约已失效，请重新领取任务")


def _sync_instance_after_job(center, row, now: datetime) -> None:
    """把升级任务的版本/数据库版本/升级状态同步到实例展示字段。"""
    instance = ops_repo.get_instance(center, int(row.instance_id))
    if instance is None:
        return
    if row.job_type in UPGRADE_JOB_TYPES:
        instance.upgrade_status = _upgrade_status(
            row.upgrade_status, instance.upgrade_status or "unknown"
        )
        if row.actual_version:
            instance.actual_version = row.actual_version
            instance.app_version = row.actual_version
        if row.db_version:
            instance.db_version = row.db_version
        if row.agent_version:
            instance.agent_version = row.agent_version
        if row.status == "succeeded" and not instance.actual_version:
            instance.actual_version = row.target_version
        instance.updated_at = now
        center.add(instance)


def _apply_backup_job_result(center, row, payload, result: dict[str, Any], now: datetime) -> None:
    job_payload = row.payload_json or {}
    trigger = str(job_payload.get("trigger") or "scheduled")
    row_trigger = trigger if trigger in BACKUP_TRIGGERS else "scheduled"
    try:
        backup_row = _upsert_backup_record(
            center,
            instance_id=int(row.instance_id),
            trigger=row_trigger,
            storage_key=str(result.get("storage_key", "")),
            node_id=row.node_id,
            job_id=row.id,
        )
        backup_row.status = "succeeded" if payload.status == "succeeded" else "failed"
        result_size = int(result.get("size_bytes", 0) or 0)
        if result_size > 0:
            backup_row.size_bytes = result_size
        if payload.status == "succeeded":
            if backup_row.local_status != "verified":
                backup_row.local_status = "generated"
        else:
            backup_row.local_status = "failed"
        result_offsite = str(result.get("offsite_status") or "")[:16]
        if result_offsite:
            backup_row.offsite_status = result_offsite
        elif not backup_row.offsite_status:
            backup_row.offsite_status = "pending"
        result_storage = str(result.get("storage_key") or "")[:500]
        if result_storage:
            backup_row.local_path = result_storage
        if result.get("offsite_key"):
            backup_row.offsite_key = str(result.get("offsite_key"))[:500]
        result_checksum = normalize_backup_checksum(
            result.get("checksum") or result.get("checksum_sha256") or ""
        )
        if result_checksum:
            backup_row.checksum = result_checksum
        if backup_row.checksum:
            backup_row.checksum_status = "verified"
        elif backup_row.checksum_status != "verified":
            backup_row.checksum_status = "pending"
        if result.get("encryption"):
            backup_row.encryption = str(result.get("encryption"))[:32]
        backup_row.stages = _merge_stages(
            backup_row.stages,
            _backup_stage(
                "local",
                "generated" if payload.status == "succeeded" else "failed",
                message="Agent 备份任务",
                at=now,
            ),
        )
        backup_row.started_at = row.started_at or now
        backup_row.finished_at = now
        backup_row.retention_until = now + timedelta(
            days=int(job_payload.get("retention_days") or BACKUP_DEFAULT_RETENTION_DAYS)
        )
        backup_row.error = (payload.error or "")[:500]
        center.flush()
    except Exception:  # noqa: BLE001 - 记录失败不影响任务结果
        logger.warning("记录备份任务结果失败 job=%s", row.id, exc_info=True)


def _apply_job_event(center, row, payload, now: datetime) -> None:
    """把一条 Agent 事件应用到任务（不提交事务）。"""
    rs = _rs()
    if payload.agent_protocol_version:
        row.agent_protocol_version = _safe_int(payload.agent_protocol_version)
    if payload.attempt_id and not row.attempt_id:
        row.attempt_id = payload.attempt_id
    if payload.step_no and payload.step_name:
        step = ops_repo.get_operation_step(center, row.id, payload.step_no)
        if step is None:
            step = OperationJobStep(
                job_id=row.id,
                step_no=payload.step_no,
                name=payload.step_name,
                status=payload.step_status or "running",
                message=payload.message,
                started_at=now,
            )
            center.add(step)
        else:
            step.status = payload.step_status or step.status
            step.message = payload.message or step.message
            step.finished_at = now if step.status in {"succeeded", "failed", "skipped"} else None
    result = payload.result if isinstance(payload.result, dict) else {}
    checks_source = payload.checks if payload.checks is not None else result.get("checks")
    if checks_source is not None:
        items = rs.normalize_upgrade_checks(checks_source)
        if items:
            row.checks_json = items
            row.checks_status = rs.evaluate_upgrade_checks(items)
            db_item = next(
                (item for item in items if item["name"] == "db_version" and item["value"]), None
            )
            if db_item is not None:
                row.db_version = db_item["value"]
    if result.get("actual_version"):
        row.actual_version = str(result["actual_version"])[:64]
    if result.get("agent_version"):
        row.agent_version = str(result["agent_version"])[:32]
    if result.get("db_version"):
        row.db_version = str(result["db_version"])[:64]
    phase = rs.upgrade_phase_from_step(payload.step_name)
    if phase:
        row.upgrade_status = phase
    if payload.status in TERMINAL_JOB_STATUSES:
        if payload.status == "succeeded" and row.job_type in UPGRADE_JOB_TYPES:
            checks = row.checks_json or rs.normalize_upgrade_checks(payload.checks)
            conclusion = rs.evaluate_upgrade_checks(checks)
            row.checks_status = conclusion
            if conclusion == "failed":
                names = rs.failed_check_names(checks)
                row.status = "failed"
                row.upgrade_status = "failed"
                row.error = ("升级校验未通过：" + "、".join(names))[:500]
                row.finished_at = now
                row.updated_at = now
                _sync_instance_after_job(center, row, now)
                return
        row.status = payload.status
        row.finished_at = now
        row.error = (payload.error or "")[:500]
        if payload.result is not None:
            row.result_json = payload.result
        if row.job_type in UPGRADE_JOB_TYPES:
            row.upgrade_status = {"succeeded": "succeeded", "failed": "failed"}.get(
                payload.status, "unknown"
            )
            if payload.status == "succeeded" and not row.actual_version:
                row.actual_version = row.target_version
            if payload.status == "succeeded":
                try:
                    _record_pre_upgrade_backup(center, row, now)
                except Exception:  # noqa: BLE001 - 记录失败不影响升级结果
                    logger.warning("记录升级前备份失败 job=%s", row.id, exc_info=True)
        if row.job_type == "backup":
            _apply_backup_job_result(center, row, payload, result, now)
        row.updated_at = now
        _sync_instance_after_job(center, row, now)
        return
    row.status = "running"
    row.updated_at = now


def claim_agent_job(
    center,
    node: ServerNode,
    *,
    agent_version: str = "",
    executor_version: str = "",
    protocol_version: int = 0,
) -> dict[str, Any] | None:
    """Agent 领取任务：生成执行批次与租约，返回目标版本与租约凭证。"""
    now = _now()
    if agent_version:
        node.agent_version = agent_version
    if executor_version:
        node.executor_version = executor_version
    if protocol_version:
        node.protocol_version = _safe_int(protocol_version)
    if agent_version or executor_version or protocol_version:
        node.updated_at = now
    stale = ops_repo.list_stale_leased_operations(center, now, node_id=node.id)
    for item in stale:
        item.status = "unknown"
        item.error = "执行中失联，结果待核对"
        item.finished_at = now
        item.updated_at = now
        if item.job_type in UPGRADE_JOB_TYPES:
            item.upgrade_status = "unknown"
            _sync_instance_after_job(center, item, now)
    row = ops_repo.claim_next_pending_operation(center, node.id)
    if row is None:
        if stale or agent_version or executor_version or protocol_version:
            center.commit()
        return None
    row.status = "leased"
    row.attempts = int(row.attempts or 0) + 1
    row.attempt_id = str(uuid.uuid4())
    row.lease_token = secrets.token_urlsafe(32)
    row.lease_expires_at = now + timedelta(minutes=AGENT_LEASE_MINUTES)
    row.last_heartbeat_at = now
    row.started_at = row.started_at or now
    row.agent_version = agent_version or node.agent_version or row.agent_version
    protocol = _safe_int(protocol_version) or _safe_int(node.protocol_version)
    if protocol:
        row.agent_protocol_version = protocol
    if row.job_type in UPGRADE_JOB_TYPES and not row.upgrade_status:
        row.upgrade_status = "pending"
    row.updated_at = now
    center.commit()
    return {
        "id": str(row.id),
        "job_type": row.job_type,
        "target_version": row.target_version,
        "payload": row.payload_json or {},
        "attempts": row.attempts,
        "attempt_id": row.attempt_id,
        "lease_token": row.lease_token,
        "lease_expires_at": _iso(row.lease_expires_at),
        "agent_protocol_version": _safe_int(row.agent_protocol_version),
        "upgrade_status": row.upgrade_status or "",
    }


def poll_agent_job(center, node: ServerNode) -> dict[str, Any] | None:
    """兼容旧 Agent 的任务领取接口（等价于 ``claim_agent_job``）。"""
    return claim_agent_job(center, node)


def heartbeat_agent_job(
    center,
    node: ServerNode,
    job_id: int,
    *,
    attempt_id: str = "",
    lease_token: str = "",
    event_seq: int = 0,
    agent_protocol_version: int = 0,
) -> dict[str, Any]:
    """Agent 任务执行心跳：续租、记录心跳与事件水位。"""
    row = ops_repo.get_node_operation(center, int(job_id), node.id)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, "任务不存在")
    now = _now()
    node.last_heartbeat_at = now
    node.updated_at = now
    if agent_protocol_version:
        row.agent_protocol_version = _safe_int(agent_protocol_version)
    if row.status in TERMINAL_JOB_STATUSES:
        center.commit()
        return {
            "ok": True,
            "job_id": str(row.id),
            "status": row.status,
            "upgrade_status": row.upgrade_status or "",
            "finished": True,
        }
    _validate_job_lease(row, attempt_id, lease_token)
    row.last_heartbeat_at = now
    row.lease_expires_at = now + timedelta(minutes=AGENT_LEASE_MINUTES)
    if event_seq:
        row.event_seq = max(_safe_int(row.event_seq), _safe_int(event_seq))
    row.updated_at = now
    center.commit()
    return {
        "ok": True,
        "job_id": str(row.id),
        "status": row.status,
        "upgrade_status": row.upgrade_status or "",
        "lease_expires_at": _iso(row.lease_expires_at),
        "event_seq": _safe_int(row.event_seq),
    }


def ingest_agent_heartbeat(center, node: ServerNode, payload: AgentHeartbeatIn) -> dict[str, Any]:
    """Agent 心跳：同步协议版本/能力/执行器版本/数据库版本，可选携带任务心跳。"""
    now = _now()
    if payload.agent_version:
        node.agent_version = payload.agent_version
    if payload.executor_version:
        node.executor_version = payload.executor_version
    if payload.protocol_version:
        node.protocol_version = _safe_int(payload.protocol_version)
    if payload.capabilities:
        node.capabilities_json = payload.capabilities
    if payload.db_version:
        node.db_version = payload.db_version
    if payload.app_version:
        node.app_version = payload.app_version
    node.status = "online"
    node.last_seen_at = now
    node.last_heartbeat_at = now
    node.updated_at = now
    instance = ops_repo.get_instance(center, node.instance_id)
    if instance is not None:
        if payload.app_version:
            instance.actual_version = payload.app_version
            instance.app_version = payload.app_version
        if payload.db_version:
            instance.db_version = payload.db_version
        if payload.agent_version:
            instance.agent_version = payload.agent_version
        if payload.executor_version:
            instance.executor_version = payload.executor_version
        instance.updated_at = now
        center.add(instance)
    job_info: dict[str, Any] | None = None
    if payload.job_id:
        job_info = heartbeat_agent_job(
            center,
            node,
            payload.job_id,
            attempt_id=payload.attempt_id,
            lease_token=payload.lease_token,
            event_seq=payload.event_seq,
            agent_protocol_version=payload.protocol_version,
        )
    else:
        center.commit()
    return {"ok": True, "server_time": _iso(now), "job": job_info}


def record_upgrade_checks(
    center, job_id: int, checks, *, status: str | None = None
) -> dict[str, Any]:
    """写入升级校验结果（数据库版本 / 服务就绪 / 业务只读），更新校验结论与数据库版本。"""
    rs = _rs()
    row = ops_repo.get_operation(center, int(job_id))
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, "运维任务不存在")
    items = rs.normalize_upgrade_checks(checks)
    if not items:
        raise AppError(ErrorCode.VALIDATION_ERROR, "升级校验结果不能为空")
    row.checks_json = items
    row.checks_status = rs.evaluate_upgrade_checks(items)
    db_item = next((item for item in items if item["name"] == "db_version" and item["value"]), None)
    if db_item is not None:
        row.db_version = db_item["value"]
    if status:
        if status not in ("pending", "leased", "running", "succeeded", "failed", "unknown"):
            raise AppError(ErrorCode.VALIDATION_ERROR, "任务状态不合法")
        row.status = status
        if status in TERMINAL_JOB_STATUSES:
            row.finished_at = _now()
    row.updated_at = _now()
    center.commit()
    return _operation_payload(row)


def append_agent_job_events(
    center,
    node: ServerNode,
    job_id: int,
    events,
    *,
    attempt_id: str = "",
    lease_token: str = "",
) -> dict[str, Any]:
    """批量写入 Agent 事件（按 event_seq 去重，断线重放不会重复推进结果）。"""
    row = ops_repo.get_node_operation(center, int(job_id), node.id)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, "任务不存在")
    _validate_job_lease(row, attempt_id, lease_token)
    now = _now()
    applied = 0
    max_seq = _safe_int(row.event_seq)
    for event in events or []:
        seq = _safe_int(getattr(event, "event_seq", 0) or 0)
        if seq and seq <= max_seq:
            continue
        _apply_job_event(center, row, event, now)
        applied += 1
        if seq > max_seq:
            max_seq = seq
    row.event_seq = max_seq
    if row.status not in TERMINAL_JOB_STATUSES:
        row.last_heartbeat_at = now
        row.lease_expires_at = now + timedelta(minutes=AGENT_LEASE_MINUTES)
    row.updated_at = now
    center.commit()
    return {
        "ok": True,
        "applied": applied,
        "event_seq": max_seq,
        "status": row.status,
        "upgrade_status": row.upgrade_status or "",
        "checks_status": row.checks_status or "",
    }


def agent_job_event(center, node: ServerNode, job_id: int, payload) -> dict[str, Any]:
    """单条 Agent 任务事件（兼容旧 Agent；新 Agent 携带 attempt/lease/event_seq/checks）。"""
    row = ops_repo.get_node_operation(center, int(job_id), node.id)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, "任务不存在")
    _validate_job_lease(row, getattr(payload, "attempt_id", ""), getattr(payload, "lease_token", ""))
    seq = _safe_int(getattr(payload, "event_seq", 0))
    if seq and seq <= _safe_int(row.event_seq):
        return {
            "ok": True,
            "duplicate": True,
            "event_seq": _safe_int(row.event_seq),
            "status": row.status,
            "upgrade_status": row.upgrade_status or "",
        }
    now = _now()
    _apply_job_event(center, row, payload, now)
    row.event_seq = max(_safe_int(row.event_seq), seq)
    if row.status not in TERMINAL_JOB_STATUSES:
        row.last_heartbeat_at = now
        row.lease_expires_at = now + timedelta(minutes=AGENT_LEASE_MINUTES)
    row.updated_at = now
    center.commit()
    return {
        "ok": True,
        "event_seq": _safe_int(row.event_seq),
        "status": row.status,
        "upgrade_status": row.upgrade_status or "",
        "checks_status": row.checks_status or "",
    }


def reconcile_agent_jobs(center, node: ServerNode, active_job_ids: list[int]) -> dict[str, Any]:
    """对账：Agent 上报本机没有的执行中任务 → 中心标记 unknown，等待人工核对。"""
    now = _now()
    active = {_safe_int(item) for item in (active_job_ids or [])}
    rows = ops_repo.list_active_node_operations(center, node.id)
    lost = [row for row in rows if _safe_int(row.id) not in active]
    for row in lost:
        row.status = "unknown"
        row.error = "Agent 对账时缺失该任务，结果待核对"
        row.finished_at = now
        row.updated_at = now
        if row.job_type in UPGRADE_JOB_TYPES:
            row.upgrade_status = "unknown"
            _sync_instance_after_job(center, row, now)
    node.last_heartbeat_at = now
    node.updated_at = now
    center.commit()
    return {
        "ok": True,
        "checked": len(rows),
        "marked_unknown": len(lost),
        "job_ids": [str(row.id) for row in lost],
    }


def mark_stale_operations(center) -> int:
    """任务租约过期后标记结果待核对，不自动重跑；升级任务同步实例升级状态。"""
    now = _now()
    rows = ops_repo.list_stale_leased_operations(center, now)
    for row in rows:
        row.status = "unknown"
        row.error = "执行中失联，结果待核对"
        row.finished_at = now
        row.updated_at = now
        if row.job_type in UPGRADE_JOB_TYPES:
            row.upgrade_status = "unknown"
            _sync_instance_after_job(center, row, now)
    if rows:
        center.commit()
    return len(rows)


def retry_operation(center, job_id: int, *, actor_user_id: int) -> dict[str, Any]:
    from app.modules.ops.schemas import OperationCreate

    old = ops_repo.get_operation(center, int(job_id))
    if old is None:
        raise AppError(ErrorCode.NOT_FOUND, "运维任务不存在")
    if old.status in {"pending", "leased", "running", "unknown"}:
        raise ConflictError("任务仍在执行或待核对，不能直接重试")
    payload = OperationCreate(
        job_type=old.job_type,
        target_version=old.target_version,
        payload=old.payload_json or {},
        idempotency_key="",
    )
    return create_operation(center, old.instance_id, payload, actor_user_id=actor_user_id)
