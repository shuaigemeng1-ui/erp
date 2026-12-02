"""平台管理审计共享写入器（使用 SQLAlchemy Core，避免业务模块反向导入 platform）。"""

from __future__ import annotations

from typing import Any

from sqlalchemy import JSON, BigInteger, Column, DateTime, MetaData, String, Table, insert
from sqlalchemy.orm import Session

from app.core.context import get_request_id
from app.db.base import utcnow

_CORE_META = MetaData()

_PLATFORM_AUDIT_LOGS = Table(
    "platform_audit_logs",
    _CORE_META,
    Column("id", BigInteger, primary_key=True),
    Column("actor_user_id", BigInteger),
    Column("action", String(128)),
    Column("resource_type", String(64)),
    Column("resource_id", BigInteger),
    Column("tenant_id", BigInteger),
    Column("summary", String(255)),
    Column("payload", JSON),
    Column("ip", String(64)),
    Column("request_id", String(64)),
    Column("created_at", DateTime),
    Column("updated_at", DateTime),
)

PLATFORM_AUDIT_ACTION_LABELS: dict[str, str] = {
    "tenant.create": "创建租户",
    "tenant.provision": "发起开通",
    "tenant.retry_provision": "重试开通",
    "tenant.suspend": "暂停租户",
    "tenant.activate": "启用租户",
    "tenant.owner_transfer": "转移租户所有者",
    "platform.tenant.owner_invitation": "重新签发负责人邀请",
    "plan.create": "创建套餐",
    "plan.update": "调整套餐",
    "channel_app.update": "保存渠道应用",
    "instance.create": "登记租户实例",
    "instance.update": "更新租户实例",
    "instance.node.enroll_token": "生成服务器接入令牌",
    "alert.acknowledge": "确认运维告警",
    "release.create": "登记发布版本",
    "release.update": "更新发布版本",
    "ssh.config.update": "更新 SSH 配置",
    "ssh.connect": "SSH 连接成功",
    "ssh.connect.failed": "SSH 连接失败",
    "ssh.fingerprint.recorded": "记录 SSH 主机指纹",
    "ssh.fingerprint.confirm": "确认 SSH 主机指纹",
    "ssh.fingerprint.mismatch": "SSH 主机指纹不匹配",
    "ssh.fingerprint.reset": "重置 SSH 主机指纹",
    "ssh.command": "执行 SSH 命令",
    "ssh.disconnect": "断开 SSH 连接",
    "ssh.terminal.open": "打开 SSH 终端",
    "ssh.terminal.open.failed": "打开 SSH 终端失败",
    "ssh.terminal.close": "关闭 SSH 终端",
    "task.outbox_rejected": "拒绝越权任务投递",
}


def _safe_request_id() -> str:
    try:
        return get_request_id()
    except Exception:  # noqa: BLE001 - 无请求上下文时使用空标识
        return ""


def record_platform_audit(
    center: Session,
    *,
    actor_user_id: int | None,
    action: str,
    resource_type: str,
    resource_id: int | None = None,
    tenant_id: int | None = None,
    summary: str = "",
    payload: dict[str, Any] | None = None,
    request_id: str = "",
    ip: str = "",
) -> int:
    """写一条平台管理审计日志（不提交事务，由调用方控制提交）。"""
    now = utcnow()
    stmt = insert(_PLATFORM_AUDIT_LOGS).values(
        actor_user_id=actor_user_id,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        tenant_id=tenant_id,
        summary=(summary or PLATFORM_AUDIT_ACTION_LABELS.get(action, action))[:255],
        payload=payload,
        ip=ip or "",
        request_id=request_id or _safe_request_id(),
        created_at=now,
        updated_at=now,
    )
    result = center.execute(stmt)
    center.flush()
    pk = result.inserted_primary_key[0] if result.inserted_primary_key else None
    return int(pk if pk is not None else (result.lastrowid or 0))


__all__ = ["PLATFORM_AUDIT_ACTION_LABELS", "record_platform_audit"]
