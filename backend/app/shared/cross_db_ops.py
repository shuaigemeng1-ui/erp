"""跨库两段式一致性操作登记与状态推进（SQLAlchemy Core 实现，不反向导入 tasks）。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Column,
    DateTime,
    Integer,
    MetaData,
    String,
    Table,
    insert,
    update,
)
from sqlalchemy.orm import Session

from app.db.base import utcnow

OP_ACCEPT_INVITATION = "accept_invitation"
OP_RESEND_INVITATION_AUDIT = "resend_invitation_audit"
OP_MEMBER_STATUS_SYNC = "member_status_sync"
OP_TRANSFER_OWNER = "transfer_owner"
OP_RELEASE_STORE_REGISTRY = "release_store_registry"

_CORE_META = MetaData()

_CROSS_DB_OPS = Table(
    "cross_db_operations",
    _CORE_META,
    Column("id", BigInteger, primary_key=True),
    Column("op_type", String(64)),
    Column("tenant_id", BigInteger),
    Column("resource_key", String(128)),
    Column("status", String(24)),
    Column("payload_json", JSON),
    Column("attempts", Integer),
    Column("max_attempts", Integer),
    Column("next_retry_at", DateTime),
    Column("completed_at", DateTime),
    Column("last_error", String(500)),
    Column("created_at", DateTime),
    Column("updated_at", DateTime),
)


@dataclass(frozen=True, slots=True)
class CrossDbOperationRef:
    id: int
    op_type: str
    tenant_id: int
    resource_key: str
    status: str


def enqueue_cross_db_op(
    center: Session,
    *,
    op_type: str,
    tenant_id: int,
    resource_key: str,
    payload_json: dict[str, Any],
    max_attempts: int = 20,
) -> CrossDbOperationRef:
    """在源库事务内登记跨库待补偿操作（不独立提交，随源库事务一起提交）。"""
    now = utcnow()
    key = resource_key[:128]
    result = center.execute(
        insert(_CROSS_DB_OPS).values(
            op_type=op_type,
            tenant_id=int(tenant_id),
            resource_key=key,
            status="pending",
            payload_json=dict(payload_json),
            attempts=0,
            max_attempts=max(1, int(max_attempts)),
            next_retry_at=now,
            completed_at=None,
            last_error="",
            created_at=now,
            updated_at=now,
        )
    )
    center.flush()
    pk = result.inserted_primary_key[0] if result.inserted_primary_key else None
    op_id = int(pk if pk is not None else (result.lastrowid or 0))
    return CrossDbOperationRef(
        id=op_id,
        op_type=op_type,
        tenant_id=int(tenant_id),
        resource_key=key,
        status="pending",
    )


def complete_cross_db_op(center: Session, op_id: int) -> None:
    """将待补偿操作推进至终态 completed（不提交，由调用方控制或立即提交）。"""
    now: datetime = utcnow()
    center.execute(
        update(_CROSS_DB_OPS)
        .where(_CROSS_DB_OPS.c.id == int(op_id))
        .values(
            status="completed",
            completed_at=now,
            last_error="",
            updated_at=now,
        )
    )


def mark_cross_db_op_failed(center: Session, op_id: int, *, error: str = "") -> None:
    """阶段二失败时把补偿记录标记为 failed 并记录错误原因（供人工或补偿核对）。"""
    now: datetime = utcnow()
    center.execute(
        update(_CROSS_DB_OPS)
        .where(_CROSS_DB_OPS.c.id == int(op_id))
        .values(
            status="failed",
            last_error=(error or "")[:500],
            updated_at=now,
        )
    )


__all__ = [
    "OP_ACCEPT_INVITATION",
    "OP_MEMBER_STATUS_SYNC",
    "OP_RELEASE_STORE_REGISTRY",
    "OP_RESEND_INVITATION_AUDIT",
    "OP_TRANSFER_OWNER",
    "CrossDbOperationRef",
    "complete_cross_db_op",
    "enqueue_cross_db_op",
    "mark_cross_db_op_failed",
]
