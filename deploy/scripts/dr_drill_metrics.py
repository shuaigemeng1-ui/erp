"""DR 恢复演练 RPO / RTO 指标计算与 SLO 校验工具（供 restore_drill.sh 与 CI 调用）。"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def parse_iso_utc_epoch(raw: str | None) -> int | None:
    """将 ISO-8601 时间字符串解析为 UTC Unix epoch（秒）；无法解析返回 None。"""
    text = (raw or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return int(dt.astimezone(UTC).timestamp())


def extract_backup_timestamp(manifest: dict[str, Any] | None) -> str | None:
    if not isinstance(manifest, dict):
        return None
    for key in ("finished_at", "completed_at", "created_at", "timestamp"):
        val = manifest.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    local = manifest.get("local")
    if isinstance(local, dict):
        for key in ("finished_at", "created_at"):
            val = local.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return None


def compute_drill_metrics(
    *,
    drill_started_epoch: int,
    drill_finished_epoch: int,
    manifest: dict[str, Any] | None = None,
    max_rpo_seconds: int | None = None,
    max_rto_seconds: int | None = None,
) -> dict[str, Any]:
    """计算 RPO/RTO 秒数并评估是否满足 SLO 上限（未配置阈值时视为通过）。"""
    rto_seconds = max(0, int(drill_finished_epoch) - int(drill_started_epoch))
    backup_ts = extract_backup_timestamp(manifest)
    backup_epoch = parse_iso_utc_epoch(backup_ts)
    rpo_seconds = (
        max(0, int(drill_started_epoch) - int(backup_epoch)) if backup_epoch is not None else None
    )

    rpo_ok = True
    if max_rpo_seconds is not None and int(max_rpo_seconds) >= 0:
        if rpo_seconds is None:
            rpo_ok = False
        else:
            rpo_ok = rpo_seconds <= int(max_rpo_seconds)

    rto_ok = True
    if max_rto_seconds is not None and int(max_rto_seconds) >= 0:
        rto_ok = rto_seconds <= int(max_rto_seconds)

    return {
        "drill_started_at": datetime.fromtimestamp(int(drill_started_epoch), tz=UTC).isoformat(),
        "drill_finished_at": datetime.fromtimestamp(int(drill_finished_epoch), tz=UTC).isoformat(),
        "backup_created_at": backup_ts,
        "rpo_seconds": rpo_seconds,
        "rto_seconds": rto_seconds,
        "slo": {
            "max_rpo_seconds": int(max_rpo_seconds) if max_rpo_seconds is not None and int(max_rpo_seconds) >= 0 else None,
            "max_rto_seconds": int(max_rto_seconds) if max_rto_seconds is not None and int(max_rto_seconds) >= 0 else None,
            "rpo_ok": rpo_ok,
            "rto_ok": rto_ok,
            "passed": bool(rpo_ok and rto_ok),
        },
    }


def enrich_report(
    report_path: Path,
    *,
    manifest_path: Path | None,
    drill_started_epoch: int,
    drill_finished_epoch: int,
    max_rpo_seconds: int | None = None,
    max_rto_seconds: int | None = None,
    copy_out_path: Path | None = None,
) -> dict[str, Any]:
    report = json.loads(report_path.read_text(encoding="utf-8"))
    manifest: dict[str, Any] | None = None
    if manifest_path is not None and manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    metrics = compute_drill_metrics(
        drill_started_epoch=drill_started_epoch,
        drill_finished_epoch=drill_finished_epoch,
        manifest=manifest,
        max_rpo_seconds=max_rpo_seconds,
        max_rto_seconds=max_rto_seconds,
    )
    report.update(metrics)
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    report_path.write_text(rendered, encoding="utf-8")
    if copy_out_path is not None:
        copy_out_path.parent.mkdir(parents=True, exist_ok=True)
        copy_out_path.write_text(rendered, encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="写入 DR 演练 RPO/RTO 指标并校验 SLO")
    parser.add_argument("--report", required=True, help="drill-report.json 路径")
    parser.add_argument("--manifest", default="", help="manifest.json 路径")
    parser.add_argument("--started-epoch", type=int, required=True)
    parser.add_argument("--finished-epoch", type=int, required=True)
    parser.add_argument("--max-rpo-seconds", type=int, default=-1)
    parser.add_argument("--max-rto-seconds", type=int, default=-1)
    parser.add_argument("--report-out", default="", help="可选额外输出路径")
    args = parser.parse_args(argv)

    enriched = enrich_report(
        Path(args.report),
        manifest_path=Path(args.manifest) if args.manifest else None,
        drill_started_epoch=args.started_epoch,
        drill_finished_epoch=args.finished_epoch,
        max_rpo_seconds=args.max_rpo_seconds if args.max_rpo_seconds >= 0 else None,
        max_rto_seconds=args.max_rto_seconds if args.max_rto_seconds >= 0 else None,
        copy_out_path=Path(args.report_out) if args.report_out else None,
    )
    return 0 if enriched.get("slo", {}).get("passed", True) else 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
