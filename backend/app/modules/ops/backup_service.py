"""备份记录查询、清单上报、恢复演练与过期告警领域服务。"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from typing import Any

from app.core.errors import AppError, ConflictError, ErrorCode
from app.modules.ops import repository as ops_repo
from app.modules.ops.instance_service import _iso, _now
from app.modules.ops.models_center import BackupRecord
from app.modules.ops.node_service import ALERT_BACKUP, _resolve_alerts, _upsert_alert

logger = logging.getLogger("ventasync.ops")

BACKUP_TRIGGERS = ("manual", "scheduled", "pre_upgrade")
BACKUP_LOCAL_STATUSES = ("pending", "generated", "verified", "failed")
BACKUP_OFFSITE_STATUSES = ("pending", "uploaded", "failed", "skipped")
BACKUP_RESTORE_STATUSES = ("not_tested", "verified", "failed")
BACKUP_DEFAULT_RETENTION_DAYS = 30
BACKUP_KEY_RE = re.compile(r"BACKUP_KEY=(\S+)")
BACKUP_SIZE_RE = re.compile(r"BACKUP_SIZE=(\d+)")
BACKUP_DIR_RE = re.compile(r"BACKUP_DIR=(\S+)")
BACKUP_CHECKSUM_RE = re.compile(r"^(?:sha256:)?([0-9a-fA-F]{64})$")


def _backup_stage(
    name: str, status: str, *, message: str = "", at: datetime | None = None
) -> dict[str, Any]:
    """构造一条阶段流水记录（生成/校验/上传/恢复），用于页面与验收追踪。"""
    return {
        "name": str(name)[:32],
        "status": str(status)[:16],
        "message": str(message or "")[:300],
        "at": _iso(at or _now()),
    }


def _merge_stages(existing: Any, *new_stages: dict[str, Any]) -> list[dict[str, Any]]:
    """合并阶段流水：同名阶段只保留最后一条，其余按时间顺序追加。"""
    stages: list[dict[str, Any]] = []
    if isinstance(existing, list):
        stages = [dict(item) for item in existing if isinstance(item, dict)]
    for stage in new_stages:
        name = stage.get("name")
        stages = [item for item in stages if item.get("name") != name]
        stages.append(dict(stage))
    return stages


def _backup_payload(row: Any) -> dict[str, Any]:
    """备份记录输出：本地生成 / 校验 / 异地 / 恢复验证四类状态（批次3契约字段）。"""
    return {
        "id": str(row.id),
        "instance_id": str(row.instance_id),
        "node_id": str(row.node_id) if row.node_id else None,
        "job_id": str(row.job_id) if row.job_id else None,
        "status": row.status,
        "trigger": row.trigger,
        "storage_key": row.storage_key,
        "local_path": row.local_path,
        "size_bytes": int(row.size_bytes or 0),
        "started_at": _iso(row.started_at),
        "finished_at": _iso(row.finished_at),
        "retention_until": _iso(row.retention_until),
        "local_status": row.local_status,
        "verified_at": _iso(row.verified_at),
        "checksum_status": row.checksum_status,
        "checksum": row.checksum,
        "offsite_status": row.offsite_status,
        "offsite_key": row.offsite_key,
        "offsite_bucket": row.offsite_bucket,
        "encryption": row.encryption,
        "restore_status": row.restore_status,
        "restore_verified_at": _iso(row.restore_verified_at),
        "restore_notes": row.restore_notes,
        "failure_reason": row.failure_reason or row.error,
        "stages": row.stages or [],
        "manifest": row.manifest_json or {},
        "error": row.error,
    }


def list_backups(
    center, *, instance_id: int | None = None, page: int = 1, page_size: int = 20
) -> dict[str, Any]:
    rows, total = ops_repo.list_backups_page(
        center, instance_id=instance_id, page=page, page_size=page_size
    )
    return {
        "items": [_backup_payload(r) for r in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


def normalize_backup_checksum(value: Any) -> str:
    """统一校验值格式为 ``sha256:<hex>``；无法识别时原样截断保存（便于人工核对）。"""
    raw = str(value or "").strip()
    if not raw:
        return ""
    match = BACKUP_CHECKSUM_RE.match(raw)
    if match:
        return f"sha256:{match.group(1).lower()}"
    return raw[:128]


def _backup_manifest_run_id(row: Any) -> str:
    """读取记录关联的 run_id：优先 manifest_json，其次本地目录/存储键的最后一段。"""
    manifest = row.manifest_json if isinstance(row.manifest_json, dict) else {}
    run_id = str((manifest or {}).get("run_id") or "").strip()
    if run_id:
        return "/".join(run_id.split("/")[-1:]) if "/" in run_id else run_id
    for candidate in (row.local_path, row.storage_key):
        raw = str(candidate or "").strip().rstrip("/\\")
        if raw:
            return raw.replace("\\", "/").split("/")[-1]
    return ""


def _normalized_row_local_path(row: Any) -> str:
    return str(row.local_path or "").strip().rstrip("/\\")


def _storage_matches_run_id(row: Any, run_id: str) -> bool:
    """旧版 Agent 备份记录只写 storage_key（可能是 ``db:<stamp>`` 或备份目录），按后缀关联。"""
    wanted = str(run_id or "").strip()
    storage = str(row.storage_key or "").strip().rstrip("/\\")
    if not wanted or not storage:
        return False
    return (
        storage == wanted
        or storage.endswith("/" + wanted)
        or storage.endswith(":" + wanted)
        or storage.endswith("_" + wanted)
    )


def _backup_row_matches(
    row: Any,
    *,
    run_id: str = "",
    local_path: str = "",
    checksum: str = "",
) -> bool:
    """精确匹配：给出的条件必须全部满足（run_id/local_path/checksum 至少一个）。"""
    wanted_checksum = normalize_backup_checksum(checksum)
    if local_path:
        wanted = str(local_path).strip().rstrip("/\\")
        storage = str(row.storage_key or "").strip().rstrip("/\\")
        if _normalized_row_local_path(row) != wanted and storage != wanted:
            return False
    if run_id and not (
        _backup_manifest_run_id(row) == str(run_id).strip()
        or _storage_matches_run_id(row, run_id)
    ):
        return False
    if wanted_checksum:
        row_checksum = normalize_backup_checksum(row.checksum)
        if not row_checksum or row_checksum != wanted_checksum:
            return False
    return True


def find_backup_records(
    center,
    *,
    instance_id: int | None = None,
    run_id: str = "",
    local_path: str = "",
    checksum: str = "",
    limit: int = 500,
) -> list[dict[str, Any]]:
    """按 run_id / local_path / checksum 查找备份记录（全部条件同时满足）。

    扫描最近 ``limit`` 条记录后在 Python 侧比对，兼容旧记录（local_path/checksum 为空）
    与不同数据库（MySQL/SQLite 测试）的 JSON 取值差异；按 id 倒序返回。
    """
    if not any((str(run_id or "").strip(), str(local_path or "").strip(), str(checksum or "").strip())):
        raise AppError(ErrorCode.VALIDATION_ERROR, "至少提供 run_id / local_path / checksum 之一")
    rows = ops_repo.list_recent_backups(center, instance_id=instance_id, limit=limit)
    return [
        _backup_payload(row)
        for row in rows
        if _backup_row_matches(row, run_id=run_id, local_path=local_path, checksum=checksum)
    ]


def resolve_backup_record(
    center,
    *,
    backup_id: int | None = None,
    instance_id: int | None = None,
    run_id: str = "",
    local_path: str = "",
    checksum: str = "",
) -> dict[str, Any]:
    """解析唯一匹配的备份记录；找不到/不唯一时抛错并给出候选，避免回写错记录。"""
    if backup_id:
        payload = get_backup(center, int(backup_id))
        if any((run_id, local_path, checksum)):
            row = ops_repo.get_backup(center, int(backup_id))
            if row is None or not _backup_row_matches(
                row, run_id=run_id, local_path=local_path, checksum=checksum
            ):
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    "备份记录与本次 run_id/local_path/校验值不匹配",
                    details={"backup": payload},
                )
        return payload
    matches = find_backup_records(
        center,
        instance_id=instance_id,
        run_id=run_id,
        local_path=local_path,
        checksum=checksum,
    )
    if not matches:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "未找到唯一匹配本次 run_id/local_path/校验值的备份记录",
            details={
                "criteria": {"run_id": run_id, "local_path": local_path, "checksum": checksum}
            },
        )
    if len(matches) > 1:
        raise ConflictError(
            "匹配到多条备份记录，请用 --record-id 明确指定",
            details={"candidates": [item["id"] for item in matches]},
        )
    return matches[0]


def get_backup(center, backup_id: int) -> dict[str, Any]:
    row = ops_repo.get_backup(center, int(backup_id))
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, "备份记录不存在")
    return _backup_payload(row)


def want_local_match_checksum(row: Any, wanted_checksum: str) -> bool:
    """仅在 local_path/storage_key 也一致的场景下用校验值兜底匹配（防止跨记录误关联）。"""
    row_local = _normalized_row_local_path(row)
    row_storage = str(row.storage_key or "").strip().rstrip("/\\")
    if not (row_local or row_storage):
        return False
    return normalize_backup_checksum(row.checksum) == wanted_checksum


def _upsert_backup_record(
    center,
    *,
    instance_id: int | None,
    trigger: str,
    storage_key: str,
    local_path: str = "",
    run_id: str = "",
    checksum: str = "",
    node_id: int | None = None,
    job_id: int | None = None,
):
    """按 local_path / storage_key / run_id 精确关联已有记录（幂等）。"""
    wanted_local = str(local_path or "").strip().rstrip("/\\")
    wanted_storage = str(storage_key or "").strip().rstrip("/\\")
    wanted_run_id = str(run_id or "").strip()
    wanted_checksum = normalize_backup_checksum(checksum)

    candidates: list[Any] = []
    for row in ops_repo.list_recent_backups(center, instance_id=instance_id, limit=500):
        row_local = _normalized_row_local_path(row)
        row_storage = str(row.storage_key or "").strip().rstrip("/\\")
        if wanted_local and (row_local == wanted_local or row_storage == wanted_local):
            candidates.append(row)
            continue
        if wanted_storage and row_storage == wanted_storage:
            candidates.append(row)
            continue
        if wanted_run_id and (
            _backup_manifest_run_id(row) == wanted_run_id
            or _storage_matches_run_id(row, wanted_run_id)
        ):
            candidates.append(row)
            continue
        if wanted_checksum and want_local_match_checksum(row, wanted_checksum):
            candidates.append(row)
            continue
    if len(candidates) > 1:
        raise ConflictError(
            "匹配到多条已有备份记录，无法安全关联",
            details={"candidates": [str(row.id) for row in candidates]},
        )
    row = candidates[0] if candidates else None
    if row is None and job_id:
        row = ops_repo.get_pre_upgrade_backup_by_job(center, int(job_id))
    if row is None:
        if instance_id is None:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "缺少 instance_id，且未找到可关联的已有备份记录（请在 deploy/.env 设置 BACKUP_INSTANCE_ID，或由 Agent 备份任务先登记）",
                details={
                    "run_id": wanted_run_id,
                    "local_path": wanted_local or wanted_storage,
                },
            )
        row = BackupRecord(instance_id=int(instance_id), node_id=node_id, job_id=job_id)
        center.add(row)
    if instance_id is not None and int(row.instance_id) != int(instance_id):
        raise ConflictError(
            "已有备份记录属于其他实例，拒绝关联",
            details={"backup_id": str(row.id), "record_instance": str(row.instance_id)},
        )
    if node_id:
        row.node_id = node_id
    if job_id:
        row.job_id = job_id
    if trigger in BACKUP_TRIGGERS:
        row.trigger = trigger
    if wanted_storage:
        row.storage_key = wanted_storage[:500]
    if wanted_local:
        row.local_path = wanted_local[:500]
    if wanted_checksum and not row.checksum:
        row.checksum = wanted_checksum
    return row


def apply_backup_manifest(
    center,
    manifest: dict[str, Any],
    *,
    instance_id: int | None = None,
    node_id: int | None = None,
    job_id: int | None = None,
) -> dict[str, Any]:
    """由部署脚本 / backup_cli 调用：把一次备份的清单与状态落库。"""
    if not isinstance(manifest, dict):
        raise AppError(ErrorCode.VALIDATION_ERROR, "备份清单必须是 JSON 对象")
    local = manifest.get("local") or {}
    offsite = manifest.get("offsite") or {}
    checks = manifest.get("checks") or {}
    encryption = manifest.get("encryption") or {}
    target_instance = instance_id or manifest.get("instance_id")
    trigger = str(manifest.get("trigger") or "scheduled")
    if trigger not in BACKUP_TRIGGERS:
        trigger = "scheduled"
    local_status = str(local.get("status") or ("verified" if checks.get("sha256_ok") else "generated"))
    if local_status not in BACKUP_LOCAL_STATUSES:
        local_status = "generated"
    offsite_status = str(offsite.get("status") or "pending")
    if offsite_status not in BACKUP_OFFSITE_STATUSES:
        offsite_status = "pending"
    now = _now()
    local_path = str(local.get("dir") or local.get("path") or "")[:500]
    run_id = str(manifest.get("run_id") or "")[:200]
    offline_checksum = normalize_backup_checksum(
        offsite.get("checksum") or offsite.get("checksum_sha256") or local.get("checksum") or ""
    )
    row = _upsert_backup_record(
        center,
        instance_id=int(target_instance) if target_instance else None,
        trigger=trigger,
        storage_key=str(local_path or run_id or "")[:500],
        local_path=local_path,
        run_id=run_id,
        checksum=offline_checksum,
        node_id=node_id,
        job_id=job_id,
    )
    checksum_ok = bool(checks.get("sha256_ok", local_status == "verified"))
    checksum_status = (
        "verified"
        if checksum_ok and offline_checksum
        else ("failed" if local_status == "failed" or checks.get("sha256_ok") is False else "pending")
    )
    row.local_status = local_status
    row.local_path = local_path
    row.verified_at = now if local_status == "verified" else None
    row.checksum_status = checksum_status
    row.checksum = offline_checksum
    row.offsite_status = offsite_status
    row.offsite_key = str(offsite.get("key") or "")[:500]
    row.offsite_bucket = str(offsite.get("bucket") or "")[:255]
    row.encryption = str(encryption.get("algorithm") or "")[:32]
    row.size_bytes = int(local.get("size_bytes") or 0)
    row.started_at = row.started_at or now
    row.finished_at = now
    row.retention_until = now + timedelta(
        days=int(manifest.get("retention_days") or BACKUP_DEFAULT_RETENTION_DAYS)
    )
    row.manifest_json = manifest
    row.status = "running"
    row.error = ""
    row.failure_reason = ""
    stages = [
        _backup_stage(
            "local",
            "succeeded" if local_status in ("generated", "verified") else "failed",
            message=local_path or str(local.get("error") or ""),
            at=now,
        ),
        _backup_stage("checksum", checksum_status, message=offline_checksum[:120], at=now),
        _backup_stage(
            "offsite",
            offsite_status,
            message=str(offsite.get("key") or offsite.get("error") or "")[:120],
            at=now,
        ),
    ]
    row.stages = _merge_stages(row.stages, *stages)
    if local_status == "failed":
        row.status = "failed"
        row.failure_reason = str(local.get("error") or "本地备份生成/校验失败")[:500]
    elif checksum_status == "failed":
        row.status = "failed"
        row.failure_reason = "备份完整性校验失败"
    elif offsite_status == "failed":
        row.status = "failed"
        row.failure_reason = str(offsite.get("error") or "异地加密上传失败")[:500]
    elif local_status in ("generated", "verified"):
        # 异地未配置（skipped）也算成功：本地已校验即可用于恢复演练
        row.status = "succeeded"
    row.error = row.failure_reason
    center.flush()
    return _backup_payload(row)


def record_restore_check(
    center,
    backup_id: int,
    *,
    status: str,
    notes: str = "",
    actor_user_id: int | None = None,
) -> dict[str, Any]:
    """记录隔离环境恢复演练结果（verified/failed），用于验收追踪。"""
    if status not in ("verified", "failed"):
        raise AppError(ErrorCode.VALIDATION_ERROR, "恢复验证状态必须是 verified 或 failed")
    row = ops_repo.get_backup(center, int(backup_id))
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, "备份记录不存在")
    now = _now()
    row.restore_status = status
    row.restore_verified_at = now if status == "verified" else None
    row.restore_notes = str(notes or "")[:500]
    row.stages = _merge_stages(
        row.stages, _backup_stage("restore", status, message=str(notes or ""), at=now)
    )
    if status == "failed" and not row.failure_reason:
        row.failure_reason = str(notes or "隔离环境恢复验证失败")[:500]
    if status == "verified" and row.local_status != "verified":
        row.local_status = "verified"
        row.verified_at = row.verified_at or now
    center.flush()
    logger.info(
        "备份恢复演练记录：backup=%s status=%s actor=%s notes=%s",
        row.id,
        status,
        actor_user_id,
        str(notes or "")[:120],
    )
    return _backup_payload(row)


def _record_pre_upgrade_backup(center, job: Any, now: datetime) -> None:
    """升级前额外备份的后端记录（Agent 已执行备份步骤，这里只登记结果）。"""
    steps = ops_repo.list_operation_steps(center, job.id)
    backup_steps = [
        step for step in steps if "备份" in str(step.name or "") and step.status == "succeeded"
    ]
    if not backup_steps:
        return
    message = "\n".join(str(step.message or "") for step in backup_steps)
    key_match = BACKUP_KEY_RE.search(message)
    size_match = BACKUP_SIZE_RE.search(message)
    dir_match = BACKUP_DIR_RE.search(message)
    storage_key = (dir_match.group(1) if dir_match else "") or (
        key_match.group(1) if key_match else ""
    )
    row = None
    if storage_key:
        row = ops_repo.get_backup_by_storage_key(center, storage_key)
    if row is None and job.instance_id:
        row = ops_repo.get_pre_upgrade_backup_by_job(center, job.id)
    if row is None:
        row = BackupRecord(
            instance_id=int(job.instance_id),
            node_id=job.node_id,
            job_id=job.id,
            status="succeeded",
        )
        center.add(row)
    row.trigger = "pre_upgrade"
    row.job_id = job.id
    if storage_key:
        row.storage_key = storage_key[:500]
        row.local_path = row.local_path or storage_key[:500]
    if size_match:
        row.size_bytes = int(size_match.group(1))
    row.stages = _merge_stages(
        row.stages, _backup_stage("local", "generated", message="升级前额外备份", at=now)
    )
    row.status = (
        "succeeded" if row.local_status in ("", "pending", "generated", "verified") else row.status
    )
    row.local_status = row.local_status if row.local_status in ("verified",) else "generated"
    row.started_at = row.started_at or job.started_at or now
    row.finished_at = now
    row.retention_until = row.retention_until or now + timedelta(days=BACKUP_DEFAULT_RETENTION_DAYS)
    if not row.offsite_status or row.offsite_status == "pending":
        row.offsite_status = "pending"
    center.flush()


def check_backup_alerts(center) -> int:
    """最近一次成功备份超过 26 小时或从未备份时告警。"""
    now = _now()
    created = 0
    instances = ops_repo.list_all_instances(center)
    for instance in instances:
        nodes = ops_repo.list_nodes_by_instance(center, instance.id)
        latest = ops_repo.get_latest_succeeded_backup(center, instance.id)
        overdue = (
            latest is None
            or latest.finished_at is None
            or (now - latest.finished_at) > timedelta(hours=26)
        )
        for node in nodes:
            if overdue:
                _upsert_alert(
                    center,
                    node,
                    ALERT_BACKUP,
                    "warning",
                    "备份超过 26 小时未成功" if latest else "尚未完成首次备份",
                    "overdue",
                    "26h",
                    now,
                )
                created += 1
            else:
                _resolve_alerts(center, node, (ALERT_BACKUP,), now)
    center.commit()
    return created
