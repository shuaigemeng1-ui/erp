"""Agent 2 可靠执行协议服务端实现（节点 Bearer 认证，不走用户会话）。

协议实现已按领域拆分至：
* :mod:`app.modules.ops.agent_schemas`：协议常量与请求模型
* :mod:`app.modules.ops.agent_job_protocol`：任务租约、心跳、事件与对账恢复
* :mod:`app.modules.ops.agent_telemetry_protocol`：单条/批量遥测去重入库
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError, ErrorCode
from app.db.base import utcnow
from app.modules.ops import service
from app.modules.ops.agent_job_protocol import (
    _blocked_job_view as _blocked_job_view,
)
from app.modules.ops.agent_job_protocol import (
    _empty_poll as _empty_poll,
)
from app.modules.ops.agent_job_protocol import (
    _event_response as _event_response,
)
from app.modules.ops.agent_job_protocol import (
    _job_view as _job_view,
)
from app.modules.ops.agent_job_protocol import (
    _lease_job as _lease_job,
)
from app.modules.ops.agent_job_protocol import (
    _load_job as _load_job,
)
from app.modules.ops.agent_job_protocol import (
    _merge_reconcile_meta as _merge_reconcile_meta,
)
from app.modules.ops.agent_job_protocol import (
    _normalize_local_status as _normalize_local_status,
)
from app.modules.ops.agent_job_protocol import (
    _reconcile_response as _reconcile_response,
)
from app.modules.ops.agent_job_protocol import (
    _validate_event_attempt as _validate_event_attempt,
)
from app.modules.ops.agent_job_protocol import (
    job_event,
    job_heartbeat,
    poll_job,
    reconcile_job,
)
from app.modules.ops.agent_schemas import (
    _ATTEMPT_PAYLOAD_KEY as _ATTEMPT_PAYLOAD_KEY,
)
from app.modules.ops.agent_schemas import (
    _PROTOCOL_STATE_KEY as _PROTOCOL_STATE_KEY,
)
from app.modules.ops.agent_schemas import (
    HEARTBEAT_INTERVAL_SECONDS as HEARTBEAT_INTERVAL_SECONDS,
)
from app.modules.ops.agent_schemas import (
    JOB_LEASE_SECONDS,
    MAX_TELEMETRY_BATCH,
    MIN_MUTATION_PROTOCOL,
    MUTATION_JOB_TYPES,
    PROTOCOL_VERSION,
    READONLY_JOB_TYPES,
    TELEMETRY_INTERVAL_SECONDS,
    UNKNOWN_STATUS,
    AttemptState,
    JobEventIn,
    JobHeartbeatIn,
    JobPollIn,
    JobReconcileIn,
    NodeHeartbeatIn,
    TelemetrySampleIn,
)
from app.modules.ops.agent_schemas import (
    JOB_POLL_INTERVAL_SECONDS as JOB_POLL_INTERVAL_SECONDS,
)
from app.modules.ops.agent_schemas import (
    STATUS_ACTIVE as STATUS_ACTIVE,
)
from app.modules.ops.agent_schemas import (
    STATUS_VALUES as STATUS_VALUES,
)
from app.modules.ops.agent_schemas import (
    TERMINAL_STATUSES as TERMINAL_STATUSES,
)
from app.modules.ops.agent_schemas import (
    AgentTelemetryPayload as AgentTelemetryPayload,
)
from app.modules.ops.agent_telemetry_protocol import (
    _absorb_versions_from_sample as _absorb_versions_from_sample,
)
from app.modules.ops.agent_telemetry_protocol import (
    _extract_samples as _extract_samples,
)
from app.modules.ops.agent_telemetry_protocol import (
    _ingest_single as _ingest_single,
)
from app.modules.ops.agent_telemetry_protocol import (
    _invalid_result as _invalid_result,
)
from app.modules.ops.agent_telemetry_protocol import (
    _is_duplicate_sample as _is_duplicate_sample,
)
from app.modules.ops.agent_telemetry_protocol import (
    _record_sample_seq as _record_sample_seq,
)
from app.modules.ops.agent_telemetry_protocol import (
    _telemetry_state as _telemetry_state,
)
from app.modules.ops.agent_telemetry_protocol import (
    ingest_telemetry,
)
from app.modules.ops.models_center import OperationJob, ServerNode, TenantInstance

logger = logging.getLogger(__name__)


def _now() -> datetime:
    return utcnow()


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.replace(tzinfo=None).isoformat() + "Z"


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------- 认证
def authenticate_node(center: Session, token: str) -> ServerNode:
    """节点 Bearer 令牌认证；失败统一 401，不泄露节点是否存在。"""
    normalized = (token or "").strip()
    if not normalized:
        raise AppError(ErrorCode.AUTH_SESSION_REQUIRED, "节点令牌无效")
    finder = getattr(service, "find_node_by_token", None)
    if callable(finder):
        node = finder(center, normalized)
    else:
        node = center.execute(
            select(ServerNode).where(ServerNode.token_hash == service.hash_token(normalized))
        ).scalar_one_or_none()
    if node is None:
        raise AppError(ErrorCode.AUTH_SESSION_REQUIRED, "节点令牌无效")
    return node


# --------------------------------------------------------------------------- 节点协议状态（metadata_json）
def _metadata(node: ServerNode) -> dict[str, Any]:
    return dict(node.metadata_json) if isinstance(node.metadata_json, dict) else {}


def protocol_state(node: ServerNode) -> dict[str, Any]:
    state = _metadata(node).get(_PROTOCOL_STATE_KEY)
    return dict(state) if isinstance(state, dict) else {}


def _save_protocol_state(node: ServerNode, state: dict[str, Any]) -> None:
    metadata = _metadata(node)
    metadata[_PROTOCOL_STATE_KEY] = state
    node.metadata_json = metadata


def _node_protocol(node: ServerNode) -> int:
    value = getattr(node, "protocol_version", 0) or 0
    if value:
        return max(0, _safe_int(value))
    return max(0, _safe_int(protocol_state(node).get("protocol_version")))


def _set_node_protocol(node: ServerNode, value: int, state: dict[str, Any]) -> None:
    protocol = max(0, _safe_int(value))
    if hasattr(node, "protocol_version"):
        node.protocol_version = protocol
    else:  # 并行开发期回退：不修改模型
        state["protocol_version"] = protocol


def _node_capabilities(node: ServerNode) -> list[str]:
    value = getattr(node, "capabilities_json", None)
    if isinstance(value, list):
        return [str(item) for item in value]
    state = protocol_state(node).get("capabilities")
    return [str(item) for item in state] if isinstance(state, list) else []


def _set_node_capabilities(node: ServerNode, capabilities: list[str]) -> None:
    cleaned = [str(item)[:64] for item in capabilities][:64]
    if hasattr(node, "capabilities_json"):
        node.capabilities_json = cleaned
    else:
        state = protocol_state(node)
        state["capabilities"] = cleaned
        _save_protocol_state(node, state)


def _touch_node(node: ServerNode, now: datetime) -> None:
    node.status = "online"
    node.last_seen_at = now
    if hasattr(node, "last_heartbeat_at"):
        node.last_heartbeat_at = now


# --------------------------------------------------------------------------- 任务批次状态
def _job_payload(job: OperationJob) -> dict[str, Any]:
    return dict(job.payload_json) if isinstance(job.payload_json, dict) else {}


def _attempt_fallback(job: OperationJob) -> dict[str, Any]:
    value = _job_payload(job).get(_ATTEMPT_PAYLOAD_KEY)
    return dict(value) if isinstance(value, dict) else {}


def _mem_get(job: OperationJob, column: str, key: str) -> Any:
    value = getattr(job, column, None)
    if value not in (None, ""):
        return value
    return _attempt_fallback(job).get(key)


def _mem_set(job: OperationJob, column: str, key: str, value: Any) -> None:
    if hasattr(job, column):
        setattr(job, column, value)
        return
    payload = _job_payload(job)
    state = dict(payload.get(_ATTEMPT_PAYLOAD_KEY) or {})
    state[key] = value
    payload[_ATTEMPT_PAYLOAD_KEY] = state
    job.payload_json = payload


def attempt_state(job: OperationJob) -> AttemptState:
    return AttemptState(
        attempt_id=str(_mem_get(job, "attempt_id", "attempt_id") or ""),
        lease_token=str(_mem_get(job, "lease_token", "lease_token") or ""),
        event_seq=_safe_int(_mem_get(job, "event_seq", "event_seq")),
        protocol_version=_safe_int(
            getattr(job, "agent_protocol_version", 0)
            or _attempt_fallback(job).get("protocol_version")
        ),
    )


def _set_attempt(job: OperationJob, *, attempt_id: str, lease_token: str, protocol: int) -> None:
    _mem_set(job, "attempt_id", "attempt_id", attempt_id)
    _mem_set(job, "lease_token", "lease_token", lease_token)
    _mem_set(job, "event_seq", "event_seq", 0)
    if hasattr(job, "agent_protocol_version"):
        job.agent_protocol_version = max(0, _safe_int(protocol))
    else:
        _mem_set(job, "agent_protocol_version", "protocol_version", max(0, _safe_int(protocol)))


def _set_event_seq(job: OperationJob, seq: int) -> None:
    _mem_set(job, "event_seq", "event_seq", max(0, _safe_int(seq)))


def _job_protocol(job: OperationJob) -> int:
    value = getattr(job, "agent_protocol_version", 0)
    if value:
        return _safe_int(value)
    return _safe_int(_attempt_fallback(job).get("protocol_version"))


def _legacy_attempt(job: OperationJob) -> bool:
    """旧协议租约（或迁移前领取的租约）：允许不带 attempt 的旧 Agent 事件。"""
    return _job_protocol(job) < MIN_MUTATION_PROTOCOL


def _agent_payload(job: OperationJob) -> dict[str, Any]:
    payload = _job_payload(job)
    payload.pop(_ATTEMPT_PAYLOAD_KEY, None)
    return payload


def _mark_unknown(job: OperationJob, now: datetime, error: str) -> None:
    job.status = UNKNOWN_STATUS
    job.error = (error or "执行结果待核对")[:500]
    job.finished_at = now
    job.updated_at = now
    if hasattr(job, "upgrade_status") and job.job_type in {"deploy", "upgrade"}:
        try:
            job.upgrade_status = "unknown"
        except Exception:  # pragma: no cover - 字段不存在时忽略
            pass


def _sync_instance_safe(center: Session, job: OperationJob, now: datetime) -> None:
    """升级任务状态回写实例展示字段；依赖 task-16 service 时做防御调用。"""
    sync = getattr(service, "_sync_instance_after_job", None)
    if callable(sync):
        try:
            sync(center, job, now)
            return
        except Exception:  # pragma: no cover - 并行开发期字段未齐时忽略
            logger.debug("同步实例升级状态失败", exc_info=True)
    if job.job_type not in {"deploy", "upgrade"}:
        return
    instance = center.get(TenantInstance, int(job.instance_id))
    if instance is None:
        return
    for field in ("upgrade_status", "actual_version", "db_version", "agent_version"):
        if hasattr(job, field) and hasattr(instance, field):
            value = getattr(job, field)
            if value:
                setattr(instance, field, value)
    instance.updated_at = now


# --------------------------------------------------------------------------- 协议要求
def min_protocol_for_mutation(center: Session, target_version: str = "") -> int:
    """变更任务最低协议：协议常量与目标发布版本 ``min_agent_protocol`` 取较大值。"""
    required = MIN_MUTATION_PROTOCOL
    try:
        release: Any = None
        if target_version and hasattr(service, "get_release_by_version"):
            release = service.get_release_by_version(center, target_version)
        elif hasattr(service, "list_releases"):
            releases = service.list_releases(center) or []
            release = releases[0] if releases else None
        if isinstance(release, dict):
            required = max(required, _safe_int(release.get("min_agent_protocol")))
        elif release is not None:
            required = max(required, _safe_int(getattr(release, "min_agent_protocol", 0)))
    except Exception:  # noqa: BLE001 - 迁移未落地/表不存在时按协议常量
        logger.debug("读取发布版本最低协议失败，使用默认 %s", required)
    return required


def _job_min_protocol(center: Session, job: OperationJob) -> int:
    if job.job_type in READONLY_JOB_TYPES:
        return 0
    return min_protocol_for_mutation(center, str(job.target_version or ""))


def _mutation_allowed(center: Session, node: ServerNode, target_version: str = "") -> bool:
    return _node_protocol(node) >= min_protocol_for_mutation(center, target_version)


# --------------------------------------------------------------------------- 节点心跳
def node_heartbeat(center: Session, node: ServerNode, payload: NodeHeartbeatIn) -> dict[str, Any]:
    """更新节点心跳/版本/能力，返回服务端协议要求与升级提示。"""
    now = _now()
    required = min_protocol_for_mutation(center)
    state = protocol_state(node)
    previous_protocol = _node_protocol(node)
    boot_id = payload.boot_id or str(state.get("boot_id") or "")
    seq = _safe_int(payload.seq)
    stale = bool(
        boot_id
        and boot_id == str(state.get("boot_id") or "")
        and seq
        and seq <= _safe_int(state.get("heartbeat_seq"))
    )
    if stale:
        # 乱序/重放心跳：只刷新在线状态，不允许旧值覆盖新版本信息
        _touch_node(node, now)
        node.updated_at = now
        center.commit()
    else:
        if payload.hostname:
            node.hostname = payload.hostname[:255]
        if payload.agent_version:
            node.agent_version = payload.agent_version[:32]
        if payload.app_version:
            node.app_version = payload.app_version[:64]
        for field, value in (
            ("executor_version", payload.executor_version),
            ("db_version", payload.db_version),
        ):
            if value and hasattr(node, field):
                setattr(node, field, value[:64])
        _set_node_protocol(node, payload.protocol_version, state)
        if "capabilities" in payload.model_fields_set:
            _set_node_capabilities(node, payload.capabilities)
        if boot_id:
            state["boot_id"] = boot_id[:64]
        if seq:
            state["heartbeat_seq"] = seq
        if payload.role:
            state["role"] = payload.role[:32]
        state["updated_at"] = _iso(now)
        _save_protocol_state(node, state)
        _touch_node(node, now)
        node.updated_at = now
        instance = center.get(TenantInstance, int(node.instance_id))
        if instance is not None:
            if payload.app_version and hasattr(instance, "actual_version"):
                instance.actual_version = payload.app_version[:64]
            if payload.app_version:
                instance.app_version = payload.app_version[:64]
            if payload.db_version and hasattr(instance, "db_version"):
                instance.db_version = payload.db_version[:64]
            if payload.agent_version and hasattr(instance, "agent_version"):
                instance.agent_version = payload.agent_version[:32]
            if payload.executor_version and hasattr(instance, "executor_version"):
                instance.executor_version = payload.executor_version[:32]
            instance.updated_at = now
            center.add(instance)
        center.commit()

    protocol = _node_protocol(node)
    upgrade_required = protocol < required
    return {
        "ok": True,
        "node_id": str(node.id),
        "server_time": _iso(now),
        "protocol_version": PROTOCOL_VERSION,
        "node_protocol_version": protocol,
        "previous_protocol_version": previous_protocol,
        "min_protocol_version": required,
        "min_agent_protocol": required,
        "mutation_allowed": not upgrade_required,
        "upgrade_required": upgrade_required,
        "heartbeat_seconds": HEARTBEAT_INTERVAL_SECONDS,
        "job_lease_seconds": JOB_LEASE_SECONDS,
        "job_poll_seconds": JOB_POLL_INTERVAL_SECONDS,
        "telemetry_seconds": TELEMETRY_INTERVAL_SECONDS,
        "boot_id": str(state.get("boot_id") or ""),
        "seq_ack": _safe_int(state.get("heartbeat_seq")),
        "stale": stale,
        "capabilities": _node_capabilities(node),
        "agent_version": node.agent_version,
        "executor_version": getattr(node, "executor_version", ""),
        "server_role": "center",
    }


__all__ = [
    "PROTOCOL_VERSION",
    "MIN_MUTATION_PROTOCOL",
    "JOB_LEASE_SECONDS",
    "MAX_TELEMETRY_BATCH",
    "READONLY_JOB_TYPES",
    "MUTATION_JOB_TYPES",
    "NodeHeartbeatIn",
    "JobPollIn",
    "JobHeartbeatIn",
    "JobEventIn",
    "JobReconcileIn",
    "TelemetrySampleIn",
    "authenticate_node",
    "min_protocol_for_mutation",
    "node_heartbeat",
    "poll_job",
    "job_heartbeat",
    "job_event",
    "reconcile_job",
    "ingest_telemetry",
]
