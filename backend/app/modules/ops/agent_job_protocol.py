"""Agent 2 任务租约领取、心跳续租、事件上报与对账恢复协议。"""

from __future__ import annotations

import secrets
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError, ConflictError, ErrorCode
from app.core.security import constant_time_equals
from app.modules.ops.agent_schemas import (
    JOB_LEASE_SECONDS,
    PROTOCOL_VERSION,
    STATUS_ACTIVE,
    STATUS_VALUES,
    TERMINAL_STATUSES,
    UNKNOWN_STATUS,
    AttemptState,
    JobEventIn,
    JobHeartbeatIn,
    JobPollIn,
    JobReconcileIn,
)
from app.modules.ops.models_center import OperationJob, ServerNode


def _ap():
    from app.modules.ops import agent_protocol

    return agent_protocol


def _load_job(center: Session, node: ServerNode, job_id: int, *, lock: bool = False) -> OperationJob:
    stmt = select(OperationJob).where(
        OperationJob.id == int(job_id), OperationJob.node_id == node.id
    )
    if lock:
        stmt = stmt.with_for_update()
    job = center.execute(stmt).scalar_one_or_none()
    if job is None:
        raise AppError(ErrorCode.NOT_FOUND, "任务不存在")
    return job


def _job_view(center: Session, job: OperationJob) -> dict[str, Any]:
    ap = _ap()
    attempt = ap.attempt_state(job)
    return {
        "id": str(job.id),
        "job_type": job.job_type,
        "target_version": job.target_version or "",
        "payload": ap._agent_payload(job),
        "attempts": ap._safe_int(job.attempts),
        "attempt_id": attempt.attempt_id,
        "lease_token": attempt.lease_token,
        "lease_expires_at": ap._iso(job.lease_expires_at),
        "lease_seconds": JOB_LEASE_SECONDS,
        "status": job.status,
        "agent_protocol_version": attempt.protocol_version,
        "upgrade_status": getattr(job, "upgrade_status", "") or "",
        "min_agent_protocol": ap._job_min_protocol(center, job),
    }


def _blocked_job_view(center: Session, job: OperationJob, reason: str) -> dict[str, Any]:
    ap = _ap()
    return {
        "id": str(job.id),
        "job_type": job.job_type,
        "target_version": job.target_version or "",
        "min_agent_protocol": ap._job_min_protocol(center, job),
        "reason": reason,
    }


def _empty_poll(
    center: Session,
    node: ServerNode,
    *,
    blocked_job: OperationJob | None = None,
    message: str = "",
) -> dict[str, Any]:
    ap = _ap()
    required = ap.min_protocol_for_mutation(center)
    protocol = ap._node_protocol(node)
    data: dict[str, Any] = {
        "job": None,
        "server_time": ap._iso(ap._now()),
        "protocol_version": PROTOCOL_VERSION,
        "min_protocol_version": required,
        "min_agent_protocol": required,
        "upgrade_required": protocol < required,
        "mutation_allowed": protocol >= required,
        "lease_seconds": JOB_LEASE_SECONDS,
        "blocked_job": None,
        "message": message,
    }
    if blocked_job is not None:
        data["blocked_job"] = _blocked_job_view(center, blocked_job, "agent_protocol_too_low")
    return data


