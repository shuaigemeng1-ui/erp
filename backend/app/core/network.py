"""出站网络目标与 SSRF 防护校验（域名、IP 字面量与 DNS 解析校验）。"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from typing import Any, Final
from urllib.parse import urlsplit

FORBIDDEN_HOST_EXACT: Final[frozenset[str]] = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
    }
)

FORBIDDEN_HOST_SUFFIXES: Final[tuple[str, ...]] = (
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


class UnsafeNetworkTargetError(ValueError):
    """目标主机或解析 IP 落入内网/保留/本地范围时抛出。"""


def _strip_host(hostname: str) -> str:
    host = (hostname or "").strip().lower().rstrip(".")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    return host


def is_ip_literal(hostname: str) -> bool:
    """判断主机名是否为 IPv4/IPv6 字面量或全数字末段（如 127.1 / 0177.0.0.1 / 0x7f.0.0.1）。"""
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


def is_forbidden_hostname(hostname: str) -> bool:
    """拒绝 IP 字面量、单标签主机名及本机/内网保留域名。"""
    host = _strip_host(hostname)
    if not host or "." not in host:
        return True
    if is_ip_literal(host):
        return True
    if host in FORBIDDEN_HOST_EXACT:
        return True
    return host.endswith(FORBIDDEN_HOST_SUFFIXES)


def is_public_ip(ip_text: str) -> bool:
    """仅当 IP 为公网单播地址时返回 True（拒绝私有、环回、链路本地、保留、组播、未指定与 CGNAT）。"""
    cleaned = (ip_text or "").strip().split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(cleaned)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        if not is_public_ip(str(ip.ipv4_mapped)):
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


def resolve_and_validate_public_host(
    hostname: str,
    port: int = 443,
    *,
    resolver: Callable[..., list[Any]] | None = None,
) -> list[str]:
    """解析域名并校验全部返回 IP 均为公网地址；任一异常或私网 IP 即拒绝。"""
    host = _strip_host(hostname)
    if is_forbidden_hostname(host):
        raise UnsafeNetworkTargetError(f"不允许访问内网、本地或 IP 目标：{hostname}")
    lookup = resolver or socket.getaddrinfo
    try:
        infos = lookup(host, int(port), type=socket.SOCK_STREAM)
    except OSError as exc:
        raise UnsafeNetworkTargetError(f"目标域名解析失败：{host}") from exc
    resolved: list[str] = []
    for info in infos:
        sockaddr = info[4] if len(info) > 4 else ()
        if not sockaddr:
            continue
        ip_str = str(sockaddr[0])
        if not is_public_ip(ip_str):
            raise UnsafeNetworkTargetError(f"目标域名解析到非公网地址，已阻断：{host}")
        if ip_str not in resolved:
            resolved.append(ip_str)
    if not resolved:
        raise UnsafeNetworkTargetError(f"目标域名未返回可用公网地址：{host}")
    return resolved


def validate_public_url(
    url: str,
    *,
    allowed_schemes: frozenset[str] = frozenset({"https", "http"}),
    resolve_dns: bool = True,
    resolver: Callable[..., list[Any]] | None = None,
) -> str:
    """校验出站 URL 协议、主机名与 DNS 解析 IP 均为公网地址。"""
    candidate = (url or "").strip()
    parts = urlsplit(candidate)
    if parts.scheme.lower() not in allowed_schemes or not parts.netloc or not parts.hostname:
        raise UnsafeNetworkTargetError("URL 协议或主机格式无效")
    if parts.username is not None or parts.password is not None:
        raise UnsafeNetworkTargetError("URL 不允许包含内嵌凭据")
    host = _strip_host(parts.hostname)
    if is_forbidden_hostname(host):
        raise UnsafeNetworkTargetError("URL 目标不允许为 IP 或内网域名")
    if resolve_dns:
        port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
        resolve_and_validate_public_host(host, port, resolver=resolver)
    return candidate


__all__ = [
    "FORBIDDEN_HOST_EXACT",
    "FORBIDDEN_HOST_SUFFIXES",
    "UnsafeNetworkTargetError",
    "is_forbidden_hostname",
    "is_ip_literal",
    "is_public_ip",
    "resolve_and_validate_public_host",
    "validate_public_url",
]
