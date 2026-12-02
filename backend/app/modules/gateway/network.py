"""独立集成网关 SSRF 防护、出站 HTTP、时间/重试工具与响应辅助。"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import random
import socket
import time
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.error import HTTPError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, build_opener
from urllib.request import Request as UrlRequest

from fastapi import Request
from fastapi.responses import JSONResponse

from app.modules.gateway.config import GatewayConfig
from app.modules.gateway.schemas import _error

INSTANCE_TOKEN_HEADER = "x-gateway-instance-token"
ADMIN_TOKEN_HEADER = "x-gateway-token"

_FORBIDDEN_HOST_EXACT = frozenset(
    {"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"}
)
_FORBIDDEN_HOST_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".localdomain",
    ".arpa",
    ".home.arpa",
    ".intranet",
    ".corp",
    ".lan",
)


def _gw_app():
    from app.modules.gateway import app as gateway_app

    return gateway_app


def _iso_from_epoch(epoch: int) -> str:
    return datetime.fromtimestamp(int(epoch), tz=UTC).isoformat().replace("+00:00", "Z")


def _normalize_time_filter(value: str, *, end: bool = False) -> str:
    """把日期/ISO/epoch 统一成 UTC ISO 文本；date-only 的结束时间补齐到当天末尾。"""
    raw = (value or "").strip()
    if not raw:
        return ""
    if raw.isdigit():
        return _iso_from_epoch(int(raw))
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise _error(400, "gateway_time_filter_invalid", f"时间格式无效：{raw}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    if end and "T" not in raw and " " not in raw:
        parsed = parsed.replace(hour=23, minute=59, second=59, microsecond=999999)
    return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _retry_after_seconds(value: str | None) -> int | None:
    """解析 Retry-After（秒或 HTTP-date）；无效返回 None。"""
    raw = (value or "").strip()
    if not raw:
        return None
    if raw.isdigit():
        return max(0, int(raw))
    try:
        parsed = parsedate_to_datetime(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return max(0, int(parsed.timestamp() - time.time()))
    except (TypeError, ValueError, OverflowError):
        return None


def _webhook_retry_delay(cfg: GatewayConfig, attempts: int, retry_after: int | None) -> int:
    """Retry-After 优先；否则指数退避+抖动；始终限制在 [1, max] 秒。"""
    if retry_after is not None:
        return max(1, min(int(cfg.webhook_retry_max_seconds), int(retry_after)))
    exponent = min(max(0, int(attempts) - 1), 20)
    base = max(1, int(cfg.webhook_retry_base_seconds)) * (2**exponent)
    jitter_percent = max(0, min(100, int(cfg.webhook_retry_jitter_percent)))
    if jitter_percent:
        jitter = base * jitter_percent / 100.0
        base = int(base + random.uniform(-jitter, jitter))
    return max(1, min(int(cfg.webhook_retry_max_seconds), int(base)))


def _parse_webhook_receipt(body: bytes) -> dict[str, Any] | None:
    """解析租户 relay 严格 JSON 回执；非对象/非法 JSON 返回 None。"""
    if not body:
        return None
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _receipt_error(receipt: Mapping[str, Any] | None) -> str:
    if not receipt:
        return "tenant relay response is not a JSON receipt"
    reason = str(receipt.get("reason") or "").strip()
    status = str(receipt.get("status") or "").strip()
    return (
        f"tenant relay receipt received={receipt.get('received')} "
        f"duplicate={receipt.get('duplicate')} mapping_missing={receipt.get('mapping_missing')} "
        f"reason={reason or status or 'unknown'}"
    )


def _json_response_error(
    status_code: int,
    code: str,
    message: str,
    *,
    details: Any = None,
    request_id: str = "",
) -> JSONResponse:
    rid = request_id or uuid.uuid4().hex[:16]
    response = JSONResponse(
        status_code=status_code,
        content={
            "error": {"code": code, "message": message, "details": details},
            "request_id": rid,
        },
    )
    response.headers["x-request-id"] = rid
    return response


def _append_query(url: str, extra: Mapping[str, str]) -> str:
    parts = urlsplit(url)
    existing = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)]
    existing_keys = {key for key, _ in existing}
    merged = list(existing)
    for key, value in extra.items():
        if key not in existing_keys:
            merged.append((key, value))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(merged), parts.fragment))


class _NoRedirectHandler(HTTPRedirectHandler):
    """禁用自动重定向，防止租户回调通过 3xx 跳转到内网/元数据地址。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise HTTPError(req.full_url, code, f"Redirect blocked ({code})", headers, fp)


