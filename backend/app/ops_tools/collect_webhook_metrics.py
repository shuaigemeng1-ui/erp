"""独立实例只读 TikTok Webhook 指标采集脚本（供本机 erp-agent 调用）。

用法::

    python -m app.ops_tools.collect_webhook_metrics [--tenant-id 3] [--windows 900,3600,86400]

输出为单行纯 JSON（stdout），包含 ``collected_at``、``tenant_id`` 与各窗口聚合指标；
日志统一抑制/导向 stderr，避免污染 Agent 解析。
"""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import sys
from datetime import timedelta
from typing import Any

# 在导入任何 app/sqlalchemy 模块前关闭日志，防止向 stdout 输出杂讯。
logging.disable(logging.CRITICAL)

DEFAULT_WINDOWS = (900, 3600, 86400)


def _parse_windows(raw: str) -> tuple[int, ...]:
    from app.modules.ops.webhook_collectors import _normalize_window

    values: list[int] = []
    for part in (raw or "").split(","):
        item = part.strip()
        if not item:
            continue
        try:
            parsed = _normalize_window(int(item))
        except ValueError:
            continue
        if parsed not in values:
            values.append(parsed)
    return tuple(values) if values else DEFAULT_WINDOWS


def collect_snapshot(
    *,
    tenant_id: int | None = None,
    windows: tuple[int, ...] = DEFAULT_WINDOWS,
) -> dict[str, Any]:
    """从当前实例中心映射 + 租户业务库只读采集多窗口 TikTok Webhook 快照。"""
    from app.core.config import settings
    from app.db.session import center_session, tenant_session
    from app.modules.identity.service import load_tenant_db_route
    from app.modules.ops.webhook_collectors import (
        _iso,
        _normalize_window,
        _utc_now,
        collect_tenant_webhook_snapshot,
    )

    resolved_tid = int(tenant_id if tenant_id is not None else (settings.tenant_id or 0))
    if resolved_tid <= 0:
        raise RuntimeError("缺少有效租户 ID（请配置 TENANT_ID 或传入 --tenant-id）")

    now = _utc_now()
    with center_session() as center:
        route = load_tenant_db_route(center, resolved_tid)
        if route is None:
            raise RuntimeError(f"租户 {resolved_tid} 数据库路由不可用")

    normalized_windows = tuple(_normalize_window(w) for w in windows) or DEFAULT_WINDOWS
    window_data: dict[str, Any] = {}
    with tenant_session(route) as db:
        for win in normalized_windows:
            window_data[str(win)] = collect_tenant_webhook_snapshot(
                db,
                tenant_id=resolved_tid,
                since=now - timedelta(seconds=win),
                now=now,
                store_id=None,
                include_durations=False,
            )

    return {
        "collected_at": _iso(now),
        "tenant_id": str(resolved_tid),
        "windows": window_data,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="采集当前租户实例 TikTok Webhook 只读指标")
    parser.add_argument("--tenant-id", type=int, default=None, help="目标租户 ID（默认读取 TENANT_ID）")
    parser.add_argument(
        "--windows",
        type=str,
        default="900,3600,86400",
        help="逗号分隔的统计窗口（秒），默认 900,3600,86400",
    )
    args = parser.parse_args(argv)
    try:
        with contextlib.redirect_stdout(sys.stderr):
            windows = _parse_windows(args.windows)
            payload = collect_snapshot(tenant_id=args.tenant_id, windows=windows)
    except Exception as exc:  # noqa: BLE001
        print(f"采集 Webhook 指标失败：{exc}", file=sys.stderr)
        return 1
    print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