def poll_job(
    center: Session,
    node: ServerNode,
    payload: JobPollIn | None = None,
    *,
    claimed_protocol: int = 0,
) -> dict[str, Any]:
    """任务领取：租约内重复 poll 返回同一 attempt；旧 Agent 不领取变更任务。"""
    ap = _ap()
    now = ap._now()
    claimed = max(
        ap._safe_int(claimed_protocol), ap._safe_int(payload.protocol_version) if payload else 0
    )
    if claimed > ap._node_protocol(node):
        state = ap.protocol_state(node)
        ap._set_node_protocol(node, claimed, state)
        ap._save_protocol_state(node, state)
    if payload is not None:
        if payload.agent_version:
            node.agent_version = payload.agent_version[:32]
        if payload.capabilities:
            ap._set_node_capabilities(node, payload.capabilities)
    protocol = ap._node_protocol(node)
    ap._touch_node(node, now)
    node.updated_at = now

    # 过期租约 → unknown（不自动重跑、不释放占用）
    stale_jobs = center.execute(
        select(OperationJob).where(
            OperationJob.node_id == node.id,
            OperationJob.status.in_(tuple(STATUS_ACTIVE)),
            OperationJob.lease_expires_at.is_not(None),
            OperationJob.lease_expires_at < now,
        )
    ).scalars().all()
    for item in stale_jobs:
        ap._mark_unknown(item, now, "执行中失联，结果待核对")
        ap._sync_instance_safe(center, item, now)

    # unknown 占用：reconcile 前不派发新任务
    unknown = center.execute(
        select(OperationJob)
        .where(OperationJob.node_id == node.id, OperationJob.status == UNKNOWN_STATUS)
        .order_by(OperationJob.id.asc())
        .limit(1)
    ).scalars().first()
    if unknown is not None:
        center.commit()
        return _empty_poll(
            center,
            node,
            blocked_job=unknown,
            message="存在待核对（unknown）任务，reconcile 前不派发新任务",
        )

    # 同一租约内重复 poll：返回同一执行批次
    active = center.execute(
        select(OperationJob)
        .where(
            OperationJob.node_id == node.id,
            OperationJob.status.in_(tuple(STATUS_ACTIVE)),
            OperationJob.lease_expires_at.is_not(None),
            OperationJob.lease_expires_at >= now,
        )
        .order_by(OperationJob.id.desc())
        .limit(1)
    ).scalars().first()
    if active is not None:
        if not ap.attempt_state(active).attempt_id:
            _lease_job(active, node, now)
        center.commit()
        data = _empty_poll(center, node)
        data["job"] = _job_view(center, active)
        data["reused"] = True
        return data

    # 新任务：按顺序找第一个当前协议允许执行的任务
    candidates = center.execute(
        select(OperationJob)
        .where(OperationJob.node_id == node.id, OperationJob.status == "pending")
        .order_by(OperationJob.id.asc())
        .with_for_update()
    ).scalars().all()
    blocked: OperationJob | None = None
    for row in candidates:
        job_required = ap._job_min_protocol(center, row)
        if protocol < job_required:
            blocked = blocked or row
            continue
        _lease_job(row, node, now)
        center.commit()
        data = _empty_poll(center, node)
        data["job"] = _job_view(center, row)
        data["reused"] = False
        return data

    center.commit()
    message = ""
    if blocked is not None:
        message = (
            f"存在变更任务（{blocked.job_type}），当前 Agent 协议 {protocol} "
            f"低于最低要求 {ap._job_min_protocol(center, blocked)}，请先升级 Agent"
        )
    return _empty_poll(center, node, blocked_job=blocked, message=message)


def _lease_job(job: OperationJob, node: ServerNode, now: datetime) -> None:
    ap = _ap()
    protocol = ap._node_protocol(node)
    job.status = "leased"
    job.attempts = ap._safe_int(job.attempts) + 1
    ap._set_attempt(
        job,
        attempt_id=str(uuid.uuid4()),
        lease_token=secrets.token_urlsafe(32)[:64],
        protocol=protocol,
    )
    job.lease_expires_at = now + timedelta(seconds=JOB_LEASE_SECONDS)
    if hasattr(job, "last_heartbeat_at"):
        job.last_heartbeat_at = now
    job.started_at = job.started_at or now
    job.updated_at = now
    if hasattr(job, "agent_version") and node.agent_version:
        job.agent_version = node.agent_version[:32]
    if hasattr(job, "upgrade_status") and job.job_type in {"deploy", "upgrade"}:
        if not job.upgrade_status:
            job.upgrade_status = "pending"


