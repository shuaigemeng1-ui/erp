"""发布版本清单与升级校验领域服务（运维任务执行已拆分至 operation_service）。"""

from __future__ import annotations

import logging
from typing import Any

from app.core.errors import AppError, ConflictError, ErrorCode
from app.modules.ops import repository as ops_repo
from app.modules.ops.instance_service import _iso, _now, _safe_int
from app.modules.ops.models_center import ReleaseVersion, ServerNode, TenantInstance
from app.modules.ops.operation_service import (
    AGENT_LEASE_MINUTES,
    TERMINAL_JOB_STATUSES,
    UPGRADE_JOB_TYPES,
    agent_job_event,
    append_agent_job_events,
    claim_agent_job,
    create_operation,
    get_operation,
    heartbeat_agent_job,
    ingest_agent_heartbeat,
    list_operations,
    mark_stale_operations,
    poll_agent_job,
    reconcile_agent_jobs,
    record_upgrade_checks,
    retry_operation,
)
from app.modules.ops.operation_service import (
    _apply_backup_job_result as _apply_backup_job_result,
)
from app.modules.ops.operation_service import (
    _apply_job_event as _apply_job_event,
)
from app.modules.ops.operation_service import (
    _operation_payload as _operation_payload,
)
from app.modules.ops.operation_service import (
    _sync_instance_after_job as _sync_instance_after_job,
)
from app.modules.ops.operation_service import (
    _validate_job_lease as _validate_job_lease,
)
from app.modules.ops.schemas import COMMIT_SHA_RE, UPGRADE_STATUSES

logger = logging.getLogger("ventasync.ops")

# 升级校验项：数据库版本 / 服务就绪 / 业务只读
UPGRADE_CHECK_NAMES = ("db_version", "readiness", "business_readonly")


def is_full_commit(value: str | None) -> bool:
    """是否为完整 Git 提交号（40 或 64 位十六进制）。"""
    return bool(COMMIT_SHA_RE.fullmatch((value or "").strip()))


