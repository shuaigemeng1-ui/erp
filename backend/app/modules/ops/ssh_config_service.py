"""SSH 凭据管理、主机指纹校验与命令安全策略（由 ops.ssh_service 门面导出）。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
from typing import Any

from app.core.errors import AppError, ErrorCode
from app.modules.ops import repository as ops_repo
from app.modules.ops.instance_service import _iso, _now
from app.modules.ops.models_center import ServerNode

SSH_CONNECT_TIMEOUT_SECONDS = 10
SSH_COMMAND_TIMEOUT_SECONDS = 60
SSH_COMMAND_MAX_OUTPUT_BYTES = 256 * 1024
SSH_SESSION_RECHECK_SECONDS = 30
SSH_WS_IDLE_SECONDS = 15 * 60
SSH_WS_MAX_DURATION_SECONDS = 60 * 60
SSH_FINGERPRINT_ALGORITHM_DEFAULT = "SHA256"

_DANGEROUS_SSH_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\brm\s+-[^\n]*r[^\n]*f[^\n]*(?:/(?:\s|$|\*)|/\*)"),
    re.compile(r"(?i)\bmkfs(?:\.[a-z0-9]+)?\b"),
    re.compile(r"(?i)\bdd\s+if="),
    re.compile(r":\(\)\s*\{"),
    re.compile(r"(?i)\b(?:shutdown|reboot|halt|poweroff|init\s+[06])\b"),
    re.compile(r"(?i)(?:curl|wget)[^\n|]*\|\s*(?:sh|bash)\b"),
    re.compile(r"(?i)(?:^|\s)/etc/shadow\b"),
    re.compile(r"(?i)\bpasswd\b"),
)

_SSH_SECRET_FLAG_RE = re.compile(
    r"(?i)(--?(?:password|passwd|pass|token|secret|api[-_]?key|access[-_]?key|private[-_]?key)(?:[=\s]+))(\S+)"
)
_SSH_SECRET_ASSIGN_RE = re.compile(
    r"(?i)\b(password|passwd|pwd|token|secret|api[-_]?key|access[-_]?key|authorization|credential)(\s*[:=]\s*)(\S+)"
)
_SSH_SHORT_PASSWORD_RE = re.compile(r"(?<![\w-])-p([^\s;|&'\"]+)")
_SSH_URL_CREDENTIAL_RE = re.compile(r"(://[^:/\s@]+:)([^@/\s]+)(@)")
_SSH_AUTH_HEADER_RE = re.compile(
    r"(?i)\b(authorization|proxy-authorization)(\s*[:=]\s*)(\S+(?:\s+\S+)?)"
)
_SSH_BEARER_RE = re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._\-]+")


def validate_ssh_command(command: str) -> None:
    """校验非交互 SSH 命令是否符合平台安全策略（高危拦截 + 可选前缀白名单）。"""
    from app.core.config import settings

    text = str(command or "").strip()
    if not text:
        raise AppError(ErrorCode.VALIDATION_ERROR, "SSH 命令不能为空")
    for pattern in _DANGEROUS_SSH_PATTERNS:
        if pattern.search(text):
            raise AppError(ErrorCode.VALIDATION_ERROR, "命令包含高危操作，已被安全策略拦截")
    raw_prefixes = (settings.ssh_exec_allowlist_prefixes or "").strip()
    if raw_prefixes:
        prefixes = [item.strip() for item in raw_prefixes.split(",") if item.strip()]
        if prefixes and not any(
            text == prefix or text.startswith(prefix + " ") or text.startswith(prefix + "\t")
            for prefix in prefixes
        ):
            raise AppError(ErrorCode.VALIDATION_ERROR, "命令不在平台允许的 SSH 命令白名单前缀内")


def ssh_key_fingerprint(key) -> tuple[str, str]:
    """计算 Paramiko PKey 的 OpenSSH 风格 SHA256 指纹：``SHA256:<base64>``。"""
    digest = hashlib.sha256(key.asbytes()).digest()
    encoded = base64.b64encode(digest).decode("ascii").rstrip("=")
    get_name = getattr(key, "get_name", None)
    algorithm = str(get_name() if callable(get_name) else SSH_FINGERPRINT_ALGORITHM_DEFAULT)
    return f"SHA256:{encoded}", (algorithm or SSH_FINGERPRINT_ALGORITHM_DEFAULT)[:16]


def sanitize_ssh_command(command: str, *, limit: int = 500) -> str:
    """审计用命令脱敏：密码/Token/URL 凭据/Bearer 值替换为 ``***``，并压缩空白/截断。"""
    text = str(command or "")
    text = _SSH_SECRET_FLAG_RE.sub(lambda match: match.group(1) + "***", text)
    text = _SSH_AUTH_HEADER_RE.sub(
        lambda match: match.group(1) + match.group(2) + "***", text
    )
    text = _SSH_BEARER_RE.sub(lambda match: match.group(1) + "***", text)
    text = _SSH_SECRET_ASSIGN_RE.sub(lambda match: match.group(1) + "=***", text)
    text = _SSH_SHORT_PASSWORD_RE.sub(lambda match: "-p***", text)
    text = _SSH_URL_CREDENTIAL_RE.sub(lambda match: match.group(1) + "***" + match.group(3), text)
    text = " ".join(text.split())
    return text[: max(1, int(limit))]


def _sanitize_ssh_error(exc: BaseException) -> str:
    return sanitize_ssh_command(str(exc), limit=300)


def _new_ssh_host_key_policy(expected_fingerprint: str = ""):
    """连接前校验主机指纹的 Paramiko 策略（在认证之前调用，不匹配直接拒绝）。"""
    import paramiko

    class _HostKeyPolicy(paramiko.MissingHostKeyPolicy):
        def __init__(self) -> None:
            self.expected = (expected_fingerprint or "").strip()
            self.fingerprint = ""
            self.algorithm = ""
            self.mismatch = False

        def missing_host_key(self, client, hostname, key) -> None:  # noqa: ANN001 - Paramiko 接口
            self.fingerprint, self.algorithm = ssh_key_fingerprint(key)
            if self.expected and not hmac.compare_digest(self.expected, self.fingerprint):
                self.mismatch = True
                raise paramiko.SSHException("SSH 主机指纹不匹配")

    return _HostKeyPolicy()


def _ssh_node(center, node_id: int) -> ServerNode:
    node = ops_repo.get_node(center, node_id)
    if node is None:
        raise AppError(ErrorCode.NOT_FOUND, "服务器节点不存在")
    return node


def _detected_ssh_host(node: ServerNode) -> str:
    """Agent 观测/配置的 IP：仅用于页面展示，绝不作为 SSH 连接目标回退。"""
    if node.observed_public_ip:
        return node.observed_public_ip
    if node.configured_public_ip:
        return node.configured_public_ip
    ips = node.internal_ips or []
    return ips[0] if ips else ""


def _record_ssh_audit(
    center,
    node: ServerNode,
    action: str,
    *,
    actor_user_id: int | None,
    request_id: str = "",
    ip: str = "",
    summary: str = "",
    payload: dict[str, Any] | None = None,
) -> None:
    """写平台审计（连接 / 命令 / 终端 / 指纹），不提交事务。"""
    from app.shared.platform_audit import record_platform_audit

    record_platform_audit(
        center,
        actor_user_id=actor_user_id,
        action=action,
        resource_type="server_node",
        resource_id=int(node.id),
        tenant_id=int(node.tenant_id),
        summary=(summary or action)[:255],
        payload=payload,
        request_id=request_id,
        ip=ip,
    )


def get_ssh_config(center, node_id: int) -> dict[str, Any]:
    """读取 SSH 配置（不返回密码；指纹只读展示）。"""
    from app.core.security import decrypt_secret

    node = _ssh_node(center, node_id)
    username = ""
    if node.ssh_username_cipher:
        try:
            username = decrypt_secret(node.ssh_username_cipher)
        except Exception:
            username = ""
    fingerprint = node.ssh_host_fingerprint or ""
    return {
        "host": node.ssh_host or "",
        "detected_host": _detected_ssh_host(node),
        "port": int(node.ssh_port or 22),
        "username": username,
        "has_password": bool(node.ssh_password_cipher),
        "host_configured": bool((node.ssh_host or "").strip()),
        "credentials_configured": bool(node.ssh_username_cipher and node.ssh_password_cipher),
        "ssh_host_fingerprint": fingerprint,
        "ssh_fingerprint_algorithm": node.ssh_fingerprint_algorithm or "",
        "ssh_host_fingerprint_verified_at": _iso(node.ssh_host_fingerprint_verified_at),
        "fingerprint_status": "verified" if fingerprint else "unverified",
    }


def save_ssh_config(
    center,
    node_id: int,
    payload,
    *,
    actor_user_id: int,
    request_id: str = "",
    ip: str = "",
) -> dict[str, Any]:
    """保存 SSH 显式目标/账号；主机或端口变化时清空旧主机指纹（需重新记录）。"""
    from app.core.security import encrypt_secret

    node = _ssh_node(center, node_id)
    old_host = node.ssh_host or ""
    old_port = int(node.ssh_port or 22)
    new_host = (payload.host or "").strip()
    new_port = int(payload.port or 22)
    target_changed = (old_host, old_port) != (new_host, new_port)

    fingerprint_cleared = False
    previous_fingerprint = node.ssh_host_fingerprint or ""
    if target_changed and previous_fingerprint:
        node.ssh_host_fingerprint = ""
        node.ssh_host_fingerprint_verified_at = None
        node.ssh_fingerprint_algorithm = SSH_FINGERPRINT_ALGORITHM_DEFAULT
        fingerprint_cleared = True

    explicit_fingerprint = getattr(payload, "ssh_host_fingerprint", None)
    if explicit_fingerprint is not None:
        cleaned_fp = explicit_fingerprint.strip()
        if cleaned_fp:
            node.ssh_host_fingerprint = cleaned_fp[:128]
            node.ssh_host_fingerprint_verified_at = _now()
            node.ssh_fingerprint_algorithm = SSH_FINGERPRINT_ALGORITHM_DEFAULT
            fingerprint_cleared = False
        elif node.ssh_host_fingerprint:
            node.ssh_host_fingerprint = ""
            node.ssh_host_fingerprint_verified_at = None
            node.ssh_fingerprint_algorithm = SSH_FINGERPRINT_ALGORITHM_DEFAULT
            fingerprint_cleared = True

    node.ssh_host = new_host
    node.ssh_port = new_port
    username_changed = payload.username is not None
    password_changed = payload.password is not None
    if payload.username is not None:
        node.ssh_username_cipher = (
            encrypt_secret(payload.username.strip()) if payload.username.strip() else ""
        )
    if payload.password is not None:
        node.ssh_password_cipher = encrypt_secret(payload.password) if payload.password else ""
    center.add(node)
    _record_ssh_audit(
        center,
        node,
        "ssh.config.update",
        actor_user_id=actor_user_id,
        request_id=request_id,
        ip=ip,
        summary=f"更新 SSH 配置：{(new_host or '未配置')}:{new_port}",
        payload={
            "host": new_host,
            "port": new_port,
            "target_changed": target_changed,
            "username_changed": username_changed,
            "password_changed": password_changed,
            "fingerprint_cleared": fingerprint_cleared,
        },
    )
    if fingerprint_cleared:
        _record_ssh_audit(
            center,
            node,
            "ssh.fingerprint.reset",
            actor_user_id=actor_user_id,
            request_id=request_id,
            ip=ip,
            summary="SSH 目标变更，旧主机指纹已清空",
            payload={
                "reason": "target_changed",
                "previous_fingerprint": previous_fingerprint[:128],
                "host": new_host,
                "port": new_port,
            },
        )
    center.commit()
    return get_ssh_config(center, node_id)


def confirm_ssh_fingerprint_manual(
    center,
    node_id: int,
    fingerprint: str,
    *,
    actor_user_id: int,
    request_id: str = "",
    ip: str = "",
) -> dict[str, Any]:
    """管理员显式预置或确认服务器 SSH 主机指纹（行锁保护，禁用盲目 TOFU）。"""
    cleaned = (fingerprint or "").strip()
    if not cleaned:
        raise AppError(ErrorCode.VALIDATION_ERROR, "SSH 主机指纹不能为空")
    node = ops_repo.get_node(center, node_id, lock=True)
    if node is None:
        raise AppError(ErrorCode.NOT_FOUND, "服务器节点不存在")
    previous = node.ssh_host_fingerprint or ""
    node.ssh_host_fingerprint = cleaned[:128]
    node.ssh_fingerprint_algorithm = SSH_FINGERPRINT_ALGORITHM_DEFAULT
    node.ssh_host_fingerprint_verified_at = _now()
    center.add(node)
    _record_ssh_audit(
        center,
        node,
        "ssh.fingerprint.confirm",
        actor_user_id=actor_user_id,
        request_id=request_id,
        ip=ip,
        summary="管理员显式确认 SSH 主机指纹",
        payload={
            "previous_fingerprint": previous[:128],
            "fingerprint": cleaned[:128],
            "host": node.ssh_host or "",
            "port": int(node.ssh_port or 22),
        },
    )
    center.commit()
    return get_ssh_config(center, node_id)


def reset_ssh_host_fingerprint(
    center,
    node_id: int,
    *,
    actor_user_id: int,
    request_id: str = "",
    ip: str = "",
) -> dict[str, Any]:
    """管理员重置 SSH 主机指纹：仅清空指纹三字段，不动 host/port/账号密码。"""
    node = _ssh_node(center, node_id)
    previous = node.ssh_host_fingerprint or ""
    node.ssh_host_fingerprint = ""
    node.ssh_host_fingerprint_verified_at = None
    node.ssh_fingerprint_algorithm = SSH_FINGERPRINT_ALGORITHM_DEFAULT
    center.add(node)
    _record_ssh_audit(
        center,
        node,
        "ssh.fingerprint.reset",
        actor_user_id=actor_user_id,
        request_id=request_id,
        ip=ip,
        summary="管理员重置 SSH 主机指纹",
        payload={
            "reason": "admin_reset",
            "previous_fingerprint": previous[:128],
            "host": node.ssh_host or "",
            "port": int(node.ssh_port or 22),
        },
    )
    center.commit()
    config = get_ssh_config(center, node_id)
    config["reset"] = True
    return config


def ssh_connect_params(center, node_id: int) -> dict[str, Any]:
    """SSH 连接参数：主机只取管理员显式配置的 ``ssh_host``，禁止回退 Agent 上报 IP。"""
    from app.core.security import decrypt_secret

    node = _ssh_node(center, node_id)
    host = (node.ssh_host or "").strip()
    if not host:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "请先显式配置服务器 SSH 主机地址（不会使用 Agent 上报 IP 自动回退）",
        )
    if not node.ssh_username_cipher or not node.ssh_password_cipher:
        raise AppError(ErrorCode.VALIDATION_ERROR, "请先保存 SSH 账号和密码")
    try:
        username = decrypt_secret(node.ssh_username_cipher)
        password = decrypt_secret(node.ssh_password_cipher)
    except Exception:
        raise AppError(ErrorCode.VALIDATION_ERROR, "SSH 凭据无法解密，请重新保存") from None
    return {
        "host": host,
        "port": int(node.ssh_port or 22),
        "username": username,
        "password": password,
        "node_id": int(node.id),
    }


def ssh_prepare_terminal(node_id: int) -> dict[str, Any]:
    """WebSocket 连接前准备（独立中心库 Session，供线程池调用）。"""
    from app.db.session import center_session

    with center_session() as center:
        return ssh_connect_params(center, node_id)


def confirm_ssh_host_fingerprint(
    center,
    node: ServerNode,
    fingerprint: str,
    algorithm: str,
    *,
    actor_user_id: int | None,
    request_id: str = "",
    ip: str = "",
    host: str = "",
) -> dict[str, Any]:
    """核验主机指纹：默认禁用盲目 TOFU，除非开启 ``SSH_ALLOW_TOFU``。"""
    from app.core.config import settings

    actual = (fingerprint or "").strip()
    if not actual:
        raise AppError(ErrorCode.SERVICE_UNAVAILABLE, "SSH 服务端未返回主机指纹，已拒绝连接")
    if getattr(node, "id", None):
        locked = ops_repo.get_node(center, int(node.id), lock=True)
        if locked is not None:
            node = locked
    actual_algorithm = (algorithm or SSH_FINGERPRINT_ALGORITHM_DEFAULT)[:16]
    stored = (node.ssh_host_fingerprint or "").strip()
    target = host or node.ssh_host or ""
    if stored:
        if not hmac.compare_digest(stored, actual):
            _record_ssh_audit(
                center,
                node,
                "ssh.fingerprint.mismatch",
                actor_user_id=actor_user_id,
                request_id=request_id,
                ip=ip,
                summary="SSH 主机指纹不匹配，拒绝连接",
                payload={
                    "host": target,
                    "expected": stored[:128],
                    "actual": actual[:128],
                    "algorithm": actual_algorithm,
                },
            )
            center.commit()
            raise AppError(
                ErrorCode.CONFLICT,
                "SSH 主机指纹不匹配，已拒绝连接；如确认服务器变更，请管理员核对后重置指纹",
                details={
                    "reason": "fingerprint_mismatch",
                    "expected": stored[:128],
                    "actual": actual[:128],
                    "algorithm": actual_algorithm,
                    "host": target,
                },
            )
        return {
            "recorded": False,
            "fingerprint": stored,
            "algorithm": node.ssh_fingerprint_algorithm or actual_algorithm,
        }

    if not settings.ssh_allow_tofu:
        raise AppError(
            ErrorCode.CONFLICT,
            "节点尚未预置 SSH 主机指纹，已禁用首次自动信任（TOFU），请先配置或确认主机指纹",
            details={
                "reason": "fingerprint_required",
                "actual": actual[:128],
                "algorithm": actual_algorithm,
                "host": target,
            },
        )

    node.ssh_host_fingerprint = actual[:128]
    node.ssh_fingerprint_algorithm = actual_algorithm
    node.ssh_host_fingerprint_verified_at = _now()
    center.add(node)
    _record_ssh_audit(
        center,
        node,
        "ssh.fingerprint.recorded",
        actor_user_id=actor_user_id,
        request_id=request_id,
        ip=ip,
        summary="首次连接记录 SSH 主机指纹",
        payload={
            "host": target,
            "fingerprint": actual[:128],
            "algorithm": actual_algorithm,
        },
    )
    center.commit()
    return {"recorded": True, "fingerprint": actual[:128], "algorithm": actual_algorithm}