def job_heartbeat(
    center: Session, node: ServerNode, job_id: int, payload: JobHeartbeatIn
) -> dict[str, Any]:
    """校验节点/attempt/lease_token 后续租 120s；过期或错误 token 返回 409。"""
    ap = _ap()
    now = ap._now()
    job = _load_job(center, node, job_id, lock=True)
    attempt = ap.attempt_state(job)
    if not attempt.attempt_id:
        raise ConflictError("任务没有有效执行批次，请重新领取")
    if not payload.attempt_id or payload.attempt_id != attempt.attempt_id:
        raise ConflictError("执行批次不匹配（旧 attempt），拒绝续租")
    if attempt.lease_token and not constant_time_equals(
        payload.lease_token or "", attempt.lease_token
    ):
        raise ConflictError("租约令牌无效，拒绝续租")

    job.last_heartbeat_at = now if hasattr(job, "last_heartbeat_at") else None
    if hasattr(node, "last_heartbeat_at"):
        node.last_heartbeat_at = now
    ap._touch_node(node, now)
    node.updated_at = now

    if job.status in TERMINAL_STATUSES:
        job.updated_at = now
        center.commit()
        return {
            "ok": True,
            "job_id": str(job.id),
            "attempt_id": attempt.attempt_id,
            "status": job.status,
            "upgrade_status": getattr(job, "upgrade_status", "") or "",
            "finished": True,
            "lease_lost": False,
            "cancel_requested": False,
            "server_time": ap._iso(now),
        }

    expired = job.lease_expires_at is not None and job.lease_expires_at < now
    if expired and job.status != UNKNOWN_STATUS:
        ap._mark_unknown(job, now, "Agent 心跳超时，结果待核对")
        ap._sync_instance_safe(center, job, now)
        center.commit()
        raise ConflictError("租约已过期，任务已标记为待核对（unknown），拒绝续租")

    job.lease_expires_at = now + timedelta(seconds=JOB_LEASE_SECONDS)
    if hasattr(job, "last_heartbeat_at"):
        job.last_heartbeat_at = now
    if payload.event_seq:
        ap._set_event_seq(job, max(attempt.event_seq, ap._safe_int(payload.event_seq)))
    marked_unknown = False
    if payload.phase == UNKNOWN_STATUS and job.status != UNKNOWN_STATUS:
        ap._mark_unknown(job, now, "Agent 上报执行结果待核对")
        ap._sync_instance_safe(center, job, now)
        marked_unknown = True
    elif job.status == "leased":
        job.status = "running"
    if payload.agent_version and hasattr(job, "agent_version"):
        job.agent_version = payload.agent_version[:32]
    if payload.protocol_version and hasattr(job, "agent_protocol_version"):
        job.agent_protocol_version = max(0, ap._safe_int(payload.protocol_version))
    job.updated_at = now
    center.commit()
    return {
        "ok": True,
        "job_id": str(job.id),
        "attempt_id": attempt.attempt_id,
        "status": job.status,
        "upgrade_status": getattr(job, "upgrade_status", "") or "",
        "lease_expires_at": ap._iso(job.lease_expires_at),
        "lease_seconds": JOB_LEASE_SECONDS,
        "lease_lost": False,
        "cancel_requested": False,
        "occupied": job.status == UNKNOWN_STATUS,
        "marked_unknown": marked_unknown,
        "server_time": ap._iso(now),
    }


def _validate_event_attempt(job: OperationJob, payload: JobEventIn) -> AttemptState:
    ap = _ap()
    attempt = ap.attempt_state(job)
    provided_attempt = (payload.attempt_id or "").strip()
    if provided_attempt:
        if attempt.attempt_id and provided_attempt != attempt.attempt_id:
            raise ConflictError("旧执行批次的事件被拒绝")
        if not attempt.attempt_id:
            ap._mem_set(job, "attempt_id", "attempt_id", provided_attempt)
            attempt = ap.attempt_state(job)
    elif attempt.attempt_id and not ap._legacy_attempt(job):
        # 过渡兼容：新 Agent 尚未回传 attempt_id 时，仅首次领取可接受
        if ap._safe_int(job.attempts) > 1:
            raise ConflictError("缺少执行批次 attempt_id，且任务已重新领取，拒绝旧事件")
    if (
        payload.lease_token
        and attempt.lease_token
        and not constant_time_equals(payload.lease_token, attempt.lease_token)
    ):
        raise ConflictError("租约令牌无效，拒绝写入事件")
    return attempt


def _event_response(
    job: OperationJob,
    attempt: AttemptState,
    *,
    duplicate: bool = False,
    ignored: bool = False,
    message: str = "",
) -> dict[str, Any]:
    ap = _ap()
    return {
        "ok": True,
        "duplicate": duplicate,
        "ignored": ignored,
        "event_seq": attempt.event_seq,
        "status": job.status,
        "attempt_id": attempt.attempt_id,
        "upgrade_status": getattr(job, "upgrade_status", "") or "",
        "checks_status": getattr(job, "checks_status", "") or "",
        "message": message,
        "server_time": ap._iso(ap._now()),
    }


