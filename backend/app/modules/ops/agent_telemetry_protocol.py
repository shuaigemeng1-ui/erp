"""Agent 2 遥测单条与批量去重入库协议。"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.errors import AppError, ErrorCode
from app.modules.ops.agent_schemas import (
    MAX_TELEMETRY_BATCH,
    TELEMETRY_INTERVAL_SECONDS,
    TelemetrySampleIn,
)
from app.modules.ops.models_center import ServerNode

logger = logging.getLogger(__name__)

_MAX_WEBHOOK_WINDOWS = 6
_MAX_WEBHOOK_STORES = 50


def _ap():
    from app.modules.ops import agent_protocol

    return agent_protocol


def _extract_samples(payload: dict[str, Any]) -> list[Any] | None:
    for key in ("samples", "items", "batch"):
        if key in payload:
            value = payload.get(key)
            if not isinstance(value, list):
                raise AppError(ErrorCode.VALIDATION_ERROR, f"telemetry.{key} 必须是数组")
            return value
    return None


def _telemetry_state(node: ServerNode) -> tuple[dict[str, Any], dict[str, Any]]:
    state = _ap().protocol_state(node)
    telemetry = state.get("telemetry")
    if not isinstance(telemetry, dict):
        telemetry = {}
    boots = telemetry.get("boots")
    if not isinstance(boots, dict):
        boots = {}
    telemetry["boots"] = boots
    state["telemetry"] = telemetry
    return state, telemetry


def _is_duplicate_sample(telemetry: dict[str, Any], boot_id: str, sample_seq: int | None) -> bool:
    if not boot_id or sample_seq is None:
        return False
    boots = telemetry.setdefault("boots", {})
    last = _ap()._safe_int(boots.get(boot_id), -1)
    return int(sample_seq) <= last


def _record_sample_seq(telemetry: dict[str, Any], boot_id: str, sample_seq: int) -> None:
    ap = _ap()
    boots = telemetry.setdefault("boots", {})
    boots[boot_id] = max(ap._safe_int(boots.get(boot_id), -1), int(sample_seq))
    # 只保留最近 8 个启动批次，避免 metadata 无限增长
    if len(boots) > 8:
        for key in list(boots)[: len(boots) - 8]:
            boots.pop(key, None)
    telemetry["boot_id"] = boot_id
    telemetry["last_sample_seq"] = int(sample_seq)
    telemetry["updated_at"] = ap._iso(ap._now())


def _opt_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _opt_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return round(float(value), 4)
    except (TypeError, ValueError):
        return None


def _opt_str(value: Any, limit: int = 64) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text[:limit] if text else None


def _sanitize_webhook_store(raw: Mapping[str, Any], ap: Any) -> dict[str, Any]:
    return {
        "store_id": str(raw.get("store_id") or "")[:32],
        "store_name": str(raw.get("store_name") or "")[:128],
        "external_store_id": str(raw.get("external_store_id") or "")[:64],
        "events_received": max(0, ap._safe_int(raw.get("events_received"))),
        "events_pending": max(0, ap._safe_int(raw.get("events_pending"))),
        "events_failed": max(0, ap._safe_int(raw.get("events_failed"))),
        "orders_pending": max(0, ap._safe_int(raw.get("orders_pending"))),
        "oldest_pending_age_seconds": _opt_int(raw.get("oldest_pending_age_seconds")),
        "orders_written": max(0, ap._safe_int(raw.get("orders_written"))),
        "refresh_completed": max(0, ap._safe_int(raw.get("refresh_completed"))),
        "orders_dead": max(0, ap._safe_int(raw.get("orders_dead"))),
        "refresh_success_rate": _opt_float(raw.get("refresh_success_rate")),
        "end_to_end_p95_ms": _opt_float(raw.get("end_to_end_p95_ms")),
        "end_to_end_samples": max(0, ap._safe_int(raw.get("end_to_end_samples"))),
        "backfill_watermark": _opt_str(raw.get("backfill_watermark"), 64),
        "last_event_at": _opt_str(raw.get("last_event_at"), 64),
    }


def _sanitize_webhook_metrics_snapshot(
    raw: Any, *, expected_tenant_id: int, now: datetime
) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    ap = _ap()
    expected_str = str(int(expected_tenant_id))
    raw_tid = str(raw.get("tenant_id") or "").strip()
    if raw_tid and raw_tid != expected_str:
        logger.warning(
            "忽略租户不匹配的 Agent Webhook 指标快照：expected=%s got=%s",
            expected_str,
            raw_tid,
        )
        return None
    windows_raw = raw.get("windows")
    if not isinstance(windows_raw, Mapping) or not windows_raw:
        return None

    clean_windows: dict[str, Any] = {}
    for key, win_raw in windows_raw.items():
        if len(clean_windows) >= _MAX_WEBHOOK_WINDOWS:
            break
        key_str = str(key).strip()
        if not key_str.isdigit() or int(key_str) <= 0 or not isinstance(win_raw, Mapping):
            continue
        stores_clean: list[dict[str, Any]] = []
        raw_stores = win_raw.get("stores")
        if isinstance(raw_stores, list):
            for item in raw_stores[:_MAX_WEBHOOK_STORES]:
                if isinstance(item, Mapping):
                    stores_clean.append(_sanitize_webhook_store(item, ap))
        clean_windows[key_str] = {
            "events_received": max(0, ap._safe_int(win_raw.get("events_received"))),
            "events_pending": max(0, ap._safe_int(win_raw.get("events_pending"))),
            "events_failed": max(0, ap._safe_int(win_raw.get("events_failed"))),
            "orders_pending": max(0, ap._safe_int(win_raw.get("orders_pending"))),
            "oldest_pending_age_seconds": _opt_int(
                win_raw.get("oldest_pending_age_seconds")
            ),
            "orders_written": max(0, ap._safe_int(win_raw.get("orders_written"))),
            "refresh_completed": max(0, ap._safe_int(win_raw.get("refresh_completed"))),
            "orders_dead": max(0, ap._safe_int(win_raw.get("orders_dead"))),
            "refresh_success_rate": _opt_float(win_raw.get("refresh_success_rate")),
            "end_to_end_p95_ms": _opt_float(win_raw.get("end_to_end_p95_ms")),
            "end_to_end_samples": max(0, ap._safe_int(win_raw.get("end_to_end_samples"))),
            "backfill_watermark": _opt_str(win_raw.get("backfill_watermark"), 64),
            "last_event_at": _opt_str(win_raw.get("last_event_at"), 64),
            "outbox_failed": max(0, ap._safe_int(win_raw.get("outbox_failed"))),
            "stores": stores_clean,
        }

    if not clean_windows:
        return None
    reported_at = ap._iso(now)
    collected_at = _opt_str(raw.get("collected_at"), 64) or reported_at
    return {
        "tenant_id": expected_str,
        "collected_at": collected_at,
        "reported_at": reported_at,
        "windows": clean_windows,
    }


def _save_webhook_metrics(node: ServerNode, raw_snapshot: Any, *, now: datetime) -> bool:
    sanitized = _sanitize_webhook_metrics_snapshot(
        raw_snapshot, expected_tenant_id=int(node.tenant_id), now=now
    )
    if sanitized is None:
        return False
    metadata = _ap()._metadata(node)
    metadata["webhook_metrics"] = sanitized
    node.metadata_json = metadata
    return True


def _absorb_versions_from_sample(
    node: ServerNode, sample: TelemetrySampleIn, state: dict[str, Any]
) -> None:
    ap = _ap()
    protocol = ap._safe_int(getattr(sample, "protocol_version", 0))
    if protocol:
        ap._set_node_protocol(node, protocol, state)
    capabilities = getattr(sample, "capabilities", None)
    if isinstance(capabilities, list) and capabilities:
        ap._set_node_capabilities(node, capabilities)
    for field in ("executor_version", "db_version", "agent_version", "app_version"):
        value = getattr(sample, field, "")
        if value and hasattr(node, field):
            setattr(node, field, str(value)[:64])


def _invalid_result(index: int, exc: ValidationError) -> dict[str, Any]:
    errors = exc.errors()
    message = str(errors[0].get("msg"))[:200] if errors else "参数不合法"
    loc = ".".join(str(item) for item in (errors[0].get("loc") if errors else ()))
    return {
        "index": index,
        "sample_seq": None,
        "status": "invalid",
        "error": (loc + ": " + message).strip(": ")[:240],
    }


def ingest_telemetry(
    center: Session, node: ServerNode, payload: dict[str, Any]
) -> dict[str, Any]:
    """指标上报：单条旧格式兼容；批量按 boot_id+sample_seq 逐条去重。"""
    if not isinstance(payload, dict):
        raise AppError(ErrorCode.VALIDATION_ERROR, "指标数据必须是 JSON 对象")
    samples = _extract_samples(payload)
    if samples is None:
        return _ingest_single(center, node, payload)
    if len(samples) > MAX_TELEMETRY_BATCH:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"单次最多上报 {MAX_TELEMETRY_BATCH} 条指标，当前 {len(samples)} 条",
        )
    ap = _ap()
    now = ap._now()
    state, telemetry = _telemetry_state(node)
    top_boot = str(payload.get("boot_id") or "")[:64]
    envelope_protocol = ap._safe_int(payload.get("protocol_version"))
    if envelope_protocol:
        ap._set_node_protocol(node, envelope_protocol, state)
    envelope_capabilities = payload.get("capabilities")
    if isinstance(envelope_capabilities, list) and envelope_capabilities:
        ap._set_node_capabilities(node, envelope_capabilities)
    for field in ("agent_version", "executor_version", "app_version", "db_version"):
        value = payload.get(field)
        if value and hasattr(node, field):
            setattr(node, field, str(value)[:64])

    results: list[dict[str, Any]] = []
    accepted = duplicates = invalid = 0
    has_live_sample = False
    live_webhook_snapshot: Any = None
    for index, raw in enumerate(samples):
        if not isinstance(raw, dict):
            invalid += 1
            results.append(
                {
                    "index": index,
                    "sample_seq": None,
                    "status": "invalid",
                    "error": "样本必须是 JSON 对象",
                }
            )
            continue
        try:
            sample = TelemetrySampleIn.model_validate(raw)
        except ValidationError as exc:
            invalid += 1
            results.append(_invalid_result(index, exc))
            continue
        boot_id = str(getattr(sample, "boot_id", "") or top_boot)[:64]
        sample_seq = getattr(sample, "sample_seq", None)
        if _is_duplicate_sample(telemetry, boot_id, sample_seq):
            duplicates += 1
            results.append(
                {
                    "index": index,
                    "sample_seq": sample_seq,
                    "boot_id": boot_id,
                    "status": "duplicate",
                }
            )
            continue
        if boot_id and sample_seq is not None:
            _record_sample_seq(telemetry, boot_id, int(sample_seq))
        from app.modules.ops.monitoring import is_historical_sample

        live_sample = not is_historical_sample(getattr(sample, "sampled_at", None), now=now)
        if live_sample:
            # 心跳与历史样本分离：历史补报不改版本/在线状态，新样本才更新心跳。
            has_live_sample = True
            _absorb_versions_from_sample(node, sample, state)
            if isinstance(raw.get("webhook_metrics"), Mapping):
                live_webhook_snapshot = raw.get("webhook_metrics")
        ap._save_protocol_state(node, state)
        try:
            ap.service.ingest_telemetry(center, node, sample)
        except AppError:
            center.rollback()
            raise
        accepted += 1
        results.append(
            {"index": index, "sample_seq": sample_seq, "boot_id": boot_id, "status": "accepted"}
        )
    ap._save_protocol_state(node, state)
    if has_live_sample:
        candidate_snapshot = (
            live_webhook_snapshot
            if live_webhook_snapshot is not None
            else payload.get("webhook_metrics")
        )
        if candidate_snapshot is not None:
            _save_webhook_metrics(node, candidate_snapshot, now=now)
        ap._touch_node(node, now)
        node.last_metrics_at = now
    node.updated_at = now
    center.commit()
    return {
        "ok": True,
        "node_id": str(node.id),
        "accepted": accepted,
        "duplicates": duplicates,
        "invalid": invalid,
        "total": len(samples),
        "batch": True,
        "results": results,
        "next_report_seconds": TELEMETRY_INTERVAL_SECONDS,
        "server_time": ap._iso(now),
    }


def _ingest_single(center: Session, node: ServerNode, payload: dict[str, Any]) -> dict[str, Any]:
    """单条旧格式：保持原有响应字段，附加 boot_id/sample_seq 去重（若提供）。"""
    ap = _ap()
    now = ap._now()
    try:
        sample = TelemetrySampleIn.model_validate(payload)
    except ValidationError as exc:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "指标数据格式不正确",
            details=[
                {"loc": ".".join(str(i) for i in err.get("loc", ())), "msg": str(err.get("msg", ""))}
                for err in exc.errors()[:5]
            ],
        ) from exc
    state, telemetry = _telemetry_state(node)
    boot_id = str(getattr(sample, "boot_id", "") or "")[:64]
    sample_seq = getattr(sample, "sample_seq", None)
    from app.modules.ops.monitoring import is_historical_sample

    live_sample = not is_historical_sample(getattr(sample, "sampled_at", None), now=now)
    duplicate = _is_duplicate_sample(telemetry, boot_id, sample_seq)
    if duplicate:
        if live_sample:
            ap._touch_node(node, now)
            node.last_metrics_at = now
        center.commit()
        return {
            "ok": True,
            "node_id": str(node.id),
            "accepted": 0,
            "duplicates": 1,
            "duplicate": True,
            "next_report_seconds": TELEMETRY_INTERVAL_SECONDS,
            "server_time": ap._iso(now),
        }
    if boot_id and sample_seq is not None:
        _record_sample_seq(telemetry, boot_id, int(sample_seq))
    if live_sample:
        _absorb_versions_from_sample(node, sample, state)
    ap._save_protocol_state(node, state)
    if live_sample and payload.get("webhook_metrics") is not None:
        _save_webhook_metrics(node, payload.get("webhook_metrics"), now=now)
    result = ap.service.ingest_telemetry(center, node, sample)
    data = dict(result) if isinstance(result, dict) else {}
    data.update(
        {
            "ok": True,
            "node_id": str(node.id),
            "accepted": 1,
            "duplicates": 0,
            "duplicate": False,
            "next_report_seconds": data.get("next_report_seconds", TELEMETRY_INTERVAL_SECONDS),
        }
    )
    return data
