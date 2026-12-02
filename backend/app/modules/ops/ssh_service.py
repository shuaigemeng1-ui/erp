"""SSH 命令执行、交互终端与 WebSocket 会话复核（配置与指纹已拆分至 ssh_config_service）。"""

from __future__ import annotations

import hashlib
import time
from typing import Any

from app.core.errors import AppError, ErrorCode
from app.modules.ops import repository as ops_repo
from app.modules.ops.models_center import ServerNode
from app.modules.ops.ssh_config_service import (
    SSH_COMMAND_MAX_OUTPUT_BYTES as SSH_COMMAND_MAX_OUTPUT_BYTES,
)
from app.modules.ops.ssh_config_service import (
    SSH_COMMAND_TIMEOUT_SECONDS,
    SSH_CONNECT_TIMEOUT_SECONDS,
    SSH_FINGERPRINT_ALGORITHM_DEFAULT,
    SSH_SESSION_RECHECK_SECONDS,
    SSH_WS_IDLE_SECONDS,
    SSH_WS_MAX_DURATION_SECONDS,
    confirm_ssh_fingerprint_manual,
    confirm_ssh_host_fingerprint,
    get_ssh_config,
    reset_ssh_host_fingerprint,
    sanitize_ssh_command,
    save_ssh_config,
    ssh_connect_params,
    ssh_key_fingerprint,
    ssh_prepare_terminal,
    validate_ssh_command,
)
from app.modules.ops.ssh_config_service import (
    _detected_ssh_host as _detected_ssh_host,
)
from app.modules.ops.ssh_config_service import (
    _new_ssh_host_key_policy as _new_ssh_host_key_policy,
)
from app.modules.ops.ssh_config_service import (
    _record_ssh_audit as _record_ssh_audit,
)
from app.modules.ops.ssh_config_service import (
    _sanitize_ssh_error as _sanitize_ssh_error,
)
from app.modules.ops.ssh_config_service import (
    _ssh_node as _ssh_node,
)


def _open_ssh_client(
    center,
    node: ServerNode,
    params: dict[str, Any],
    *,
    actor_user_id: int | None,
    request_id: str = "",
    ip: str = "",
    purpose: str = "command",
):
    """建立 SSH 连接：认证前校验主机指纹，默认禁止未预置指纹的 TOFU。"""
    from app.core.config import settings

    expected = (node.ssh_host_fingerprint or "").strip()
    if not expected and not settings.ssh_allow_tofu:
        _record_ssh_audit(
            center,
            node,
            "ssh.fingerprint.required",
            actor_user_id=actor_user_id,
            request_id=request_id,
            ip=ip,
            summary="节点未预置 SSH 主机指纹，拒绝建立连接",
            payload={"host": params["host"], "port": int(params["port"]), "purpose": purpose},
        )
        center.commit()
        raise AppError(
            ErrorCode.CONFLICT,
            "节点尚未预置 SSH 主机指纹，请先配置或确认主机指纹后再连接",
            details={"reason": "fingerprint_required", "host": params["host"]},
        )
    try:
        import paramiko
    except ImportError:
        raise AppError(ErrorCode.SERVICE_UNAVAILABLE, "服务器缺少 SSH 依赖") from None

    from app.modules.ops import service as ops_service

    timeout = getattr(ops_service, "SSH_CONNECT_TIMEOUT_SECONDS", SSH_CONNECT_TIMEOUT_SECONDS)
    policy = _new_ssh_host_key_policy(expected)
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(policy)
    started = time.perf_counter()
    try:
        client.connect(
            hostname=params["host"],
            port=int(params["port"]),
            username=params["username"],
            password=params["password"],
            timeout=timeout,
            banner_timeout=timeout,
            auth_timeout=timeout,
            allow_agent=False,
            look_for_keys=False,
        )
    except Exception as exc:  # noqa: BLE001 - 统一转受控错误
        try:
            client.close()
        except Exception:
            pass
        duration_ms = int((time.perf_counter() - started) * 1000)
        if policy.mismatch:
            _record_ssh_audit(
                center,
                node,
                "ssh.fingerprint.mismatch",
                actor_user_id=actor_user_id,
                request_id=request_id,
                ip=ip,
                summary="SSH 主机指纹不匹配，拒绝连接",
                payload={
                    "host": params["host"],
                    "port": int(params["port"]),
                    "purpose": purpose,
                    "expected": expected[:128],
                    "actual": (policy.fingerprint or "")[:128],
                    "algorithm": policy.algorithm or "",
                },
            )
            center.commit()
            raise AppError(
                ErrorCode.CONFLICT,
                "SSH 主机指纹不匹配，已拒绝连接；如确认服务器变更，请管理员核对后重置指纹",
                details={
                    "reason": "fingerprint_mismatch",
                    "expected": expected[:128],
                    "actual": (policy.fingerprint or "")[:128],
                    "algorithm": policy.algorithm or "",
                    "host": params["host"],
                },
            ) from None
        error = _sanitize_ssh_error(exc)
        _record_ssh_audit(
            center,
            node,
            "ssh.connect.failed",
            actor_user_id=actor_user_id,
            request_id=request_id,
            ip=ip,
            summary="SSH 连接失败",
            payload={
                "host": params["host"],
                "port": int(params["port"]),
                "purpose": purpose,
                "error": error,
                "duration_ms": duration_ms,
            },
        )
        center.commit()
        raise AppError(ErrorCode.SERVICE_UNAVAILABLE, f"SSH 连接失败：{error}") from None

    info = confirm_ssh_host_fingerprint(
        center,
        node,
        policy.fingerprint,
        policy.algorithm,
        actor_user_id=actor_user_id,
        request_id=request_id,
        ip=ip,
        host=params["host"],
    )
    _record_ssh_audit(
        center,
        node,
        "ssh.connect",
        actor_user_id=actor_user_id,
        request_id=request_id,
        ip=ip,
        summary=f"SSH 连接成功：{params['host']}",
        payload={
            "host": params["host"],
            "port": int(params["port"]),
            "purpose": purpose,
            "fingerprint": info["fingerprint"],
            "algorithm": info["algorithm"],
            "fingerprint_recorded": bool(info.get("recorded")),
            "duration_ms": int((time.perf_counter() - started) * 1000),
        },
    )
    center.commit()
    return client, params, info