def job_event(
    center: Session, node: ServerNode, job_id: int, payload: JobEventIn
) -> dict[str, Any]:
    """事件幂等 + 终态 attempt 校验；内容应用复用 ``service.agent_job_event``。"""
    ap = _ap()
    now = ap._now()
    job = _load_job(center, node, job_id, lock=True)
    attempt = _validate_event_attempt(job, payload)
    seq = ap._safe_int(payload.event_seq)
    status = (payload.status or "running").strip()
    if status not in STATUS_VALUES:
        status = "running"

    if seq and seq <= attempt.event_seq:
        return _event_response(job, attempt, duplicate=True)

    if job.status in TERMINAL_STATUSES:
        if status == job.status:
            if seq:
                ap._set_event_seq(job, seq)
                job.updated_at = now
                center.commit()
                attempt = ap.attempt_state(job)
            return _event_response(job, attempt, duplicate=True)
        if status in {"succeeded", "failed", "unknown"}:
            raise ConflictError("任务已处于终态，拒绝冲突结果覆盖")
        return _event_response(job, attempt, duplicate=True, message="任务已终态，忽略执行中事件")

    if job.status == UNKNOWN_STATUS and status not in {"succeeded", "failed", "unknown"}:
        if seq:
            ap._set_event_seq(job, seq)
            center.commit()
            attempt = ap.attempt_state(job)
        return _event_response(job, attempt, ignored=True, message="结果待核对，忽略执行中事件")

    if job.status == "pending" and status in {"succeeded", "failed", "unknown"}:
        raise ConflictError("任务尚未派发，拒绝执行结果")

    ap._touch_node(node, now)
    node.updated_at = now
    try:
        result = ap.service.agent_job_event(center, node, int(job.id), payload)
    except AppError:
        center.rollback()
        raise
    job = center.get(OperationJob, int(job.id))
    attempt = ap.attempt_state(job)
    if seq:
        ap._set_event_seq(job, max(attempt.event_seq, seq))
    if job.status not in TERMINAL_STATUSES and job.status != UNKNOWN_STATUS:
        job.lease_expires_at = now + timedelta(seconds=JOB_LEASE_SECONDS)
        if hasattr(job, "last_heartbeat_at"):
            job.last_heartbeat_at = now
    job.updated_at = now
    center.commit()
    attempt = ap.attempt_state(job)
    data = _event_response(job, attempt)
    if isinstance(result, dict):
        data["duplicate"] = bool(result.get("duplicate"))
        data["upgrade_status"] = result.get("upgrade_status", data["upgrade_status"])
        data["checks_status"] = result.get("checks_status", data["checks_status"])
    return data


def _normalize_local_status(payload: JobReconcileIn) -> str:
    for value in (payload.local_status, payload.status, payload.phase):
        normalized = (value or "").strip().lower()
        if normalized in {"succeeded", "success", "ok", "done", "reconciled"}:
            return "succeeded"
        if normalized in {"failed", "fail", "error"}:
            return "failed"
        if normalized in {"unknown", "lost", "interrupted"}:
            return UNKNOWN_STATUS
        if normalized in {"running", "leased", "reporting"}:
            return "running"
    return ""


def _reconcile_response(
    job: OperationJob | None,
    *,
    known: bool,
    action: str,
    local_status: str = "",
    message: str = "",
    retry_allowed: bool = False,
) -> dict[str, Any]:
    ap = _ap()
    return {
        "ok": True,
        "known": known,
        "job_id": str(job.id) if job is not None else "",
        "action": action,
        "local_status": local_status,
        "server_status": job.status if job is not None else "",
        "attempt_id": ap.attempt_state(job).attempt_id if job is not None else "",
        "attempts": ap._safe_int(job.attempts) if job is not None else 0,
        "upgrade_status": (getattr(job, "upgrade_status", "") or "") if job is not None else "",
        "checks_status": (getattr(job, "checks_status", "") or "") if job is not None else "",
        "lease_expires_at": ap._iso(job.lease_expires_at) if job is not None else None,
        "finished_at": ap._iso(job.finished_at) if job is not None else None,
        "retry_allowed": retry_allowed,
        "message": message,
        "server_time": ap._iso(ap._now()),
    }


def _merge_reconcile_meta(
    center: Session,
    job: OperationJob,
    payload: JobReconcileIn,
    local_status: str,
    now: datetime,
) -> None:
    ap = _ap()
    result = dict(job.result_json) if isinstance(job.result_json, dict) else {}
    result["reconcile"] = {
        "local_status": local_status,
        "phase": payload.phase or "",
        "batch": payload.batch,
        "attempt_id": ap.attempt_state(job).attempt_id,
        "reported_at": ap._iso(now),
        "phases": payload.phases[:100],
    }
    job.result_json = result
    job.updated_at = now