def _check_ok(value: Any) -> bool:
    """校验项布尔值归一化：兼容 true/false、"succeeded"/"failed" 等写法。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"failed", "fail", "false", "error", "err", "0", "no", "down"}:
            return False
        if normalized in {"succeeded", "success", "ok", "passed", "pass", "true", "1", "yes", "up"}:
            return True
        return bool(normalized)
    return bool(value)


def normalize_upgrade_checks(raw: Any) -> list[dict[str, Any]]:
    """把 Agent 上报的校验结果规范化为 [{name, ok, value, message}]。"""
    items: list[dict[str, Any]] = []
    if isinstance(raw, dict):
        for name, value in raw.items():
            if isinstance(value, dict):
                ok = _check_ok(value.get("ok", value.get("passed", False)))
                item_value = str(value.get("value", "") or "")[:64]
                message = str(value.get("message", "") or "")[:200]
            else:
                ok = _check_ok(value)
                item_value = str(value)[:64] if not isinstance(value, bool) else ""
                message = ""
            items.append({"name": str(name)[:32], "ok": ok, "value": item_value, "message": message})
    elif isinstance(raw, list):
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or entry.get("key") or "").strip()
            if not name:
                continue
            items.append(
                {
                    "name": name[:32],
                    "ok": _check_ok(entry.get("ok", False)),
                    "value": str(entry.get("value", "") or "")[:64],
                    "message": str(entry.get("message", "") or "")[:200],
                }
            )
    return items


def evaluate_upgrade_checks(checks: list[dict[str, Any]] | None) -> str:
    """校验结论：passed / failed / partial / missing。"""
    items = checks or []
    if not items:
        return "missing"
    required = [item for item in items if item["name"] in UPGRADE_CHECK_NAMES]
    if not required:
        return "failed" if any(not item["ok"] for item in items) else "partial"
    if any(not item["ok"] for item in required):
        return "failed"
    missing = [name for name in UPGRADE_CHECK_NAMES if not any(item["name"] == name for item in required)]
    return "partial" if missing else "passed"


def failed_check_names(checks: list[dict[str, Any]] | None) -> list[str]:
    return [item["name"] for item in (checks or []) if not item["ok"]]


def upgrade_phase_from_step(step_name: str) -> str | None:
    """把 Agent 步骤名映射为升级阶段（新协议英文阶段名 + 旧 Agent 中文步骤名）。"""
    name = (step_name or "").strip()
    if name in UPGRADE_STATUSES:
        return name if name not in TERMINAL_JOB_STATUSES else None
    if any(keyword in name for keyword in ("构建", "准备版本")):
        return "building"
    if "启动服务" in name:
        return "maintenance"
    if any(keyword in name for keyword in ("就绪", "切换当前版本", "数据库迁移")):
        return "verifying"
    if "迁移" in name:
        return "migrating"
    return None


def _release_payload(row) -> dict[str, Any]:
    """发布版本响应结构（旧记录新字段返回空值/默认值，不会报错）。"""
    commit_sha = (row.commit_sha or "").strip().lower()
    return {
        "id": str(row.id),
        "version": row.version,
        "image_tag": row.image_tag or "",
        "image_digest": row.image_digest or "",
        "status": row.status,
        "commit_sha": commit_sha,
        "build_config_summary": row.build_config_summary or "",
        "min_agent_protocol": _safe_int(row.min_agent_protocol),
        "center_db_version": row.center_db_version or "",
        "tenant_db_version": row.tenant_db_version or "",
        "rollback_compatible": bool(row.rollback_compatible),
        "build_status": row.build_status or "built",
        "notes": row.notes or "",
        "created_at": _iso(row.created_at),
    }


def list_releases(center) -> list[dict[str, Any]]:
    return [_release_payload(row) for row in ops_repo.list_releases(center)]


def get_release_by_version(center, version: str):
    """按版本号读取发布版本记录（不存在返回 None）。"""
    normalized = (version or "").strip()
    if not normalized:
        return None
    return ops_repo.get_release_by_version(center, normalized)


def ensure_release(
    center,
    version: str,
    *,
    image_tag: str = "",
    notes: str = "",
    commit_sha: str = "",
    build_config_summary: str = "",
    min_agent_protocol: int = 0,
    center_db_version: str = "",
    tenant_db_version: str = "",
    rollback_compatible: bool = False,
    build_status: str = "built",
) -> bool:
    """按当前构建版本自动登记/补齐发布版本（启动时调用）。"""
    version = (version or "").strip()
    if not version:
        return False
    commit_sha = (commit_sha or "").strip().lower()
    existing = get_release_by_version(center, version)
    if existing is not None:
        changed = False
        if commit_sha and existing.commit_sha != commit_sha:
            existing.commit_sha = commit_sha
            changed = True
        for field, value in (
            ("build_config_summary", build_config_summary),
            ("center_db_version", center_db_version),
            ("tenant_db_version", tenant_db_version),
        ):
            if value and getattr(existing, field) != value:
                setattr(existing, field, value)
                changed = True
        if min_agent_protocol and existing.min_agent_protocol != min_agent_protocol:
            existing.min_agent_protocol = min_agent_protocol
            changed = True
        if build_status and existing.build_status != build_status:
            existing.build_status = build_status
            changed = True
        if rollback_compatible and not existing.rollback_compatible:
            existing.rollback_compatible = True
            changed = True
        if changed:
            center.add(existing)
            center.commit()
        return False
    row = ReleaseVersion(
        version=version,
        image_tag=image_tag or version,
        image_digest="",
        status="active",
        commit_sha=commit_sha,
        build_config_summary=build_config_summary,
        min_agent_protocol=min_agent_protocol,
        center_db_version=center_db_version,
        tenant_db_version=tenant_db_version,
        rollback_compatible=rollback_compatible,
        build_status=build_status or "built",
        notes=notes or f"自动登记：当前部署版本 {version}",
        created_by=None,
    )
    center.add(row)
    center.commit()
    return True


def create_release(center, payload, *, actor_user_id: int) -> dict[str, Any]:
    """登记发布版本：只接受完整 Git commit（40/64 hex），并写平台审计。"""
    from app.shared.platform_audit import record_platform_audit

    commit_sha = (payload.commit_sha or "").strip().lower()
    if not is_full_commit(commit_sha):
        raise AppError(
            ErrorCode.VALIDATION_ERROR, "commit_sha 必须是完整的 40 或 64 位十六进制 Git 提交号"
        )
    if get_release_by_version(center, payload.version) is not None:
        raise ConflictError("版本号已存在")
    row = ReleaseVersion(
        version=payload.version,
        image_tag=payload.image_tag,
        image_digest=payload.image_digest,
        status=payload.status,
        commit_sha=commit_sha,
        build_config_summary=payload.build_config_summary,
        min_agent_protocol=_safe_int(payload.min_agent_protocol),
        center_db_version=payload.center_db_version,
        tenant_db_version=payload.tenant_db_version,
        rollback_compatible=bool(payload.rollback_compatible),
        build_status=payload.build_status,
        notes=payload.notes,
        created_by=actor_user_id,
    )
    center.add(row)
    center.flush()
    record_platform_audit(
        center,
        actor_user_id=actor_user_id,
        action="release.create",
        resource_type="release_version",
        resource_id=row.id,
        summary=f"登记发布版本：{row.version}",
        payload={
            "version": row.version,
            "commit_sha": commit_sha,
            "build_status": row.build_status,
            "center_db_version": row.center_db_version,
            "tenant_db_version": row.tenant_db_version,
        },
    )
    center.commit()
    return _release_payload(row)


def update_release(center, release_id: int, payload, *, actor_user_id: int) -> dict[str, Any]:
    """更新发布版本（局部更新）：回填旧版本的完整 commit 与构建/数据库目标信息。"""
    from app.shared.platform_audit import record_platform_audit

    row = ops_repo.get_release(center, int(release_id))
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, "发布版本不存在")

    changes: list[str] = []
    commit_sha = (payload.commit_sha or "").strip().lower() if payload.commit_sha is not None else None
    if commit_sha is not None:
        if not is_full_commit(commit_sha):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "commit_sha 必须是完整的 40 或 64 位十六进制 Git 提交号",
            )
        if row.commit_sha != commit_sha:
            row.commit_sha = commit_sha
            changes.append("commit_sha")
    if payload.build_config_summary is not None and row.build_config_summary != payload.build_config_summary:
        row.build_config_summary = payload.build_config_summary
        changes.append("build_config_summary")
    if payload.min_agent_protocol is not None and _safe_int(row.min_agent_protocol) != _safe_int(
        payload.min_agent_protocol
    ):
        row.min_agent_protocol = _safe_int(payload.min_agent_protocol)
        changes.append("min_agent_protocol")
    if payload.center_db_version is not None and row.center_db_version != payload.center_db_version:
        row.center_db_version = payload.center_db_version
        changes.append("center_db_version")
    if payload.tenant_db_version is not None and row.tenant_db_version != payload.tenant_db_version:
        row.tenant_db_version = payload.tenant_db_version
        changes.append("tenant_db_version")
    if payload.rollback_compatible is not None and bool(row.rollback_compatible) != bool(
        payload.rollback_compatible
    ):
        row.rollback_compatible = bool(payload.rollback_compatible)
        changes.append("rollback_compatible")
    if payload.build_status is not None and row.build_status != payload.build_status:
        row.build_status = payload.build_status
        changes.append("build_status")
    if payload.status is not None and row.status != payload.status:
        row.status = payload.status
        changes.append("status")
    if payload.notes is not None and row.notes != payload.notes:
        row.notes = payload.notes
        changes.append("notes")

    if not changes:
        return _release_payload(row)
    row.updated_at = _now()
    center.add(row)
    center.flush()
    record_platform_audit(
        center,
        actor_user_id=actor_user_id,
        action="release.update",
        resource_type="release_version",
        resource_id=row.id,
        summary=f"更新发布版本：{row.version}",
        payload={"version": row.version, "fields": changes, "commit_sha": row.commit_sha},
    )
    center.commit()
    return _release_payload(row)


def validate_upgrade_target(
    center, instance: TenantInstance, node: ServerNode | None, target_version: str
):
    """校验升级目标版本：已登记、commit 完整、未退役、Agent 协议满足最低要求。"""
    del instance
    version = (target_version or "").strip()
    if not version:
        raise AppError(ErrorCode.VALIDATION_ERROR, "升级任务必须指定目标版本")
    release = get_release_by_version(center, version)
    if release is None:
        raise AppError(ErrorCode.VALIDATION_ERROR, f"目标版本未登记：{version}")
    if not is_full_commit(release.commit_sha):
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"目标版本 {version} 未登记完整 Git 提交号，禁止升级",
        )
    if release.status == "retired":
        raise AppError(ErrorCode.VALIDATION_ERROR, f"目标版本 {version} 已退役，禁止升级")
    if (release.build_status or "").strip() != "verified":
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"目标版本 {version} 构建状态不是 verified，禁止升级",
        )
    node_protocol = _safe_int(node.protocol_version) if node is not None else 0
    required_protocol = _safe_int(release.min_agent_protocol)
    if required_protocol and node_protocol and node_protocol < required_protocol:
        raise ConflictError(
            f"节点 Agent 协议版本 {node_protocol} 低于目标版本要求 {required_protocol}，请先升级 Agent"
        )
    return release


__all__ = [
    "AGENT_LEASE_MINUTES",
    "TERMINAL_JOB_STATUSES",
    "UPGRADE_CHECK_NAMES",
    "UPGRADE_JOB_TYPES",
    "_apply_job_event",
    "_check_ok",
    "_operation_payload",
    "_release_payload",
    "_sync_instance_after_job",
    "_validate_job_lease",
    "agent_job_event",
    "append_agent_job_events",
    "claim_agent_job",
    "create_operation",
    "create_release",
    "ensure_release",
    "evaluate_upgrade_checks",
    "failed_check_names",
    "get_operation",
    "get_release_by_version",
    "heartbeat_agent_job",
    "ingest_agent_heartbeat",
    "is_full_commit",
    "list_operations",
    "list_releases",
    "mark_stale_operations",
    "normalize_upgrade_checks",
    "poll_agent_job",
    "reconcile_agent_jobs",
    "record_upgrade_checks",
    "retry_operation",
    "update_release",
    "upgrade_phase_from_step",
    "validate_upgrade_target",
]