def _read_channel_bounded(channel, stdout, stderr, *, timeout_seconds: float) -> tuple[str, int]:
    """受总墙钟超时与输出字节上限保护地读取 SSH stdout/stderr。"""
    if not (hasattr(channel, "recv_ready") and hasattr(channel, "recv")):
        raw = stdout.read() + stderr.read()
        if len(raw) > SSH_COMMAND_MAX_OUTPUT_BYTES:
            raw = raw[-SSH_COMMAND_MAX_OUTPUT_BYTES:]
        return raw.decode("utf-8", "replace"), int(channel.recv_exit_status())

    deadline = time.monotonic() + max(1.0, float(timeout_seconds))
    chunks = bytearray()
    while True:
        progressed = False
        while channel.recv_ready():
            progressed = True
            data = channel.recv(4096)
            if data:
                chunks.extend(data)
                if len(chunks) > SSH_COMMAND_MAX_OUTPUT_BYTES:
                    del chunks[:-SSH_COMMAND_MAX_OUTPUT_BYTES]
        while hasattr(channel, "recv_stderr_ready") and channel.recv_stderr_ready():
            progressed = True
            data = channel.recv_stderr(4096)
            if data:
                chunks.extend(data)
                if len(chunks) > SSH_COMMAND_MAX_OUTPUT_BYTES:
                    del chunks[:-SSH_COMMAND_MAX_OUTPUT_BYTES]
        if (
            channel.exit_status_ready()
            and not channel.recv_ready()
            and not (hasattr(channel, "recv_stderr_ready") and channel.recv_stderr_ready())
        ):
            break
        if time.monotonic() >= deadline:
            raise TimeoutError("SSH 命令执行超过总时长上限")
        if not progressed:
            time.sleep(0.05)
    return bytes(chunks).decode("utf-8", "replace"), int(channel.recv_exit_status())


