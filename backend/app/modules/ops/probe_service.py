"""节点公网 HTTP/TLS 主动探测与探针汇总（由 ops.monitoring 门面导出）。"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy import and_, func, select

from app.core.network import (
    UnsafeNetworkTargetError,
    is_forbidden_hostname,
    resolve_and_validate_public_host,
)
from app.modules.ops.models_center import NodeCheck, ServerNode


def _mon():
    from app.modules.ops import monitoring

    return monitoring


def _probe_ok(target: str, status_code: int | None) -> bool:
    if status_code is None:
        return False
    if target == "api":
        return 200 <= status_code < 300
    return 200 <= status_code < 400


def _default_http_get(url: str, *, timeout: float, follow_redirects: bool = False):
    del follow_redirects
    parts = urlsplit(url)
    host = parts.hostname or ""
    port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
    resolve_and_validate_public_host(host, port)
    return _mon().httpx.get(url, timeout=timeout, follow_redirects=False)


def _cert_days_left(domain: str, *, timeout: float | None = None) -> int | None:
    import socket
    import ssl

    mon = _mon()
    cert_timeout = mon.PROBE_CERT_TIMEOUT_SECONDS if timeout is None else timeout
    try:
        ips = resolve_and_validate_public_host(domain, 443)
        context = ssl.create_default_context()
        with socket.create_connection((ips[0], 443), timeout=max(1.0, cert_timeout)) as sock:
            with context.wrap_socket(sock, server_hostname=domain) as tls:
                cert = tls.getpeercert()
        not_after = cert.get("notAfter")
        if not not_after:
            return None
        return int((ssl.cert_time_to_seconds(not_after) - time.time()) // 86400)
    except (OSError, ssl.SSLError, ValueError):
        return None


def consecutive_failures(
    center, node_id: int, target: str, *, limit: int | None = None
) -> int:
    """某目标最近连续失败次数（按该目标自己的历史，不与其它目标交叉）。"""
    history_limit = _mon().PROBE_RESULT_HISTORY_LIMIT if limit is None else limit
    rows = center.execute(
        select(NodeCheck.ok)
        .where(NodeCheck.node_id == int(node_id), NodeCheck.target == target)
        .order_by(NodeCheck.id.desc())
        .limit(max(1, int(history_limit)))
    ).scalars().all()
    failures = 0
    for ok in rows:
        if ok:
            break
        failures += 1
    return failures


def _latest_checks(
    center, node_id: int, target: str, *, limit: int | None = None
) -> list[NodeCheck]:
    history_limit = _mon().PROBE_RESULT_HISTORY_LIMIT if limit is None else limit
    return list(
        center.execute(
            select(NodeCheck)
            .where(NodeCheck.node_id == int(node_id), NodeCheck.target == target)
            .order_by(NodeCheck.id.desc())
            .limit(max(1, int(history_limit)))
        ).scalars().all()
    )


def probe_node(
    center,
    node_id: int,
    *,
    now: datetime | None = None,
    http_get: Callable[..., Any] | None = None,
    cert_days: Callable[..., int | None] | None = None,
    host_validator: Callable[[str, int], Any] | None = None,
    budget_seconds: float | None = None,
) -> dict[str, Any]:
    """探测单个节点：首页 root 与 API api 分开记录、分开连续失败、独立告警。"""
    from app.modules.ops.service import get_instance  # 延迟导入，避免模块循环

    mon = _mon()
    budget = mon.PROBE_NODE_BUDGET_SECONDS if budget_seconds is None else budget_seconds
    moment = now or mon._now()
    node = center.get(ServerNode, int(node_id))
    if node is None:
        from app.core.errors import AppError, ErrorCode

        raise AppError(ErrorCode.NOT_FOUND, "节点不存在")
    instance = get_instance(center, node.instance_id)
    getter = http_get or _default_http_get
    deadline = time.monotonic() + max(0.01, float(budget))
    checks: list[NodeCheck] = []

    for target, path in mon.PROBE_TARGETS:
        url = f"https://{instance.domain}{path}"
        started = mon._now()
        ok = False
        status_code: int | None = None
        error = ""
        remaining = deadline - time.monotonic()
        if remaining <= 0.2:
            error = "探测预算耗尽（10s）"
        else:
            timeout = max(0.5, min(mon.PROBE_REQUEST_TIMEOUT_SECONDS, remaining))
            try:
                if is_forbidden_hostname(instance.domain):
                    raise UnsafeNetworkTargetError(f"不允许探测内网、本地或 IP 目标：{instance.domain}")
                if host_validator is not None:
                    host_validator(instance.domain, 443)
                response = getter(url, timeout=timeout, follow_redirects=False)
                status_code = int(getattr(response, "status_code", 0) or 0)
                ok = _probe_ok(target, status_code)
                if not ok:
                    error = f"HTTP {status_code}"
            except httpx.HTTPError as exc:
                error = str(exc)[:255]
            except Exception as exc:  # noqa: BLE001 - 探测量不能影响调度
                error = str(exc)[:255]
        latency = int((mon._now() - started).total_seconds() * 1000)
        row = NodeCheck(
            node_id=node.id,
            checked_at=started,
            target=target,
            url=url,
            ok=ok,
            status_code=status_code,
            latency_ms=latency,
            cert_days_left=None,
            error=error,
        )
        center.add(row)
        checks.append(row)
    center.flush()

    cert_reader = cert_days or _cert_days_left
    remaining = deadline - time.monotonic()
    cert_value = None
    if remaining > 0.5 and not is_forbidden_hostname(instance.domain):
        try:
            cert_value = cert_reader(
                instance.domain, timeout=min(mon.PROBE_CERT_TIMEOUT_SECONDS, remaining)
            )
        except Exception:  # noqa: BLE001
            cert_value = None
    for row in checks:
        row.cert_days_left = cert_value

    target_summary: dict[str, dict[str, Any]] = {}
    root_ok = False
    api_ok = False
    for target, _path in mon.PROBE_TARGETS:
        recent = _latest_checks(center, node.id, target)
        latest = recent[0] if recent else None
        failures = consecutive_failures(center, node.id, target)
        target_ok = bool(latest.ok) if latest is not None else False
        if target == "root":
            root_ok = target_ok
            if latest is not None and target_ok:
                mon._resolve_alerts(center, node, (mon.ALERT_ROOT,), moment)
            elif failures >= mon.PROBE_ALERT_CONSECUTIVE_FAILURES:
                mon._upsert_alert(
                    center,
                    node,
                    mon.ALERT_ROOT,
                    "critical",
                    f"首页连续 {failures} 次公网探测失败",
                    "failed",
                    f"连续{mon.PROBE_ALERT_CONSECUTIVE_FAILURES}次",
                    moment,
                )
        else:
            api_ok = target_ok
            if latest is not None and target_ok:
                mon._resolve_alerts(center, node, (mon.ALERT_API,), moment)
            elif failures >= mon.PROBE_ALERT_CONSECUTIVE_FAILURES:
                message = f"API 接口连续 {failures} 次探测失败"
                if root_ok:
                    message += "（首页正常，API 独立不可用）"
                mon._upsert_alert(
                    center,
                    node,
                    mon.ALERT_API,
                    "critical",
                    message,
                    "failed",
                    f"连续{mon.PROBE_ALERT_CONSECUTIVE_FAILURES}次",
                    moment,
                )
        target_summary[target] = {
            "target": target,
            "url": f"https://{instance.domain}{_path}",
            "ok": target_ok,
            "status_code": (
                int(latest.status_code)
                if latest is not None and latest.status_code is not None
                else None
            ),
            "latency_ms": int(latest.latency_ms) if latest is not None else None,
            "consecutive_failures": failures,
            "checked_at": mon._iso(latest.checked_at) if latest is not None else None,
        }

    if cert_value is not None and cert_value < 14:
        mon._upsert_alert(
            center,
            node,
            mon.ALERT_CERT,
            "critical" if cert_value < 7 else "warning",
            f"HTTPS 证书剩余 {cert_value} 天",
            str(cert_value),
            "14天",
            moment,
        )
    elif cert_value is not None:
        mon._resolve_alerts(center, node, (mon.ALERT_CERT,), moment)

    center.commit()
    return {
        "node_id": str(node.id),
        "instance_id": str(instance.id),
        "domain": instance.domain,
        "targets": target_summary,
        "home_ok": root_ok,
        "api_ok": api_ok,
        "api_consecutive_failures": target_summary["api"]["consecutive_failures"],
        "checks": [
            {
                "target": item.target,
                "url": item.url,
                "ok": item.ok,
                "status_code": item.status_code,
                "latency_ms": item.latency_ms,
                "error": item.error,
                "checked_at": mon._iso(item.checked_at),
            }
            for item in checks
        ],
    }


def public_probe_summary(center, *, now: datetime | None = None) -> list[dict[str, Any]]:
    """所有节点按 root/api 目标汇总的最新探测状态（供 overview）。"""
    del now
    mon = _mon()
    subquery = (
        select(NodeCheck.target, NodeCheck.node_id, func.max(NodeCheck.id).label("latest_id"))
        .where(NodeCheck.target.in_([item[0] for item in mon.PROBE_TARGETS]))
        .group_by(NodeCheck.target, NodeCheck.node_id)
        .subquery()
    )
    rows = center.execute(
        select(NodeCheck).join(
            subquery, and_(NodeCheck.id == subquery.c.latest_id)
        )
    ).scalars().all()
    result: list[dict[str, Any]] = []
    for target, _path in mon.PROBE_TARGETS:
        items = [row for row in rows if row.target == target]
        failures = [row for row in items if not row.ok]
        latencies = [int(row.latency_ms or 0) for row in items if row.ok]
        if not items:
            status = "unknown"
        elif failures:
            status = "failed"
        else:
            status = "ok"
        result.append(
            {
                "target": target,
                "status": status,
                "latency_ms": int(sum(latencies) / len(latencies)) if latencies else None,
                "ok_nodes": len(items) - len(failures),
                "failed_nodes": len(failures),
                "total_nodes": len(items),
                "checked_at": mon._iso(max((row.checked_at for row in items), default=None)),
            }
        )
    return result
