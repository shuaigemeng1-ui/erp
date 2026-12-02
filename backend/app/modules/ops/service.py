"""统一运维中心服务门面（向后兼容导出层）。

业务实现已按领域拆分至：
* ``instance_service``：租户实例、模式边界与维护窗口
* ``node_service``：节点接入、指标/探测查询、告警与中心维护调度
* ``ssh_service``：SSH 凭据、主机指纹校验、命令执行与 WebSocket 复核
* ``release_service``：发布版本清单、升级校验、运维任务与 Agent 协议
* ``backup_service``：备份记录、清单落库、恢复演练与过期告警
"""
# ruff: noqa: F401

from __future__ import annotations

from datetime import datetime
from typing import Any

from app.modules.ops.backup_service import (
    BACKUP_CHECKSUM_RE,
    BACKUP_DEFAULT_RETENTION_DAYS,
    BACKUP_DIR_RE,
    BACKUP_KEY_RE,
    BACKUP_LOCAL_STATUSES,
    BACKUP_OFFSITE_STATUSES,
    BACKUP_RESTORE_STATUSES,
    BACKUP_SIZE_RE,
    BACKUP_TRIGGERS,
    _backup_manifest_run_id,
    _backup_payload,
    _backup_row_matches,
    _backup_stage,
    _merge_stages,
    _normalized_row_local_path,
    _record_pre_upgrade_backup,
    _storage_matches_run_id,
    _upsert_backup_record,
    apply_backup_manifest,
    check_backup_alerts,
    find_backup_records,
    get_backup,
    list_backups,
    normalize_backup_checksum,
    record_restore_check,
    resolve_backup_record,
    want_local_match_checksum,
)
from app.modules.ops.instance_service import (
    BLOCKED_DEPLOYMENT_MODES,
    BLOCKED_MIGRATION_STATUSES,
    INSTANCE_DEPLOYMENT_MODES,
    INSTANCE_MIGRATION_STATUSES,
    MIGRATION_WRITE_BLOCKED_MESSAGE,
    _aware_utc,
    _iso,
    _now,
    _safe_int,
    _upgrade_status,
    create_instance,
    create_maintenance_window,
    delete_maintenance_window,
    ensure_tenant_writable,
    get_instance,
    get_instance_by_tenant,
    instance_payload,
    instance_write_blocked,
    list_instances,
    list_maintenance_windows,
    normalize_deployment_mode,
    normalize_migration_status,
    tenant_scheduling_blocked,
    update_instance,
)
from app.modules.ops.node_service import (
    ALERT_AGENT,
    ALERT_BACKUP,
    ALERT_CERT,
    ALERT_CPU,
    ALERT_DISK,
    ALERT_MEMORY,
    ALERT_PUBLIC,
    ALERT_REMIND_SECONDS,
    ENROLL_TOKEN_TTL_MINUTES,
    METRIC_RETENTION_DAYS,
    OFFLINE_AFTER_SECONDS,
    TARGETS,
    _latest_metric,
    _metric_payload,
    _node_from_token,
    _resolve_alerts,
    _upsert_alert,
    acknowledge_alert,
    create_node_enrollment,
    effective_node_status,
    enroll_node,
    find_node_by_token,
    hash_token,
    ingest_telemetry,
    legacy_sha256_token_hash,
    list_alerts,
    list_checks,
    list_metric_aggregates,
    list_metrics,
    list_nodes,
    mark_stale_nodes_offline,
    node_payload,
    probe_node,
    resolve_node_statuses,
    run_center_maintenance,
)
from app.modules.ops.release_service import (
    AGENT_LEASE_MINUTES,
    TERMINAL_JOB_STATUSES,
    UPGRADE_CHECK_NAMES,
    UPGRADE_JOB_TYPES,
    _apply_job_event,
    _check_ok,
    _operation_payload,
    _release_payload,
    _sync_instance_after_job,
    _validate_job_lease,
    agent_job_event,
    append_agent_job_events,
    claim_agent_job,
    create_operation,
    create_release,
    ensure_release,
    evaluate_upgrade_checks,
    failed_check_names,
    get_operation,
    get_release_by_version,
    heartbeat_agent_job,
    ingest_agent_heartbeat,
    is_full_commit,
    list_operations,
    list_releases,
    mark_stale_operations,
    normalize_upgrade_checks,
    poll_agent_job,
    reconcile_agent_jobs,
    record_upgrade_checks,
    retry_operation,
    update_release,
    upgrade_phase_from_step,
    validate_upgrade_target,
)
from app.modules.ops.ssh_service import (
    SSH_COMMAND_TIMEOUT_SECONDS,
    SSH_CONNECT_TIMEOUT_SECONDS,
    SSH_FINGERPRINT_ALGORITHM_DEFAULT,
    SSH_SESSION_RECHECK_SECONDS,
    SSH_WS_IDLE_SECONDS,
    SSH_WS_MAX_DURATION_SECONDS,
    _detected_ssh_host,
    _load_ws_user,
    _new_ssh_host_key_policy,
    _open_ssh_client,
    _read_ws_session,
    _record_ssh_audit,
    _sanitize_ssh_error,
    _ssh_node,
    confirm_ssh_fingerprint_manual,
    confirm_ssh_host_fingerprint,
    get_ssh_config,
    load_platform_ssh_user,
    reset_ssh_host_fingerprint,
    sanitize_ssh_command,
    save_ssh_config,
    ssh_close_terminal,
    ssh_connect_params,
    ssh_execute,
    ssh_key_fingerprint,
    ssh_open_terminal,
    ssh_prepare_terminal,
    ssh_session_recheck,
    validate_ssh_command,
)

# 兼容 test_ops_monitoring 对模块全局状态与子步骤的 monkeypatch 接线
_last_probe_at: datetime | None = None


def aggregate_metrics(center: Any, *, force: bool = False) -> int:
    """把原始样本聚合为 5m / 1h 桶（含历史补报补算与加权平均）。"""
    from app.modules.ops import node_service

    return node_service.aggregate_metrics(center, force=force)


def cleanup_old_monitoring_data(center: Any) -> dict[str, int]:
    """清理过期原始指标、探测记录与聚合桶。"""
    from app.modules.ops import node_service

    return node_service.cleanup_old_monitoring_data(center)


def notify_open_alerts(center: Any) -> int:
    """发送告警 / 恢复邮件：维护窗口抑制、重复提醒抑制；失败仅记录日志。"""
    from app.modules.ops import node_service

    return node_service.notify_open_alerts(center)