def ssh_execute(
    center,
    node_id: int,
    command: str,
    *,
    actor_user_id: int | None = None,
    request_id: str = "",
    ip: str = "",
) -> dict[str, Any]:
    """非交互命令执行：线程池由调用方（FastAPI sync 路由）保证；连接/命令/断开写审计。"""
    from app.modules.ops import service as ops_service

    validate_ssh_command(command)
    node = _ssh_node(center, node_id)
    params = ssh_connect_params(center, node_id)
    sanitized = sanitize_ssh_command(command)
    command_sha256 = hashlib.sha256(str(command or "").encode("utf-8")).hexdigest()
    started = time.perf_counter()
    open_client = getattr(ops_service, "_open_ssh_client", _open_ssh_client)
    cmd_timeout = getattr(ops_service, "SSH_COMMAND_TIMEOUT_SECONDS", SSH_COMMAND_TIMEOUT_SECONDS)
    client, params, info = open_client(
        center,
        node,
        params,
        actor_user_id=actor_user_id,
        request_id=request_id,
        ip=ip,
        purpose="command",
    )
    output = ""
    exit_status: int | None = None
    error = ""
    try:
        _, stdout, stderr = client.exec_command(command, timeout=cmd_timeout)
        output, exit_status = _read_channel_bounded(
            stdout.channel, stdout, stderr, timeout_seconds=float(cmd_timeout)
        )
    except Exception as exc:  # noqa: BLE001 - 返回受控错误给平台管理员
        error = _sanitize_ssh_error(exc)
    finally:
        duration_ms = int((time.perf_counter() - started) * 1000)
        try:
            client.close()
        except Exception:
            pass
        _record_ssh_audit(
            center,
            node,
            "ssh.command",
            actor_user_id=actor_user_id,
            request_id=request_id,
            ip=ip,
            summary=f"SSH 执行命令（exit={exit_status if exit_status is not None else 'error'}）",
            payload={
                "host": params["host"],
                "port": int(params["port"]),
                "command": sanitized,
                "command_sha256": command_sha256,
                "exit_status": exit_status,
                "duration_ms": duration_ms,
                "fingerprint": info["fingerprint"],
                "error": error,
            },
        )
        _record_ssh_audit(
            center,
            node,
            "ssh.disconnect",
            actor_user_id=actor_user_id,
            request_id=request_id,
            ip=ip,
            summary="SSH 连接已关闭（命令执行结束）",
            payload={
                "host": params["host"],
                "port": int(params["port"]),
                "reason": "command_completed" if not error else "command_error",
                "duration_ms": duration_ms,
            },
        )
        center.commit()
    if error:
        raise AppError(ErrorCode.SERVICE_UNAVAILABLE, f"SSH 执行失败：{error}")
    return {
        "output": output[-20000:],
        "exit_status": int(exit_status or 0),
        "host": params["host"],
        "fingerprint": info["fingerprint"],
        "algorithm": info["algorithm"],
    }


def ssh_open_terminal(
    node_id: int,
    *,
    actor_user_id: int,
    request_id: str = "",
    ip: str = "",
) -> dict[str, Any]:
    """打开交互式 SSH 终端（阻塞调用，WebSocket 侧通过线程池执行）。"""
    from app.db.session import center_session
    from app.modules.ops import service as ops_service

    open_client = getattr(ops_service, "_open_ssh_client", _open_ssh_client)
    with center_session() as center:
        node = _ssh_node(center, node_id)
        params = ssh_connect_params(center, node_id)
        client, params, info = open_client(
            center,
            node,
            params,
            actor_user_id=actor_user_id,
            request_id=request_id,
            ip=ip,
            purpose="terminal",
        )
        try:
            channel = client.invoke_shell(term="xterm-256color", width=120, height=32)
            channel.settimeout(0.2)
        except Exception as exc:  # noqa: BLE001
            try:
                client.close()
            except Exception:
                pass
            error = _sanitize_ssh_error(exc)
            _record_ssh_audit(
                center,
                node,
                "ssh.terminal.open.failed",
                actor_user_id=actor_user_id,
                request_id=request_id,
                ip=ip,
                summary="SSH 交互终端打开失败",
                payload={"host": params["host"], "port": int(params["port"]), "error": error},
            )
            center.commit()
            raise AppError(
                ErrorCode.SERVICE_UNAVAILABLE, f"SSH 交互终端打开失败：{error}"
            ) from None
        _record_ssh_audit(
            center,
            node,
            "ssh.terminal.open",
            actor_user_id=actor_user_id,
            request_id=request_id,
            ip=ip,
            summary=f"打开交互式 SSH 终端：{params['host']}",
            payload={
                "host": params["host"],
                "port": int(params["port"]),
                "fingerprint": info["fingerprint"],
                "algorithm": info["algorithm"],
            },
        )
        center.commit()
        return {
            "node_id": int(node.id),
            "client": client,
            "channel": channel,
            "host": params["host"],
            "port": int(params["port"]),
            "fingerprint": info["fingerprint"],
            "algorithm": info["algorithm"],
        }


