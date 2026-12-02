"""审计与幂等记录仓储层（租户库 + 中心库操作人名称只读辅助）。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, String, column, delete, func, select, table
from sqlalchemy.orm import Session

from app.modules.audit.models_tenant import AuditLog, IdempotencyRecord

_USERS = table(
    "users",
    column("id", BigInteger),
    column("display_name", String(100)),
    column("email", String(255)),
)


def add_audit_log(db: Session, row: AuditLog) -> int:
    db.add(row)
    db.flush()
    return int(row.id)


def list_audit_logs(
    db: Session,
    *,
    tenant_id: int,
    action: str = "",
    offset: int = 0,
    limit: int = 20,
) -> tuple[list[AuditLog], int]:
    stmt = select(AuditLog).where(AuditLog.tenant_id == tenant_id)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    total = int(db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one())
    rows = list(
        db.execute(
            stmt.order_by(AuditLog.id.desc()).offset(max(0, offset)).limit(max(1, limit))
        )
        .scalars()
        .all()
    )
    return rows, total


def get_actor_names(center: Session, actor_ids: set[int]) -> dict[int, str]:
    if not actor_ids:
        return {}
    users = center.execute(
        select(_USERS.c.id, _USERS.c.display_name, _USERS.c.email).where(_USERS.c.id.in_(actor_ids))
    ).all()
    return {
        int(user[0]): (str(user[1] or "").strip() or str(user[2] or ""))
        for user in users
    }


def get_idempotency_record(
    db: Session, tenant_id: int, idempotency_key: str, *, lock: bool = False
) -> IdempotencyRecord | None:
    stmt = select(IdempotencyRecord).where(
        IdempotencyRecord.tenant_id == tenant_id,
        IdempotencyRecord.idempotency_key == idempotency_key,
    )
    if lock:
        stmt = stmt.with_for_update()
    return db.execute(stmt).scalar_one_or_none()


def purge_expired_idempotency_records(
    db: Session, tenant_id: int, *, before: datetime, limit: int = 1000
) -> int:
    ids = list(
        db.execute(
            select(IdempotencyRecord.id)
            .where(
                IdempotencyRecord.tenant_id == tenant_id,
                IdempotencyRecord.expires_at.is_not(None),
                IdempotencyRecord.expires_at < before,
            )
            .limit(max(1, limit))
        ).scalars()
    )
    if not ids:
        return 0
    result = db.execute(
        delete(IdempotencyRecord).where(
            IdempotencyRecord.tenant_id == tenant_id,
            IdempotencyRecord.id.in_(ids),
        )
    )
    return int(result.rowcount or 0)