_NO_REDIRECT_OPENER = build_opener(_NoRedirectHandler())


def urlopen(request: UrlRequest, *, timeout: float):
    """带禁重定向策略的默认出站请求入口（测试可 monkeypatch ``gateway_app.urlopen``）。"""
    return _NO_REDIRECT_OPENER.open(request, timeout=timeout)


def _strip_host(hostname: str) -> str:
    host = (hostname or "").strip().lower().rstrip(".")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    return host


def _is_ip_literal(hostname: str) -> bool:
    host = _strip_host(hostname)
    if not host:
        return False
    try:
        ipaddress.ip_address(host.split("%", 1)[0])
        return True
    except ValueError:
        pass
    last_label = host.rsplit(".", 1)[-1]
    if last_label.isdigit():
        return True
    if last_label.startswith("0x"):
        try:
            int(last_label, 16)
            return True
        except ValueError:
            pass
    return False


def _is_forbidden_hostname(hostname: str) -> bool:
    host = _strip_host(hostname)
    if not host or "." not in host:
        return True
    if _is_ip_literal(host):
        return True
    if host in _FORBIDDEN_HOST_EXACT:
        return True
    return host.endswith(_FORBIDDEN_HOST_SUFFIXES)


def _is_public_ip(ip_text: str) -> bool:
    cleaned = (ip_text or "").strip().split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(cleaned)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        if not _is_public_ip(str(ip.ipv4_mapped)):
            return False
    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    )


def _resolve_host_ips(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, int(port), type=socket.SOCK_STREAM)
    ips: list[str] = []
    for info in infos:
        sockaddr = info[4] if len(info) > 4 else ()
        if sockaddr:
            addr = str(sockaddr[0])
            if addr not in ips:
                ips.append(addr)
    return ips


def _safe_callback_url(value: str) -> str:
    candidate = (value or "").strip()
    if not candidate:
        return ""
    parts = urlsplit(candidate)
    if parts.scheme.lower() not in {"http", "https"} or not parts.netloc or not parts.hostname:
        raise _error(400, "gateway_callback_invalid", "实例回调地址必须是 http(s) URL")
    if parts.username is not None or parts.password is not None:
        raise _error(400, "gateway_callback_invalid", "实例回调地址不允许包含内嵌凭据")
    host = _strip_host(parts.hostname)
    if _is_forbidden_hostname(host):
        raise _error(400, "gateway_callback_invalid", "实例回调地址不允许为 IP 或内网域名")
    port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
    try:
        resolved_ips = _gw_app()._resolve_host_ips(host, port)
    except OSError as exc:
        raise _error(400, "gateway_callback_invalid", "实例回调域名解析失败") from exc
    if not resolved_ips or any(not _is_public_ip(ip) for ip in resolved_ips):
        raise _error(400, "gateway_callback_invalid", "实例回调域名解析到非公网地址，已拒绝")
    return candidate


def _request_hash(payload: Mapping[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _extract_instance_token(request: Request) -> str:
    header = (request.headers.get(INSTANCE_TOKEN_HEADER) or "").strip()
    if header:
        return header
    authorization = (request.headers.get("authorization") or "").strip()
    if authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return ""


def _client_ip(request: Request) -> str:
    return (request.client.host if request.client else "")[:64] or ""