def reconcile_job(
    center: Session, node: ServerNode, job_id: int, payload: JobReconcileIn
) -> dict[str, Any]:
    """节点上报本地执行批次/阶段/结果；只核对标记，不重跑变更。"""
    ap = _ap()
    now = ap._now()
    try:
        job = _load_job(center, node, job_id, lock=True)
    except AppError:
        return _reconcile_response(
            None,
            known=False,
            action="ignored_unknown_task",
            message="中心无此任务记录，请人工核对本地日志后清理占用",
        )

    # 批次/令牌校验：错误 attempt 一律拒绝覆盖
    attempt = ap.attempt_state(job)
    if payload.attempt_id:
        if attempt.attempt_id and payload.attempt_id != attempt.attempt_id:
            center.rollback()
            raise ConflictError("执行批次不匹配，拒绝核对覆盖")
        if not attempt.attempt_id:
            ap._mem_set(job, "attempt_id", "attempt_id", payload.attempt_id)
            attempt = ap.attempt_state(job)
    elif attempt.attempt_id and not ap._legacy_attempt(job):
        center.rollback()
        raise ConflictError("缺少执行批次 attempt_id，拒绝核对")
    if (
        payload.lease_token
        and attempt.lease_token
        and not constant_time_equals(payload.lease_token, attempt.lease_token)
    ):
        center.rollback()
        raise ConflictError("租约令牌无效，拒绝核对")

    local = _normalize_local_status(payload)

    if job.status == "pending":
        center.commit()
        return _reconcile_response(
            job,
            known=True,
            action="not_dispatched",
            local_status=local,
            message="任务尚未派发，不做任何变更或重跑",
        )

    if job.status in TERMINAL_STATUSES:
        center.commit()
        confirmed = local == job.status
        return _reconcile_response(
            job,
            known=True,
            action="already_terminal",
            local_status=local,
            message="任务已是终态且不覆盖" if not confirmed else "本地结果与中心一致",
        )

    if job.status == UNKNOWN_STATUS:
        if local in {"succeeded", "failed"}:
            event = JobEventIn(
                status=local,
                result=payload.result,
                error=payload.error,
                checks=payload.checks,
                attempt_id=payload.attempt_id or attempt.attempt_id,
                lease_token=payload.lease_token,
                event_seq=0,
            )
            ap.service.agent_job_event(center, node, int(job.id), event)
            job = center.get(OperationJob, int(job.id))
            _merge_reconcile_meta(center, job, payload, local, now)
            center.commit()
            return _reconcile_response(
                job,
                known=True,
                action="marked_succeeded" if local == "succeeded" else "marked_failed",
                local_status=local,
                message="按本地执行日志核对并标记终态（未重跑变更）",
            )
        _merge_reconcile_meta(center, job, payload, local, now)
        center.commit()
        return _reconcile_response(
            job,
            known=True,
            action="kept_unknown",
            local_status=local,
            message="本地状态无法确认，继续保持 unknown 占用，等待人工核对",
        )

    # 执行中（leased/running）：本地终态可恢复；否则保持/超时转 unknown
    expired = job.lease_expires_at is not None and job.lease_expires_at < now
    if local in {"succeeded", "failed"}:
        event = JobEventIn(
            status=local,
            result=payload.result,
            error=payload.error,
            checks=payload.checks,
            attempt_id=payload.attempt_id or attempt.attempt_id,
            lease_token=payload.lease_token,
            event_seq=0,
        )
        ap.service.agent_job_event(center, node, int(job.id), event)
        job = center.get(OperationJob, int(job.id))
        _merge_reconcile_meta(center, job, payload, local, now)
        center.commit()
        return _reconcile_response(
            job,
            known=True,
            action="marked_succeeded" if local == "succeeded" else "marked_failed",
            local_status=local,
            message="按本地执行日志恢复终态（未重跑变更）",
        )
    if local == UNKNOWN_STATUS or expired:
        ap._mark_unknown(job, now, payload.error or "对账未确认本地结果，结果待核对")
        ap._sync_instance_safe(center, job, now)
        _merge_reconcile_meta(center, job, payload, local or UNKNOWN_STATUS, now)
        center.commit()
        return _reconcile_response(
            job,
            known=True,
            action="marked_unknown",
            local_status=local or UNKNOWN_STATUS,
            message="租约已过期或本地结果未知，标记 unknown，不自动重跑",
        )
    _merge_reconcile_meta(center, job, payload, local, now)
    center.commit()
    return _reconcile_response(
        job,
        known=True,
        action="continue_execution",
        local_status=local,
        message="本地仍在执行，继续按心跳续租；中心不会重派任务",
    )