def ssh_close_terminal(
    resources: dict[str, Any],
    *,
    actor_user_id: int,
    request_id: str = "",
    ip: str = "",
    reason: str = "client_closed",
    duration_seconds: int = 0,
    input_bytes: int = 0,
) -> None:
    """关闭交互式 SSH 终端并写终端关闭 / 断开审计（阻塞调用，线程池执行）。"""
    client = resources.get("client")
    channel = resources.get("channel")
    try:
        if channel is not None:
            channel.close()
    except Exception:
        pass
    try:
        if client is not None:
            client.close()
    except Exception:
        pass
    node_id = resources.get("node_id")
    if not node_id:
        return
    from app.db.session import center_session

    with center_session() as center:
        node = ops_repo.get_node(center, int(node_id))
        if node is None:
            return
        _record_ssh_audit(
            center,
            node,
            "ssh.terminal.close",
            actor_user_id=actor_user_id,
            request_id=request_id,
            ip=ip,
            summary=f"关闭交互式 SSH 终端（{reason}）",
            payload={
                "host": resources.get("host", ""),
                "reason": reason,
                "duration_seconds": int(duration_seconds),
                "input_bytes": int(input_bytes),
                "fingerprint": resources.get("fingerprint", ""),
            },
        )
        _record_ssh_audit(
            center,
            node,
            "ssh.disconnect",
            actor_user_id=actor_user_id,
            request_id=request_id,
            ip=ip,
            summary=f"SSH 连接已断开（{reason}）",
            payload={
                "host": resources.get("host", ""),
                "reason": reason,
                "duration_seconds": int(duration_seconds),
            },
        )
        center.commit()


# --------------------------------------------------------------------------- WebSocket 会话复核
def _read_ws_session(session_id: str) -> dict[str, Any] | None:
    from app.core.redis import read_session

    return read_session(session_id)


def _load_ws_user(user_id: int):
    from app.db.session import center_session
    from app.modules.identity.service import load_authenticated_user

    with center_session() as center:
        return load_authenticated_user(center, user_id)


def load_platform_ssh_user(user_id: int):
    """WebSocket 初始鉴权：加载用户并复核平台管理员身份（线程池调用）。"""
    from app.modules.ops import service as ops_service

    loader = getattr(ops_service, "_load_ws_user", _load_ws_user)
    return loader(user_id)


def ssh_session_recheck(session_id: str, user_id: int) -> tuple[bool, str]:
    """每 30s 复核：会话仍有效、账号 active、仍具平台管理员权限。

    返回 ``(ok, reason)``；reason 取值：session_revoked / account_disabled /
    permission_revoked。撤权/注销后 WebSocket 必须关闭连接。
    """
    from app.core.auth import session_scope
    from app.modules.ops import service as ops_service

    read_ws = getattr(ops_service, "_read_ws_session", _read_ws_session)
    load_user = getattr(ops_service, "_load_ws_user", _load_ws_user)
    payload = read_ws(session_id)
    if not payload:
        return False, "session_revoked"
    if int(payload.get("user_id") or 0) != int(user_id):
        return False, "session_revoked"
    if session_scope(payload) != "platform":
        return False, "session_revoked"
    user = load_user(int(user_id))
    if user is None:
        return False, "account_disabled"
    if user.status != "active":
        return False, "account_disabled"
    if not user.is_platform_admin:
        return False, "permission_revoked"
    return True, ""


__all__ = [
    "SSH_COMMAND_TIMEOUT_SECONDS",
    "SSH_CONNECT_TIMEOUT_SECONDS",
    "SSH_FINGERPRINT_ALGORITHM_DEFAULT",
    "SSH_SESSION_RECHECK_SECONDS",
    "SSH_WS_IDLE_SECONDS",
    "SSH_WS_MAX_DURATION_SECONDS",
    "_detected_ssh_host",
    "_load_ws_user",
    "_new_ssh_host_key_policy",
    "_open_ssh_client",
    "_read_channel_bounded",
    "_read_ws_session",
    "_record_ssh_audit",
    "_sanitize_ssh_error",
    "_ssh_node",
    "confirm_ssh_fingerprint_manual",
    "confirm_ssh_host_fingerprint",
    "get_ssh_config",
    "load_platform_ssh_user",
    "reset_ssh_host_fingerprint",
    "sanitize_ssh_command",
    "save_ssh_config",
    "ssh_close_terminal",
    "ssh_connect_params",
    "ssh_execute",
    "ssh_key_fingerprint",
    "ssh_open_terminal",
    "ssh_prepare_terminal",
    "ssh_session_recheck",
    "validate_ssh_command",
]
